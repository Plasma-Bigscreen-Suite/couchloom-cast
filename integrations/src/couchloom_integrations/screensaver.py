"""Keep the screen saver away while a phone's screen is mirrored.

Two steps, because an idle inhibition does not end a screen saver that already shows:

1. an idle inhibition through the desktop portal (``org.freedesktop.portal.Inhibit``), which a
   Flatpak may ask for without extra permissions and which Couchloom Ambient honours;
2. ``stop`` on ``org.bigscreen.Ambient`` (suite ``docs/contracts.md``, section 1), which ends an
   Ambient that shows. In the Flatpak this needs ``--talk-name=org.bigscreen.Ambient``.

Both are optional: without the portal or Ambient the mirror starts all the same.
"""

from __future__ import annotations

import json
import logging
import uuid

from dbus_next import Variant

from .bus import SessionBus, call, ok

log = logging.getLogger(__name__)

PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
INHIBIT = "org.freedesktop.portal.Inhibit"
REQUEST = "org.freedesktop.portal.Request"
IDLE = 8  # the portal's flag for "the session does not become idle"
REASON = "A phone's screen is shown on the TV"

AMBIENT = "org.bigscreen.Ambient"
AMBIENT_PATH = "/org/bigscreen/Ambient"


class ScreenSaver:
    def __init__(self, bus: SessionBus) -> None:
        self.bus = bus

    async def hold_off(self) -> str | None:
        """Hold the screen saver off and end one that shows. Returns what ``release`` needs."""
        bus = await self.bus.get()
        if bus is None:
            return None
        # The inhibition first: Ambient may start again after ``stop`` while nobody touches the TV.
        options = {"reason": Variant("s", REASON)}
        reply = await call(
            bus, PORTAL, PORTAL_PATH, INHIBIT, "Inhibit", "sua{sv}", ["", IDLE, options], start=True
        )
        handle = reply.body[0] if ok(reply) else None  # type: ignore[union-attr]
        if handle is None:
            log.info("The desktop portal does not hold the screen saver off")
        request = json.dumps({"id": str(uuid.uuid4()), "command": "stop"})
        if not ok(await call(bus, AMBIENT, AMBIENT_PATH, AMBIENT, "Execute", "s", [request])):
            log.info("Couchloom Ambient could not be asked to stop")
        return handle

    async def release(self, handle: str | None) -> None:
        bus = await self.bus.get() if handle else None
        if bus is not None:
            await call(bus, PORTAL, handle, REQUEST, "Close")  # type: ignore[arg-type]
