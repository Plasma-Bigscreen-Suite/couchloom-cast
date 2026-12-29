"""How long, and how many at once, connections without a credential may stay on a listener.

aiohttp closes only connections that have been idle for an hour, which a reverse proxy's pool needs. Without
more, anybody on the network could hold as many as they like, each a file descriptor of the receiver.

* The TLS handshake and then the first whole request each have ``PATIENCE`` seconds.
* At most ``STRANGERS`` connections that never carried a valid credential are open on one listener. One more
  closes another: the oldest that is not being answered, else the oldest.

A connection that has carried a valid credential is left alone, as before.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Iterator
from typing import Any

from aiohttp import web

PATIENCE = 10.0
STRANGERS = 128


class Door:
    """The connections of one listener that have shown no credential, oldest first."""

    def __init__(self, patience: float, strangers: int):
        self.patience, self.limit = patience, strangers
        self.strangers: dict[Connection, None] = {}

    def came(self, connection: Connection) -> None:
        if len(self.strangers) >= self.limit:
            idle = (c for c in self.strangers if not c.answering)
            next(idle, next(iter(self.strangers))).abort()
        self.strangers[connection] = None

    def forget(self, connection: Connection) -> None:
        self.strangers.pop(connection, None)


class Connection(asyncio.Protocol):
    """aiohttp's own protocol for a connection, with the door in front of it."""

    def __init__(self, door: Door, handler: asyncio.Protocol):
        self.door, self.handler = door, handler
        self.answering = False
        self.transport: asyncio.Transport | None = None
        self.timer: asyncio.TimerHandle | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        assert isinstance(transport, asyncio.Transport)
        self.transport = transport
        self.timer = asyncio.get_running_loop().call_later(self.door.patience, self.abort)
        self.door.came(self)
        self.handler.connection_made(transport)

    def connection_lost(self, exc: Exception | None) -> None:
        self.asked()
        self.door.forget(self)
        self.handler.connection_lost(exc)

    def data_received(self, data: bytes) -> None:
        self.handler.data_received(data)

    def eof_received(self) -> bool | None:
        return self.handler.eof_received()

    def pause_writing(self) -> None:
        self.handler.pause_writing()

    def resume_writing(self) -> None:
        self.handler.resume_writing()

    def asked(self) -> None:
        """A whole request has come."""
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None

    def abort(self) -> None:
        """At once: a polite end of TLS would wait for the other side."""
        self.door.forget(self)
        if self.transport is not None:
            self.transport.abort()


def _of(request: web.Request) -> Connection | None:
    transport = request.transport
    protocol = transport.get_protocol() if transport is not None else None
    return protocol if isinstance(protocol, Connection) else None


@contextlib.contextmanager
def answering(request: web.Request) -> Iterator[None]:
    connection = _of(request)
    if connection is None:  # gone already, or a listener without a door
        yield
        return
    connection.asked()
    connection.answering = True
    try:
        yield
    finally:
        connection.answering = False


def known(request: web.Request) -> None:
    """The request had a valid credential."""
    connection = _of(request)
    if connection is not None:
        connection.door.forget(connection)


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
            lambda: Connection(self.door, server()),
            self._host,
            self._port,
            ssl=self._ssl_context,
            ssl_handshake_timeout=self.door.patience if self._ssl_context else None,
            backlog=self._backlog,
            reuse_address=self._reuse_address,
        )
