"""A filtering HTTP proxy that every network request of the direct player goes through.

mpv (FFmpeg underneath) is started with a clean environment and given this proxy through its
``http-proxy`` property (set over the private IPC socket, so the credential is never on a
command line). FFmpeg then sends:

- ``https``: ``CONNECT host:port`` (its ``tls`` protocol tunnels through ``httpproxy``);
- ``http``: an absolute-form request ``GET http://host/path``;

for the first URL and for everything nested: HLS variant playlists, segments and keys, DASH
segments, and every redirect hop (FFmpeg follows redirects with a new request). For each one
the proxy checks the credential, resolves the host itself with the shared ``netguard.Policy``,
refuses non-public addresses with ``403``, and connects to exactly the checked address. A plain
HTTP request gets ``Connection: close`` so no later request can ride a connection checked for
another host. Other methods, ``CONNECT`` to ports other than 443/80/8443 and requests without
the credential are refused. Every decision is kept (host and verdict only, never the path) in
``decisions`` for tests and diagnostics.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import secrets
from dataclasses import dataclass
from urllib.parse import urlsplit

from .netguard import Blocked, Policy, parse_target

MAX_HEADER = 32768
CONNECT_PORTS = (443, 8443, 80)


@dataclass(frozen=True, slots=True)
class Decision:
    method: str
    host: str
    port: int
    allowed: bool
    reason: str = ""


class FilteringProxy:
    def __init__(self, policy: Policy, *, max_connections: int = 32, idle: float = 60.0):
        self.policy = policy
        self.user = "cast"
        self.password = secrets.token_urlsafe(24)
        self.max_connections = max_connections
        self.idle = idle
        self.decisions: list[Decision] = []
        self._server: asyncio.AbstractServer | None = None
        self._active = 0
        self.port = 0

    @property
    def url(self) -> str:
        return f"http://{self.user}:{self.password}@127.0.0.1:{self.port}"

    async def start(self) -> None:
        if self._server is None:
            self._server = await asyncio.start_server(self._client, "127.0.0.1", 0, limit=MAX_HEADER)
            self.port = self._server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._server.wait_closed(), 2)
            self._server = None

    def _record(self, method: str, host: str, port: int, allowed: bool, reason: str = "") -> None:
        self.decisions.append(Decision(method, host, port, allowed, reason))
        del self.decisions[:-500]

    def _authorized(self, headers: dict[str, str]) -> bool:
        value = headers.get("proxy-authorization", "")
        expected = "Basic " + base64.b64encode(f"{self.user}:{self.password}".encode()).decode()
        return secrets.compare_digest(value.encode(), expected.encode())

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._active >= self.max_connections:
            await _reply(writer, 503, "Busy")
            await _close(writer)
            return
        self._active += 1
        try:
            async with asyncio.timeout(self.idle):
                head = await reader.readuntil(b"\r\n\r\n")
            await self._handle(head, reader, writer)
        except (
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
            TimeoutError,
            ConnectionError,
            ValueError,
        ):
            pass
        finally:
            self._active -= 1
            await _close(writer)

    async def _handle(self, head: bytes, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        lines = head.decode("latin-1").split("\r\n")
        method, target, _version = [*lines[0].split(" "), "", "", ""][:3]
        headers: dict[str, str] = {}
        raw_headers: list[tuple[str, str]] = []
        for line in lines[1:]:
            if ":" in line:
                name, value = line.split(":", 1)
                headers[name.strip().lower()] = value.strip()
                raw_headers.append((name.strip(), value.strip()))
        if not self._authorized(headers):
            self._record(method, "", 0, False, "credential")
            await _reply(
                writer,
                407,
                "Proxy Authentication Required",
                b'Proxy-Authenticate: Basic realm="Couchloom Cast"\r\n',
            )
            return
        if method == "CONNECT":
            host, _, port_text = target.rpartition(":")
            host = host.strip("[]").lower()
            port = int(port_text) if port_text.isdigit() else 0
            if port not in CONNECT_PORTS:
                self._record(method, host, port, False, "port")
                await _reply(writer, 403, "Forbidden")
                return
            url = f"https://{host}:{port}/"
        elif method in ("GET", "HEAD"):
            url = target
            parts = urlsplit(url)
            if parts.scheme != "http":
                self._record(method, parts.hostname or "", 0, False, "scheme")
                await _reply(writer, 403, "Forbidden")
                return
        else:
            self._record(method, "", 0, False, "method")
            await _reply(writer, 405, "Method Not Allowed")
            return
        try:
            checked = parse_target(url)
            addresses = await self.policy.addresses(checked.host, checked.port)
        except Blocked as exc:
            self._record(method, _host_of(url), 0, False, exc.code)
            await _reply(writer, 403, "Forbidden")
            return
        dial_host, dial_port = self.policy.network.target(addresses[0], checked.port)
        try:
            async with asyncio.timeout(15):
                up_reader, up_writer = await asyncio.open_connection(dial_host, dial_port)
        except (OSError, TimeoutError):
            self._record(method, checked.host, checked.port, False, "unreachable")
            await _reply(writer, 502, "Bad Gateway")
            return
        self._record(method, checked.host, checked.port, True)
        try:
            if method == "CONNECT":
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
            else:
                parts = urlsplit(url)
                path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
                out = [f"{method} {path} HTTP/1.1"]
                for name, value in raw_headers:
                    if name.lower() in (
                        "proxy-authorization",
                        "proxy-connection",
                        "connection",
                        "keep-alive",
                    ):
                        continue
                    out.append(f"{name}: {value}")
                out.append("Connection: close")
                up_writer.write(("\r\n".join(out) + "\r\n\r\n").encode("latin-1"))
                await up_writer.drain()
                # One request per connection: the answer goes back, then both sides close.
                await _pipe(up_reader, writer, self.idle)
                return
            await _pipe_both(reader, writer, up_reader, up_writer, self.idle)
        finally:
            await _close(up_writer)


def _host_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "")[:253]
    except ValueError:
        return ""


async def _close(writer: asyncio.StreamWriter) -> None:
    writer.close()
    with contextlib.suppress(Exception):
        await writer.wait_closed()


async def _reply(writer: asyncio.StreamWriter, status: int, reason: str, extra: bytes = b"") -> None:
    with contextlib.suppress(ConnectionError):
        writer.write(
            f"HTTP/1.1 {status} {reason}\r\n".encode()
            + extra
            + b"Content-Length: 0\r\nConnection: close\r\n\r\n"
        )
        await writer.drain()


async def _pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter, idle: float) -> None:
    try:
        while True:
            async with asyncio.timeout(idle):
                data = await src.read(65536)
            if not data:
                break
            dst.write(data)
            await dst.drain()
    except (ConnectionError, TimeoutError):
        pass
    finally:
        with contextlib.suppress(Exception):
            if dst.can_write_eof():
                dst.write_eof()


async def _pipe_both(cr, cw, ur, uw, idle: float) -> None:
    await asyncio.gather(_pipe(cr, uw, idle), _pipe(ur, cw, idle))
