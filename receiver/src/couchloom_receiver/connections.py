"""How long, and how many at once, connections without a credential may stay on a listener.

aiohttp closes only connections that have been idle for an hour, which a reverse proxy's pool needs. Without
more, anybody on the network could hold as many as they like, each a file descriptor of the receiver.

* The TLS handshake and then the first whole request, with its body, each have ``PATIENCE`` seconds. The body
  of a later request has them too.
* At most ``STRANGERS`` connections that never carried a valid credential are open on one listener, counted
  from the moment they are accepted, before TLS. One more closes another: of the address that holds the most,
  the oldest one that the TV is not answering, else its oldest.

A connection that has carried a valid credential (a token, a cookie, or the TV's pairing code or guest invite)
is left alone, as before.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
from collections import Counter
from collections.abc import Callable, Iterator
from ssl import SSLContext
from typing import Any

from aiohttp import web

PATIENCE = 10.0
STRANGERS = 128


def holder(address: str) -> str:
    """Whose connection it is: an IPv4 address, or an IPv6 network (one computer can use all of it)."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return address
    if isinstance(ip, ipaddress.IPv4Address):
        return str(ip)
    return str(ip.ipv4_mapped or ipaddress.ip_network((ip, 64), strict=False))


class Door:
    """The connections of one listener that have shown no credential, oldest first."""

    def __init__(self, patience: float, strangers: int):
        self.patience, self.limit = patience, strangers
        self.strangers: dict[Connection, None] = {}

    def came(self, connection: Connection) -> None:
        if len(self.strangers) >= self.limit:
            [(most, _)] = Counter(c.holder for c in self.strangers).most_common(1)
            theirs = [c for c in self.strangers if c.holder == most]
            next((c for c in theirs if not c.at_work), theirs[0]).abort()
        self.strangers[connection] = None

    def forget(self, connection: Connection) -> None:
        self.strangers.pop(connection, None)


class Connection(asyncio.Protocol):
    """A connection from the moment it is accepted: TLS, when the listener has it, and then aiohttp's own
    protocol, with the door in front of both."""

    def __init__(self, door: Door, make: Callable[[], asyncio.Protocol], context: SSLContext | None):
        self.door, self.make, self.context = door, make, context
        self.holder = ""
        self.known = self.answering = False
        self.raw: asyncio.Transport | None = None
        self.handler: asyncio.Protocol | None = None
        self.securing: asyncio.Task[None] | None = None
        self.early: list[bytes] = []
        self.timer: asyncio.TimerHandle | None = None

    @property
    def at_work(self) -> bool:
        """The TV is busy for it, and does not wait for something it has yet to send."""
        return self.answering and self.timer is None

    # -- from asyncio -----------------------------------------------------------------------------------

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        assert isinstance(transport, asyncio.Transport)
        self.raw = transport
        self.holder = holder(str((transport.get_extra_info("peername") or ("",))[0]))
        self.door.came(self)
        self.wait()
        if self.context is None:
            self.begin(transport)
        else:
            transport.pause_reading()  # until TLS reads
            self.securing = asyncio.get_running_loop().create_task(self.secure(transport, self.context))

    async def secure(self, raw: asyncio.Transport, context: SSLContext) -> None:
        try:
            transport = await asyncio.get_running_loop().start_tls(raw, self, context, server_side=True)
        except (OSError, asyncio.CancelledError):  # no TLS, gone, or too late
            transport = None
        if transport is None:
            self.abort()
            return
        self.wait()
        self.begin(transport)

    def begin(self, transport: asyncio.Transport) -> None:
        self.handler = self.make()
        self.handler.connection_made(transport)
        early, self.early = self.early, []
        for data in early:
            self.handler.data_received(data)

    def data_received(self, data: bytes) -> None:
        if self.handler is None:  # asyncio may read before ``start_tls`` has returned
            self.early.append(data)
        else:
            self.handler.data_received(data)

    def connection_lost(self, exc: Exception | None) -> None:
        self.asked()
        self.door.forget(self)
        if self.handler is not None:
            self.handler.connection_lost(exc)

    def pause_writing(self) -> None:
        assert self.handler is not None
        self.handler.pause_writing()

    def resume_writing(self) -> None:
        assert self.handler is not None
        self.handler.resume_writing()

    # -- the limits -------------------------------------------------------------------------------------

    def wait(self) -> None:
        """What the other side sends next has to be whole in time."""
        self.asked()
        self.timer = asyncio.get_running_loop().call_later(self.door.patience, self.abort)

    def asked(self) -> None:
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None

    def trust(self) -> None:
        self.known = True
        self.asked()
        self.door.forget(self)

    def abort(self) -> None:
        """At once: a polite end of TLS would wait for the other side."""
        self.asked()
        self.door.forget(self)
        if self.securing is not None:
            self.securing.cancel()
        if self.raw is not None:
            self.raw.abort()


def _of(request: web.Request) -> Connection | None:
    transport = request.transport
    protocol = transport.get_protocol() if transport is not None else None
    return protocol if isinstance(protocol, Connection) else None


@contextlib.contextmanager
def answering(request: web.Request) -> Iterator[None]:
    connection = _of(request)
    if connection is None or connection.known:  # None: gone already, or a listener without a door
        yield
        return
    if not request.content.is_eof() and connection.timer is None:
        connection.wait()
    request.content.on_eof(connection.asked)
    connection.answering = True
    try:
        yield
    finally:
        connection.answering = False


def known(request: web.Request) -> None:
    """The request had a valid credential."""
    connection = _of(request)
    if connection is not None:
        connection.trust()


class Site(web.TCPSite):
    """A ``TCPSite`` with a door."""

    __slots__ = ("door",)

    def __init__(
        self, *args: Any, patience: float = PATIENCE, strangers: int = STRANGERS, **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        self.door = Door(patience, strangers)

    async def start(self) -> None:
        await web.BaseSite.start(self)
        server = self._runner.server
        assert server is not None
        self._server = await asyncio.get_running_loop().create_server(
            lambda: Connection(self.door, server, self._ssl_context),
            self._host,
            self._port,
            backlog=self._backlog,
            reuse_address=self._reuse_address,
        )

    async def stop(self) -> None:
        await super().stop()
        for connection in [c for c in self.door.strangers if c.handler is None]:
            connection.abort()  # aiohttp does not know of it yet
