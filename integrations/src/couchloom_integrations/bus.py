"""The session bus: one lazily opened connection per process, and bounded calls on it.

Every call here has a timeout and turns a missing peer into ``None`` or ``False`` instead of an
exception, because each integration is optional: a television without Couchloom Remote, Bigscreen
Bridge or Glance keeps casting.
"""

from __future__ import annotations

import asyncio
import logging
import os
import xml.etree.ElementTree as ElementTree
from collections.abc import Awaitable, Callable
from typing import Any

from dbus_next import Message, MessageType, Variant
from dbus_next.aio import MessageBus
from dbus_next.constants import BusType, MessageFlag

log = logging.getLogger(__name__)

CALL_TIMEOUT_S = 1.5  # the bridge answers Begin and Guard within 1 s; callers wait no less than 1.5 s
PROPERTIES = "org.freedesktop.DBus.Properties"


class SessionBus:
    """Opens the session bus on first use and again after it was lost.

    ``address`` overrides ``DBUS_SESSION_BUS_ADDRESS`` (tests pass their private bus here).
    """

    def __init__(self, address: str | None = None, connect_timeout_s: float = 3.0) -> None:
        self.address = address
        self.connect_timeout_s = connect_timeout_s
        self._bus: MessageBus | None = None
        self._lock = asyncio.Lock()
        self._on_connect: list[Callable[[MessageBus], Awaitable[None]]] = []

    def on_connect(self, callback: Callable[[MessageBus], Awaitable[None]]) -> None:
        """Run ``callback(bus)`` after every (re)connection, for names and exported objects."""
        self._on_connect.append(callback)

    async def get(self) -> MessageBus | None:
        async with self._lock:
            if self._bus is not None and self._bus.connected:
                return self._bus
            self._bus = None
            if self.address is None and not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
                return None
            try:
                if self.address is not None:
                    bus = MessageBus(bus_address=self.address)
                else:
                    bus = MessageBus(bus_type=BusType.SESSION)
                self._bus = await asyncio.wait_for(bus.connect(), self.connect_timeout_s)
            except Exception as error:  # dbus-next raises plain Exception for a refused connection
                log.info("No session bus: %s", type(error).__name__)
                return None
            bus = self._bus
        for callback in self._on_connect:
            try:
                await callback(bus)
            except Exception:
                log.exception("Setting up the session bus failed")
        return bus

    def close(self) -> None:
        if self._bus is not None:
            self._bus.disconnect()
            self._bus = None


async def call(
    bus: MessageBus,
    destination: str,
    path: str,
    interface: str,
    member: str,
    signature: str = "",
    body: list[Any] | None = None,
    *,
    timeout_s: float = CALL_TIMEOUT_S,
    start: bool = False,
) -> Message | None:
    """One method call; the reply message (which may be an error), or None on timeout or failure.

    ``start=False`` sets NO_AUTO_START: asking never starts a service that is not running.
    """
    message = Message(
        destination=destination,
        path=path,
        interface=interface,
        member=member,
        signature=signature,
        body=body or [],
        flags=MessageFlag.NONE if start else MessageFlag.NO_AUTOSTART,
    )
    try:
        return await asyncio.wait_for(bus.call(message), timeout_s)
    except (TimeoutError, OSError, EOFError) as error:
        log.info("%s.%s on %s: %s", interface, member, destination, type(error).__name__)
        return None
    except Exception as error:  # a disconnected bus raises plain Exception in dbus-next
        log.info("%s.%s on %s failed: %s", interface, member, destination, type(error).__name__)
        return None


def ok(reply: Message | None) -> bool:
    return reply is not None and reply.message_type == MessageType.METHOD_RETURN


def unwrap(value: Any) -> Any:
    return value.value if isinstance(value, Variant) else value


async def get_all(bus: MessageBus, destination: str, path: str, interface: str) -> dict[str, Any] | None:
    reply = await call(bus, destination, path, PROPERTIES, "GetAll", "s", [interface])
    if not ok(reply):
        return None
    assert reply is not None
    return {name: unwrap(value) for name, value in reply.body[0].items()}


async def has_owner(bus: MessageBus, name: str) -> bool:
    reply = await call(
        bus,
        "org.freedesktop.DBus",
        "/org/freedesktop/DBus",
        "org.freedesktop.DBus",
        "NameHasOwner",
        "s",
        [name],
    )
    return ok(reply) and bool(reply.body[0])  # type: ignore[union-attr]


async def introspect_interfaces(bus: MessageBus, destination: str, path: str) -> set[str]:
    """The interface names an object offers; empty when it cannot be read."""
    reply = await call(bus, destination, path, "org.freedesktop.DBus.Introspectable", "Introspect")
    if not ok(reply):
        return set()
    try:
        root = ElementTree.fromstring(reply.body[0])  # type: ignore[union-attr]
    except ElementTree.ParseError:
        return set()
    return {node.get("name", "") for node in root.findall("interface")}
