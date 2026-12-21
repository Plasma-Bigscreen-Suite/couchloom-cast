"""Address rules for every request the TV makes on behalf of a sender.

One policy, used by the resolvers' fetcher (``GuardedFetcher``) and by the direct player's
filtering proxy (``couchloom_media.proxy``):

- only ``http`` and ``https``, no user-info in the URL, a host name or a literal address;
- the host is resolved once by us; if *any* answer is not a public unicast address (loopback,
  private, link-local, CGNAT, multicast, reserved, unspecified, IPv4-mapped forms of those,
  site-local, unique-local, documentation ...), the request is refused;
- the connection then goes to exactly the address that was checked (no second lookup), so a
  rebinding DNS server cannot swap in a private address between check and use;
- redirects are followed by hand, at most ``MAX_REDIRECTS``, every hop checked again.

``Network`` is the seam the tests use: it maps a host to addresses (``lookup``) and a checked
address to the socket that is really dialled (``target``). Production dials what was checked.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

import aiohttp
from aiohttp.abc import AbstractResolver
from couchloom_protocol.ports import FetchResult, Problem

MAX_REDIRECTS = 5
MAX_URL = 8192
_HOST = re.compile(r"^[A-Za-z0-9.-]{1,253}$")


class Blocked(Exception):
    """A request the policy refuses; ``code`` is a problem code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def public_address(address: str) -> bool:
    """True only for a global unicast address."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        mapped = ip.ipv4_mapped or ip.sixtofour
        if mapped is not None:
            return public_address(str(mapped))
        if ip.teredo is not None:
            return False
    return bool(ip.is_global) and not ip.is_multicast and not ip.is_reserved and not ip.is_unspecified


@dataclass(frozen=True, slots=True)
class Target:
    scheme: str
    host: str
    port: int
    url: str


def parse_target(url: str) -> Target:
    """Syntax checks shared by every caller. Raises ``Blocked('invalid_url', ...)``."""
    if not isinstance(url, str) or not url or len(url) > MAX_URL or any(ord(c) < 33 for c in url):
        raise Blocked("invalid_url", "This is not a web address the TV can open")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise Blocked("invalid_url", "This is not a web address the TV can open") from exc
    if parts.scheme not in ("http", "https"):
        raise Blocked("invalid_url", "Only http and https addresses can be opened")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise Blocked("invalid_url", "Addresses with a user name or password are not accepted")
    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        raise Blocked("invalid_url", "The address has no host")
    literal = _literal(host)
    if literal is None:
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise Blocked("invalid_url", "The address has an invalid host name") from exc
    if literal is None and (not _HOST.match(host) or ".." in host):
        raise Blocked("invalid_url", "The address has an invalid host name")
    return Target(parts.scheme, host, port or (443 if parts.scheme == "https" else 80), url)


def _literal(host: str) -> str | None:
    try:
        return str(ipaddress.ip_address(host.strip("[]")))
    except ValueError:
        pass
    # Shortened or numeric IPv4 forms (``127.1``, ``2130706433``, ``0x7f.1``) that resolvers accept.
    if re.fullmatch(r"(0x[0-9a-f]+|\d+)(\.(0x[0-9a-f]+|\d+)){0,3}", host):
        try:
            return socket.inet_ntoa(socket.inet_aton(host))
        except OSError:
            return "0.0.0.0"
    return None


class Network:
    """Name resolution and dialling. Tests replace it; production uses the system resolver."""

    async def lookup(self, host: str, port: int) -> list[str]:
        loop = asyncio.get_running_loop()
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        return sorted({info[4][0] for info in infos})

    def target(self, address: str, port: int) -> tuple[str, int]:
        """The socket really dialled for a checked address. Identity in production."""
        return address, port


@dataclass
class Policy:
    network: Network = field(default_factory=Network)
    lookup_timeout: float = 5.0

    async def addresses(self, host: str, port: int) -> list[str]:
        literal = _literal(host)
        if literal is not None:
            found = [literal]
        else:
            try:
                async with asyncio.timeout(self.lookup_timeout):
                    found = await self.network.lookup(host, port)
            except (OSError, TimeoutError) as exc:
                raise Blocked("invalid_url", "The TV cannot find this address") from exc
        if not found:
            raise Blocked("invalid_url", "The TV cannot find this address")
        if not all(public_address(a) for a in found):
            raise Blocked("blocked_address", "This address points into a private network")
        return found

    async def check(self, url: str) -> tuple[Target, list[str]]:
        target = parse_target(url)
        return target, await self.addresses(target.host, target.port)


class _PinnedResolver(AbstractResolver):
    """aiohttp resolver that answers with checked addresses only (mapped through ``Network.target``)."""

    def __init__(self, policy: Policy):
        self.policy = policy

    async def resolve(self, host: str, port: int = 0, family: int = socket.AF_INET) -> list[dict]:
        addresses = await self.policy.addresses(host, port)
        result = []
        for address in addresses:
            dial, dial_port = self.policy.network.target(address, port)
            fam = socket.AF_INET6 if ":" in dial else socket.AF_INET
            result.append(
                {
                    "hostname": host,
                    "host": dial,
                    "port": dial_port,
                    "family": fam,
                    "proto": 0,
                    "flags": socket.AI_NUMERICHOST,
                }
            )
        return result

    async def close(self) -> None:
        return None


SIGNED_HINTS = (
    "expires",
    "x-amz-expires",
    "x-amz-signature",
    "signature",
    "sig",
    "token",
    "exp",
    "hdnts",
    "policy",
    "key-pair-id",
    "hmac",
    "auth",
)


def looks_signed(url: str) -> bool:
    query = urlsplit(url).query.lower()
    names = {pair.split("=", 1)[0] for pair in query.split("&") if pair}
    return bool(names & set(SIGNED_HINTS))


class GuardedFetcher:
    """``SafeFetcher`` implementation on the shared policy.

    Literal-address URLs are checked before aiohttp sees them; host names are resolved by the
    pinned resolver, so aiohttp connects only to checked addresses. Bodies are bounded; with
    ``truncate=True`` a longer body is cut instead of refused (for sniffing the first bytes).
    """

    def __init__(self, policy: Policy | None = None, *, timeout: float = 15.0, user_agent: str | None = None):
        self.policy = policy or Policy()
        self.timeout = timeout
        self.user_agent = user_agent or "CouchloomCast/1.0"
        self.log: list[tuple[str, str]] = []  # (method, url) of every request sent, for tests

    async def check(self, url: str) -> Problem | None:
        try:
            await self.policy.check(url)
        except Blocked as exc:
            return Problem(exc.code, str(exc))
        return None

    async def fetch(
        self,
        url: str,
        *,
        method: str = "GET",
        max_bytes: int = 1_048_576,
        headers: Mapping[str, str] | None = None,
        truncate: bool = False,
    ) -> FetchResult:
        if method not in ("GET", "HEAD"):
            return FetchResult(False, problem=Problem("unsupported", "Only GET and HEAD are used"))
        send_headers = {"User-Agent": self.user_agent, "Accept-Encoding": "identity"}
        for key, value in (headers or {}).items():
            if key.lower() in ("range", "accept", "accept-language"):
                send_headers[key] = value
        connector = aiohttp.TCPConnector(
            resolver=_PinnedResolver(self.policy), use_dns_cache=False, force_close=True
        )
        current = url
        try:
            async with aiohttp.ClientSession(
                connector=connector,
                cookie_jar=aiohttp.DummyCookieJar(),
                timeout=aiohttp.ClientTimeout(total=self.timeout),
                trust_env=False,
                auto_decompress=False,
            ) as session:
                for _hop in range(MAX_REDIRECTS + 1):
                    await self.policy.check(current)  # literal addresses and syntax, every hop
                    self.log.append((method, current))
                    async with session.request(
                        method, current, headers=send_headers, allow_redirects=False
                    ) as response:
                        if response.status in (301, 302, 303, 307, 308) and "Location" in response.headers:
                            current = urljoin(current, response.headers["Location"])
                            continue
                        body = b""
                        if method == "GET":
                            body = await _read_bounded(response, max_bytes, truncate)
                            if body is None:
                                return FetchResult(
                                    False,
                                    response.status,
                                    response.content_type,
                                    current,
                                    b"",
                                    Problem("too_large", "The resource is larger than the TV will read"),
                                )
                        return FetchResult(True, response.status, response.content_type, current, body)
                return FetchResult(False, 0, None, current, b"", Problem("invalid_url", "Too many redirects"))
        except Blocked as exc:
            return FetchResult(False, 0, None, current, b"", Problem(exc.code, str(exc)))
        except TimeoutError:
            return FetchResult(
                False, 0, None, current, b"", Problem("timeout", "The site did not answer in time")
            )
        except (aiohttp.ClientError, OSError, ValueError) as exc:
            blocked = _blocked_cause(exc)
            if blocked is not None:
                return FetchResult(False, 0, None, current, b"", Problem(blocked.code, str(blocked)))
            return FetchResult(
                False, 0, None, current, b"", Problem("provider_unavailable", "The site cannot be reached")
            )


def _blocked_cause(exc: BaseException) -> Blocked | None:
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, Blocked):
            return exc
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__  # type: ignore[assignment]
    return None


async def _read_bounded(response: aiohttp.ClientResponse, limit: int, truncate: bool) -> bytes | None:
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.content.iter_chunked(65536):
        total += len(chunk)
        if total > limit:
            if truncate:
                chunks.append(chunk[: limit - (total - len(chunk))])
                return b"".join(chunks)
            return None
        chunks.append(chunk)
    return b"".join(chunks)


async def check_all(policy: Policy, urls: Sequence[str]) -> Problem | None:
    """First refusal among ``urls`` (nested playlist entries, segment hosts)."""
    hosts: dict[tuple[str, int], str] = {}
    for url in urls:
        try:
            target = parse_target(url)
        except Blocked as exc:
            return Problem(exc.code, str(exc))
        hosts.setdefault((target.host, target.port), url)
    for host, port in hosts:
        try:
            await policy.addresses(host, port)
        except Blocked as exc:
            return Problem(exc.code, str(exc))
    return None
