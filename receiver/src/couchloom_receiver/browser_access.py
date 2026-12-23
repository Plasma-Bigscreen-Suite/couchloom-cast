"""Browser access (CONTRACT section 13): the owner's HTTPS address in front of this receiver.

iPhones and guests use the web app, which needs an address with a certificate they trust. The
owner's reverse proxy provides it and forwards to one of two upstreams:

* the proxy runs on this TV: plain HTTP on 127.0.0.1 (the default, always there);
* the proxy runs on another machine (``browser.proxy_address`` is set): a second listener on the
  LAN, TLS with the TV's own identity so nothing crosses the network in the clear. It answers one
  peer address only, and only with the shared secret in ``X-Couchloom-Proxy``.

``test`` asks the configured address for a one-time path and compares the answer, and what arrived
here, with what a phone needs. Only this receiver can answer its own nonce, so another site, or
another TV, cannot pass. The address is the owner's own and usually resolves to a private one;
that is allowed for this test and for nothing else (``SafeFetcher`` keeps refusing it).
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import os
import socket
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web
from couchloom_protocol.constants import PROXY_HEADER, PROXY_KINDS

from .fetcher import Resolve, _Pinned, system_resolve
from .identity import IDENTITY_HOST, Identity
from .util import ApiError, Clock, iso, mac, read_json, same, token, write_json_private
from .webapp import CSP

LOG = logging.getLogger(__name__)

CHECK_PATH = "/api/v1/browser/check"
EVENTS_PATH = "/api/v1/events"
CHECK_COOKIE = "__Host-couchloom-check"  # same attributes as the session cookie, lives a minute
# Clients renew with about a third of the lifetime left (Caddy, certbot), whatever the lifetime is
# (90 days, 45 or 6): below a sixth, renewal has been failing for a while.
RENEW_WARN_SHARE = 1 / 6
MAX_ANSWER = 262_144
TEST_LIMIT = 45.0  # seconds for all steps together
STEPS = ("name", "connection", "certificate", "receiver", "headers", "cookies", "websocket", "page")
# OpenSSL's X509_V_ERR_* for the two problems with their own advice.
CERT_EXPIRED, CERT_NAME = 10, (62, 64)


def expected_host(origin: str) -> str:
    return urlsplit(origin).netloc.lower()


def request_host(request: web.Request) -> str:
    """The host the browser asked for, as the proxy passes it on."""
    return (request.headers.get("X-Forwarded-Host") or request.host or "").lower()


def plain_address(address: str | None) -> str | None:
    """An address without its zone, and an IPv4 one out of its IPv6 form (dual-stack sockets)."""
    try:
        ip = ipaddress.ip_address((address or "").split("%", 1)[0])
    except ValueError:
        return None
    mapped = getattr(ip, "ipv4_mapped", None)
    return str(mapped or ip)


def local_address(toward: str | None) -> str | None:
    """This TV's address on the network that leads to ``toward`` (no packet is sent)."""
    target = toward or "192.0.2.1"
    family = socket.AF_INET6 if ":" in target else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect((target, 9))
        except OSError:
            return None
        return probe.getsockname()[0]


