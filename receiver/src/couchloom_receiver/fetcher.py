"""The default ``SafeFetcher``: the only way resolvers, artwork and the direct player reach the web.

Every hop (the first request and each redirect) is checked the same way: http(s) only, no
credentials in the URL, the host resolved here and every address public (no loopback,
link-local, private, CGNAT, multicast, reserved, unspecified, v4-mapped, 6to4 or NAT64 forms
of those). The connection then goes to the checked address, so a second DNS answer (DNS
rebinding) cannot redirect it. Bodies and time are bounded; proxies and cookies are not used.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any
from urllib.parse import urljoin, urlsplit

import aiohttp
from aiohttp.abc import AbstractResolver, ResolveResult
from couchloom_protocol.media import url_problem
from couchloom_protocol.ports import FetchResult, Problem

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
Resolve = Callable[[str, int], Awaitable[Sequence[str]]]

MAX_REDIRECTS = 5
SAFE_HEADERS = {"accept", "accept-language", "range", "user-agent", "if-none-match", "if-modified-since"}
NAT64 = ipaddress.ip_network("64:ff9b::/96")
NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")
CGNAT = ipaddress.ip_network("100.64.0.0/10")
USER_AGENT = "CouchloomCast/1 (+receiver)"


def address_blocked(ip: IPAddress) -> bool:
    """True for every address a TV must not reach on someone else's behalf."""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return address_blocked(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            return address_blocked(ip.sixtofour)
        if ip.teredo is not None or ip in NAT64_LOCAL:
            return True
        if ip in NAT64:
            return address_blocked(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
        if ip.scope_id:
            return True
    return (
        not ip.is_global
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or (isinstance(ip, ipaddress.IPv4Address) and ip in CGNAT)
    )


async def system_resolve(host: str, port: int) -> Sequence[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    return list(dict.fromkeys(info[4][0] for info in infos))


class _Pinned(AbstractResolver):
    """Answers exactly one host with exactly the address that was checked."""

    def __init__(self, host: str, address: str):
        self.host, self.address = host, address

    async def resolve(self, host: str, port: int = 0, family: int = socket.AF_INET) -> list[ResolveResult]:
        if host != self.host:
            raise OSError("unexpected host")
        ip = ipaddress.ip_address(self.address)
        return [
            {
                "hostname": host,
                "host": self.address,
                "port": port,
                "family": socket.AF_INET6 if ip.version == 6 else socket.AF_INET,
                "proto": 0,
                "flags": socket.AI_NUMERICHOST,
            }
        ]

    async def close(self) -> None:
        return None


def _problem(code: str, message: str) -> FetchResult:
    return FetchResult(ok=False, problem=Problem(code, message))


class SafeFetcher:
    def __init__(
        self,
        *,
        resolve: Resolve = system_resolve,
        blocked: Callable[[IPAddress], bool] = address_blocked,
        timeout: float = 15.0,
        connect_timeout: float = 5.0,
    ):
        self._resolve = resolve
        self._blocked = blocked
        self.timeout = timeout
        self.connect_timeout = connect_timeout

    async def _checked_address(self, url: str) -> tuple[str | None, Problem | None]:
        problem = url_problem(url)
        if problem:
            return None, Problem("invalid_url", problem)
        parts = urlsplit(url)
        host = parts.hostname or ""
        port = parts.port or (443 if parts.scheme == "https" else 80)
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            literal = None
        if literal is not None:
            addresses = [str(literal)]
        else:
            if (
                host.endswith((".local", ".localhost", ".internal", ".lan", ".home.arpa"))
                or host == "localhost"
            ):
                return None, Problem("blocked_address", "That address is on the local network")
            try:
                addresses = list(await asyncio.wait_for(self._resolve(host, port), self.connect_timeout))
            except (OSError, TimeoutError, UnicodeError):
                return None, Problem("invalid_url", "The site's name could not be found")
            if not addresses:
                return None, Problem("invalid_url", "The site's name could not be found")
        for address in addresses:
            try:
                ip = ipaddress.ip_address(address.split("%", 1)[0])
            except ValueError:
                return None, Problem("blocked_address", "The site resolved to an invalid address")
            if "%" in address or self._blocked(ip):
                return None, Problem("blocked_address", "That address is on a private or local network")
        return addresses[0], None

    async def check(self, url: str) -> Problem | None:
        _, problem = await self._checked_address(url)
        return problem

    async def fetch(
        self,
        url: str,
        *,
        method: str = "GET",
        max_bytes: int = 1_048_576,
        headers: Mapping[str, str] | None = None,
        truncate: bool = False,
    ) -> FetchResult:
        """Fetch ``url``; with ``truncate`` a large body yields its first ``max_bytes`` instead of failing."""
        if method not in ("GET", "HEAD"):
            return _problem("unsupported", "Only GET and HEAD are allowed")
        sent = {k: v for k, v in (headers or {}).items() if k.lower() in SAFE_HEADERS}
        sent.setdefault("User-Agent", USER_AGENT)
        try:
            return await asyncio.wait_for(self._fetch(url, method, max_bytes, sent, truncate), self.timeout)
        except TimeoutError:
            return _problem("timeout", "The site took too long to answer")

    async def _fetch(
        self, url: str, method: str, max_bytes: int, headers: dict[str, str], truncate: bool = False
    ) -> FetchResult:
        for _hop in range(MAX_REDIRECTS + 1):
            address, problem = await self._checked_address(url)
            if problem is not None:
                return FetchResult(ok=False, final_url=url, problem=problem)
            host = urlsplit(url).hostname or ""
            connector = aiohttp.TCPConnector(
                resolver=_Pinned(host, address or ""), use_dns_cache=False, force_close=True
            )
            timeout = aiohttp.ClientTimeout(total=None, connect=self.connect_timeout, sock_read=self.timeout)
            async with aiohttp.ClientSession(
                connector=connector, timeout=timeout, trust_env=False, cookie_jar=aiohttp.DummyCookieJar()
            ) as session:
                try:
                    async with session.request(
                        method, url, headers=headers, allow_redirects=False, auto_decompress=True
                    ) as response:
                        if response.status in (301, 302, 303, 307, 308):
                            location = response.headers.get("Location")
                            if not location:
                                return _problem("invalid_url", "The site redirected nowhere")
                            url = urljoin(url, location)
                            if method == "HEAD" or response.status != 303:
                                continue
                            method = "GET"
                            continue
                        declared = response.content_length
                        if declared is not None and declared > max_bytes and not truncate:
                            return FetchResult(
                                ok=False,
                                status=response.status,
                                final_url=url,
                                problem=Problem("too_large", "The resource is too large"),
                            )
                        body = bytearray()
                        if method == "GET":
                            async for chunk in response.content.iter_chunked(65536):
                                body.extend(chunk)
                                if len(body) > max_bytes and truncate:
                                    del body[max_bytes:]
                                    break
                                if len(body) > max_bytes:
                                    return FetchResult(
                                        ok=False,
                                        status=response.status,
                                        final_url=url,
                                        problem=Problem("too_large", "The resource is too large"),
                                    )
                        return FetchResult(
                            ok=200 <= response.status < 300,
                            status=response.status,
                            content_type=response.headers.get("Content-Type"),
                            final_url=url,
                            body=bytes(body),
                            problem=None
                            if 200 <= response.status < 300
                            else Problem(
                                _status_code(response.status), f"The site answered {response.status}"
                            ),
                        )
                except (aiohttp.ClientError, OSError) as error:
                    return _problem(
                        "player_unreachable", "The site could not be reached: " + type(error).__name__
                    )
        return _problem("invalid_url", "Too many redirects")


def _status_code(status: int) -> str:
    if status in (401, 403):
        return "sign_in_required"
    if status in (404, 410):
        return "expired"
    return "unsupported_media"


def describe(result: FetchResult) -> dict[str, Any]:
    """For diagnostics: never the body or the URL's query."""
    return {"ok": result.ok, "status": result.status, "problem": result.problem and result.problem.code}