def days_left(certificate: dict[str, Any], now: float | None = None) -> tuple[int, bool]:
    """Whole days a certificate has left, and whether its renewal is overdue."""
    starts = ssl.cert_time_to_seconds(certificate["notBefore"])
    ends = ssl.cert_time_to_seconds(certificate["notAfter"])
    left = ends - (time.time() if now is None else now)
    return int(left // 86400), left < (ends - starts) * RENEW_WARN_SHARE


@dataclass
class Seen:
    """What reached this receiver during one test, noted by the gateway."""

    nonce: str
    refused: str | None = None  # proxy_address | proxy_secret
    peer: str | None = None
    reached: bool = False
    host: str | None = None
    origin: str | None = None
    forwarded_for: str | None = None
    cookie: str | None = None
    given: str = field(default_factory=lambda: token(16))  # the value of the test cookie


class Failed(Exception):
    def __init__(self, step: str, reason: str, detail: str | None = None):
        super().__init__(reason)
        self.step, self.reason, self.detail = step, reason, detail


class BrowserAccess:
    def __init__(
        self,
        settings: Any,
        identity: Identity,
        clock: Clock,
        state_dir: Path,
        *,
        loopback_port: int,
        lan_port: int,
        resolve: Resolve = system_resolve,
    ):
        self.settings = settings
        self.identity = identity
        self.clock = clock
        self.loopback_port = loopback_port
        self.lan_port = lan_port
        self.resolve = resolve
        self.path = state_dir / "browser-proxy.json"
        self.changed: Callable[[], None] = lambda: None  # the receiver emits the `browser` event
        self.make_lan_app: Callable[[], web.Application] | None = None  # set by the daemon
        self.lan_tls: ssl.SSLContext | None = None
        self.client_tls: Callable[[], ssl.SSLContext] = ssl.create_default_context
        self.step_timeout = 10.0
        self.last: dict[str, Any] | None = None
        self._key = os.urandom(32)
        self._seen: dict[str, Seen] = {}
        self._task: asyncio.Task[dict[str, Any]] | None = None
        self._lock = asyncio.Lock()
        self._runner: web.AppRunner | None = None
        self._serving: str | None = None  # the proxy address the LAN listener was opened for
        self._listen_failed = False

    # -- the setting ----------------------------------------------------------------------------------

    @property
    def origin(self) -> str | None:
        return self.settings["browser.origin"]

    @property
    def proxy_address(self) -> str | None:
        return self.settings["browser.proxy_address"]

    @property
    def secret(self) -> str:
        """The proxy's shared secret, made when first needed; ``forget_secret`` ends its use."""
        stored = read_json(self.path, {})
        value = stored.get("secret") if isinstance(stored, dict) else None
        if not isinstance(value, str) or len(value) < 32:
            value = token(24)
            write_json_private(self.path, {"secret": value})
        return value

    def forget_secret(self) -> None:
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()

    def proxy_problem(self, request: web.Request) -> str | None:
        """Why the LAN upstream refuses this connection, or None for the owner's proxy."""
        if self.proxy_address is None or plain_address(request.remote) != self.proxy_address:
            return "proxy_address"
        if not same(request.headers.get(PROXY_HEADER), self.secret):
            return "proxy_secret"
        return None

    def upstream_url(self) -> str:
        if self.proxy_address is None:
            return f"http://127.0.0.1:{self.loopback_port}"
        address = local_address(self.proxy_address) or IDENTITY_HOST
        return f"https://{f'[{address}]' if ':' in address else address}:{self.lan_port}"

    def view(self) -> dict[str, Any]:
        """The ``browser`` block. The secret is never in it (only in ``config``)."""
        origin = self.origin
        lan = self.proxy_address is not None
        reason = None
        if origin is None:
            state = "off"
        else:
            if self._listen_failed:
                reason = "listener"
            elif self.last is not None and not self.last["ok"]:
                reason = self.last["reason"]
            state = "problem" if reason else "set_up"
        return {
            "state": state,
            "reason": reason,
            "origin": origin,
            "checking": self._task is not None and not self._task.done(),
            "upstream": {
                "place": "lan" if lan else "tv",
                "url": self.upstream_url(),
                "proxy_address": self.proxy_address,
                "listening": self._runner is not None if lan else True,
            },
            "phone": {
                "setup_url": f"{origin}/setup/iphone" if origin else None,
                "shortcut_url": self.settings["shortcut.url"],
            },
            "last": self.last,
        }

    # -- the LAN upstream ------------------------------------------------------------------------------

    async def apply(self) -> None:
        """Open, move or close the LAN listener to match the settings."""
        async with self._lock:
            want = self.proxy_address if self.origin is not None else None
            if want == self._serving and not self._listen_failed:
                return
            await self._close_listener()
            if want is None or self.make_lan_app is None:
                return
            runner = web.AppRunner(
                self.make_lan_app(), access_log=None, handle_signals=False, shutdown_timeout=2.0
            )
            await runner.setup()
            host = "::" if ":" in want else "0.0.0.0"
            try:
                await web.TCPSite(
                    runner, host, self.lan_port, ssl_context=self.lan_tls, reuse_address=True
                ).start()
            except OSError as error:
                LOG.warning("The port for the reverse proxy could not be opened: %s", error.strerror)
                self._listen_failed = True
                await runner.cleanup()
                return
            self._runner, self._serving = runner, want
            self.lan_port = runner.addresses[0][1]
            LOG.info("Listening for the reverse proxy: port %d (TLS)", self.lan_port)

    async def _close_listener(self) -> None:
        runner, self._runner = self._runner, None
        self._serving, self._listen_failed = None, False
        if runner is not None:
            await runner.cleanup()

    async def close(self) -> None:
        self.changed = lambda: None
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        async with self._lock:
            await self._close_listener()

    # -- the proxy's configuration ---------------------------------------------------------------------

    def config(self, proxy: Any) -> dict[str, str]:
        """The smallest working configuration for the owner's proxy, ready to copy."""
        if proxy not in PROXY_KINDS:
            raise ApiError("invalid_request", "proxy must be one of " + ", ".join(PROXY_KINDS))
        origin = self.origin
        if origin is None:
            raise ApiError("conflict", "Set the browser address first")
        return {"proxy": proxy, "text": self._caddy(origin) if proxy == "caddy" else self._nginx(origin)}

    def _caddy(self, origin: str) -> str:
        lines = [
            f"{expected_host(origin)} {{",
            "\t# Not reachable from the internet? Prove the name by DNS:",
            "\t# tls {",
            "\t# \tdns <provider> <token>",
            "\t# }",
        ]
        if self.proxy_address is None:
            lines += [f"\treverse_proxy 127.0.0.1:{self.loopback_port}", "}"]
        else:
            lines += [
                f"\treverse_proxy {self.upstream_url()} {{",
                "\t\theader_up Host {hostport}",
                f"\t\theader_up {PROXY_HEADER} {self.secret}",
                "\t\ttransport http {",
                f"\t\t\ttls_server_name {IDENTITY_HOST}",
                "\t\t\ttls_trust_pool inline {",
                f"\t\t\t\ttrust_der {self.identity.certificate_b64}",
                "\t\t\t}",
                "\t\t}",
                "\t}",
                "}",
            ]
        return "\n".join(lines) + "\n"

    def _nginx(self, origin: str) -> str:
        parts = urlsplit(origin)
        lan = self.proxy_address is not None
        lines = [
            "server {",
            f"  listen {parts.port or 443} ssl;",
            f"  server_name {parts.hostname};",
            "  ssl_certificate /etc/nginx/cast.crt;",
            "  ssl_certificate_key /etc/nginx/cast.key;",
            "  client_max_body_size 16m;",
            "  location / {",
            f"    proxy_pass {self.upstream_url()};",
            "    proxy_http_version 1.1;",
            "    proxy_set_header Host $http_host;",
            "    proxy_set_header X-Forwarded-Host $http_host;",
            "    proxy_set_header X-Forwarded-For $remote_addr;",
            "    proxy_set_header Upgrade $http_upgrade;",
            '    proxy_set_header Connection "upgrade";',
            "    proxy_read_timeout 1h;",
        ]
        if lan:
            lines += [
                f"    proxy_set_header {PROXY_HEADER} {self.secret};",
                "    proxy_ssl_verify on;",
                f"    proxy_ssl_name {IDENTITY_HOST};",
                "    proxy_ssl_trusted_certificate /etc/nginx/couchloom-tv.pem;",
            ]
        lines += ["  }", "}"]
        if lan:
            lines += ["# Save the rest as /etc/nginx/couchloom-tv.pem", self.identity.certificate_pem.strip()]
        return "\n".join(lines) + "\n"

    # -- the test: what the gateway answers and notes ---------------------------------------------------

    def seen(self, request: web.Request) -> Seen | None:
        """The running test this request belongs to (its nonce), or None for everybody else."""
        if not self._seen or request.path not in (CHECK_PATH, EVENTS_PATH):
            return None
        return self._seen.get(request.query.get("check", ""))

    def proof(self, nonce: str) -> str:
        return mac(self._key, "browser-check", nonce)

    async def answer(self, seen: Seen, request: web.Request) -> web.StreamResponse:
        """Answer the test's own request; the ordinary host and origin rules are what it reports on."""
        seen.reached = True
        seen.host = request_host(request)
        seen.origin = request.headers.get("Origin")
        seen.forwarded_for = request.headers.get("X-Forwarded-For")
        seen.cookie = request.cookies.get(CHECK_COOKIE)
        proof = {"proof": self.proof(seen.nonce)}
        if request.path == EVENTS_PATH:
            ws = web.WebSocketResponse()
            if not ws.can_prepare(request).ok:
                raise ApiError("invalid_request", "The WebSocket upgrade did not arrive")
            await ws.prepare(request)
            await ws.send_json(proof)
            await ws.close()
            return ws
        response = web.json_response(proof)
        response.set_cookie(
            CHECK_COOKIE, seen.given, path="/", secure=True, httponly=True, samesite="Strict", max_age=60
        )
        return response

    # -- the test: asking through the public address ------------------------------------------------------

    def start_test(self) -> asyncio.Task[dict[str, Any]]:
        """Run the test in the background; a second request joins the one under way."""
        if self.origin is None:
            raise ApiError("conflict", "Set the browser address first")
        if self._task is None or self._task.done():
            self._task = asyncio.ensure_future(self._test())
            self._task.add_done_callback(lambda _task: self.changed())
            self.changed()
        return self._task

    async def test(self) -> dict[str, Any]:
        task = self.start_test()
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.cancelled():
                raise ApiError("conflict", "The browser address changed during the test") from None
            raise

    def forget_result(self) -> None:
        """The settings changed: the last result says nothing about the new ones."""
        self.last = None
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def _test(self) -> dict[str, Any]:
        origin = self.origin or ""
        seen = Seen(token(24))
        steps: dict[str, dict[str, Any]] = {
            step: {"id": step, "state": "skipped", "reason": None, "detail": None} for step in STEPS
        }

        def note(step: str, state: str, reason: str | None = None, detail: str | None = None) -> None:
            steps[step] = {"id": step, "state": state, "reason": reason, "detail": detail}

        self._seen[seen.nonce] = seen
        try:
            async with asyncio.timeout(TEST_LIMIT):
                await self._steps(origin, seen, note)
        except Failed as failed:
            if failed.step == "certificate":
                note("connection", "pass")  # something answered; its certificate is the problem
            note(failed.step, "fail", failed.reason, failed.detail)
        except TimeoutError:
            stuck = next(s for s in STEPS if steps[s]["state"] == "skipped")
            note(stuck, "fail", "no_answer")
        finally:
            self._seen.pop(seen.nonce, None)
        reason = next((s["reason"] for s in steps.values() if s["state"] == "fail"), None)
        self.last = {
            "at": iso(self.clock.time()),
            "origin": origin,
            "ok": reason is None,
            "reason": reason,
            "steps": list(steps.values()),
        }
        LOG.info("Browser access test: %s", reason or "every step passed")
        return self.last

    async def _steps(self, origin: str, seen: Seen, note: Callable[..., None]) -> None:
        parts = urlsplit(origin)
        host, port = parts.hostname or "", parts.port or 443
        addresses = await self._addresses(host, port)
        note("name", "pass", None, addresses[0])
        address, certificate = await self._handshake(host, port, addresses)
        note("connection", "pass", None, f"{address}:{port}" if ":" not in address else f"[{address}]:{port}")
        days, expiring = days_left(certificate)
        note("certificate", "warn" if expiring else "pass", "cert_expiring" if expiring else None, str(days))

        connector = aiohttp.TCPConnector(
            resolver=_Pinned(host, address), use_dns_cache=False, force_close=True, ssl=self.client_tls()
        )
        async with aiohttp.ClientSession(
            connector=connector,
            timeout=aiohttp.ClientTimeout(total=self.step_timeout),
            trust_env=False,
            cookie_jar=aiohttp.DummyCookieJar(),
            headers={"Origin": origin, "User-Agent": "CouchloomCast/1 (+browser test)"},
        ) as session:
            cookies = await self._receiver(session, origin, seen)
            note("receiver", "pass")
            # From here on one failure does not hide the next: each has its own fix in the proxy.
            for step, check in (
                ("headers", lambda: self._headers(origin, seen)),
                ("cookies", lambda: self._cookies(session, origin, seen, cookies)),
                ("websocket", lambda: self._websocket(session, origin, seen)),
                ("page", lambda: self._page(session, origin)),
            ):
                try:
                    warning = await check()
                    note(step, "warn" if warning else "pass", warning)
                except Failed as failed:
                    note(step, "fail", failed.reason, failed.detail)

    async def _addresses(self, host: str, port: int) -> list[str]:
        if plain_address(host) is not None:
            return [host]  # an address, allowed by receiver.json
        try:
            addresses = list(await asyncio.wait_for(self.resolve(host, port), self.step_timeout))
        except (OSError, TimeoutError, UnicodeError):
            addresses = []
        if not addresses:
            raise Failed("name", "dns", host)
        for address in addresses:
            ip = ipaddress.ip_address(plain_address(address) or "0.0.0.0")
            if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
                raise Failed("name", "dns_unusable", str(ip))
        return addresses

    async def _handshake(self, host: str, port: int, addresses: list[str]) -> tuple[str, dict[str, Any]]:
        """The first address that answers, and its (verified) certificate."""
        for address in addresses:
            try:
                _reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(address, port, ssl=self.client_tls(), server_hostname=host),
                    self.step_timeout,
                )
            except ssl.SSLCertVerificationError as error:
                reason = (
                    "cert_expired"
                    if error.verify_code == CERT_EXPIRED
                    else "cert_name"
                    if error.verify_code in CERT_NAME
                    else "cert_untrusted"
                )
                raise Failed("certificate", reason) from error
            except (ssl.SSLError, ConnectionResetError) as error:
                raise Failed("certificate", "tls") from error
            except (OSError, TimeoutError):
                continue
            certificate = writer.get_extra_info("peercert")
            writer.close()
            with contextlib.suppress(OSError, TimeoutError):
                await asyncio.wait_for(writer.wait_closed(), 1.0)
            return address, certificate
        raise Failed("connection", "unreachable", f"{addresses[0]}, port {port}")

    @staticmethod
    async def _get(
        session: aiohttp.ClientSession, step: str, url: str, headers: dict[str, str] | None = None
    ) -> tuple[aiohttp.ClientResponse, bytes]:
        try:
            async with session.get(url, headers=headers, allow_redirects=False) as response:
                body = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    body += chunk
                    if len(body) > MAX_ANSWER:
                        break
                return response, bytes(body)
        except (aiohttp.ClientError, OSError, TimeoutError) as error:
            raise Failed(step, "no_answer") from error

    def _check_url(self, origin: str, seen: Seen, path: str = CHECK_PATH) -> str:
        return f"{origin}{path}?check={seen.nonce}"

    async def _receiver(self, session: aiohttp.ClientSession, origin: str, seen: Seen) -> list[str]:
        response, body = await self._get(session, "receiver", self._check_url(origin, seen))
        if response.status == 200 and self.proof(seen.nonce).encode() in body:
            return response.headers.getall("Set-Cookie", [])
        if seen.refused is not None:
            raise Failed("receiver", seen.refused, seen.peer)
        if response.status in (502, 503, 504):
            raise Failed("receiver", "proxy_unreachable", self.upstream_url())
        if 300 <= response.status < 400:
            raise Failed("receiver", "redirect")
        if response.status in (401, 403, 407):
            raise Failed("receiver", "blocked", str(response.status))
        raise Failed("receiver", "other_site", str(response.status))

    async def _headers(self, origin: str, seen: Seen) -> str | None:
        if seen.host != expected_host(origin):
            raise Failed("headers", "host_header", (seen.host or "")[:100])
        if (seen.origin or "").lower() != origin:
            raise Failed("headers", "origin_header")
        return None if seen.forwarded_for else "forwarded_for"

    async def _cookies(
        self, session: aiohttp.ClientSession, origin: str, seen: Seen, received: list[str]
    ) -> None:
        jar: SimpleCookie = SimpleCookie()
        for header in received:
            with contextlib.suppress(CookieError):
                jar.load(header)
        cookie = jar.get(CHECK_COOKIE)
        if cookie is None or cookie.value != seen.given:
            raise Failed("cookies", "cookie_dropped")
        kept = (
            cookie["secure"]
            and cookie["httponly"]
            and cookie["samesite"].lower() == "strict"
            and cookie["path"] == "/"
            and not cookie["domain"]
        )
        if not kept:
            raise Failed("cookies", "cookie_changed")
        await self._get(
            session,
            "cookies",
            self._check_url(origin, seen),
            {"Cookie": f"{CHECK_COOKIE}={seen.given}"},
        )
        if seen.cookie != seen.given:
            raise Failed("cookies", "cookie_dropped")

    async def _websocket(self, session: aiohttp.ClientSession, origin: str, seen: Seen) -> None:
        try:
            async with (
                asyncio.timeout(self.step_timeout),
                session.ws_connect(self._check_url(origin, seen, EVENTS_PATH), origin=origin) as ws,
            ):
                message = await ws.receive()
        except (aiohttp.ClientError, OSError, TimeoutError) as error:
            raise Failed("websocket", "websocket_blocked") from error
        if message.type != aiohttp.WSMsgType.TEXT or self.proof(seen.nonce) not in message.data:
            raise Failed("websocket", "websocket_blocked")

    async def _page(self, session: aiohttp.ClientSession, origin: str) -> None:
        response, body = await self._get(session, "page", origin + "/")
        if response.status != 200 or b"Couchloom Cast" not in body:
            raise Failed("page", "page_missing", str(response.status))
        if response.headers.get("Content-Security-Policy") != CSP:
            raise Failed("page", "page_headers")
