"""Raising a decision surface over another application, and giving the focus back afterwards.

A decision (T05 incoming cast, T17 pairing request, T08 matches, T20 recovery, T12 mirror, the
AirPlay PIN) is the
TV app's own focusable window, shown over whatever plays. Two things go wrong without care:

- an application that pauses itself when it loses focus (Stremio TV does) stays paused after the
  decision, although T05 promises "uninterrupted media";
- when the TV app's window goes, KWin may activate the home screen instead of the application
  that was in front, and the person has to find their film again.

Bigscreen Bridge already solves both for Glance, Ambient and Assist (bigscreen-bridge
``docs/protocol.md``, "Media interruptions" and "Local command and request interfaces"):

1. ``org.bigscreen.Bridge.Interruptions.Guard(owner, reason) -> id`` *before* the surface takes
   the keyboard: the bridge records what plays and pauses nothing;
2. ``org.bigscreen.Bridge.Control.Execute({"command": "focus", "app": <id>})`` after the surface
   closed: focus without content brings the application back and preserves its media state;
3. ``Interruptions.End(id)`` *after* the focus is back: the bridge resumes only a player that
   paused itself meanwhile, still holds the same content, and nobody else touched.

``owner`` must be a known component whose name is on the bus; the bridge patch adds ``cast``
(name ``org.bigscreen.Cast``, owned by ``home_assistant.CastService``). If the receiver dies, the
name goes and the bridge ends the guard by itself. Without the bridge, or with an unpatched
bridge, the surface still opens: the guard and the focus restore are skipped and logged.

A ``mirror`` surface also holds the screen saver off and ends one that shows (``screensaver.py``).

Usage by the receiver (agent 1) when it sends a ``surface`` event that raises a decision::

    ticket = await coordinator.opening("incoming_cast")   # before the TV app maps the surface
    ...                                                    # the decision is made or times out
    await coordinator.closed(ticket)                       # after the TV app has hidden it
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any

from .bus import SessionBus, call, ok
from .screensaver import ScreenSaver

log = logging.getLogger(__name__)

BRIDGE = "org.bigscreen.Bridge"
BRIDGE_PATH = "/org/bigscreen/Bridge"
INTERRUPTIONS = "org.bigscreen.Bridge.Interruptions"
CONTROL = "org.bigscreen.Bridge.Control"
STATUS = "org.bigscreen.Bridge.Status"
OWNER = "cast"
SURFACES = ("incoming_cast", "pairing_request", "match", "recovery", "mirror", "airplay_pin")
APPS = ("couchside", "stremio", "flimmer", "vacuumtube")  # the bridge's fixed application list
# The components' states in which they take the keyboard from the app under them.
PANELS = {
    "glance": ("interactive", "fullscreen"),
    "ambient": ("active",),
    "assist": ("wake", "listening", "processing", "executing", "responding", "error"),
}
FOCUS_TIMEOUT_S = 12.0  # the bridge waits for KWin to confirm the window; give it time


@dataclass(eq=False)
class Ticket:
    surface: str
    guard_id: str | None  # None: no guard (no bridge, an unpatched bridge, or the bridge refused)
    previous_app: str | None  # the bridge's id of the application in front before the surface
    closed: bool = False
    awake: asyncio.Task[str | None] | None = None  # a mirror holds the screen saver off meanwhile


class SurfaceCoordinator:
    def __init__(self, bus: SessionBus, ensure_owner=None) -> None:
        """``ensure_owner``: an async callable that makes sure ``org.bigscreen.Cast`` is owned
        (``CastService.ensure``); the bridge refuses a guard for an owner not on the bus."""
        self.bus = bus
        self.ensure_owner = ensure_owner
        self.screen_saver = ScreenSaver(bus)
        self._open: list[Ticket] = []

    async def opening(self, surface: str) -> Ticket:
        if surface not in SURFACES:
            raise ValueError(f"unknown surface {surface!r}")
        bus = await self.bus.get()
        if bus is None:
            return Ticket(surface, None, None)
        if self.ensure_owner is not None:
            await self.ensure_owner()
        previous = await self._active_app(bus)
        guard_id = None
        reply = await call(
            bus, BRIDGE, BRIDGE_PATH, INTERRUPTIONS, "Guard", "ss", [OWNER, f"surface {surface}"]
        )
        if ok(reply):
            guard_id = reply.body[0]  # type: ignore[union-attr]
        elif reply is not None:
            log.info("Bigscreen Bridge refused a guard for %s: %s", surface, reply.error_name)
        ticket = Ticket(surface, guard_id, previous)
        if surface == "mirror":  # not waited for: the surface opens without it
            ticket.awake = asyncio.create_task(self.screen_saver.hold_off())
        self._open.append(ticket)
        return ticket

    async def closed(self, ticket: Ticket, *, restore_focus: bool = True) -> None:
        """Give the focus back (unless the decision started something new, e.g. Play now) and end
        the guard, in that order. Safe to call twice."""
        if ticket.closed:
            return
        ticket.closed = True
        if ticket in self._open:
            self._open.remove(ticket)
        if ticket.awake is not None:
            await self.screen_saver.release(await ticket.awake)
        bus = await self.bus.get()
        if bus is None:
            return
        if restore_focus and ticket.previous_app in APPS:
            request = {"id": str(uuid.uuid4()), "command": "focus", "app": ticket.previous_app}
            reply = await call(
                bus,
                BRIDGE,
                BRIDGE_PATH,
                CONTROL,
                "Execute",
                "s",
                [json.dumps(request)],
                timeout_s=FOCUS_TIMEOUT_S,
            )
            if not ok(reply):
                log.info("Could not give the focus back to %s", ticket.previous_app)
        if ticket.guard_id:
            await call(bus, BRIDGE, BRIDGE_PATH, INTERRUPTIONS, "End", "s", [ticket.guard_id])

    async def close_all(self) -> None:
        for ticket in list(self._open):
            await self.closed(ticket, restore_focus=False)

    async def in_front(self) -> str | None:
        """What the TV shows, for a window of ours that lost the keyboard: ``app`` (another of the
        bridge's apps), ``panel`` (Glance, Ambient or Assist, over whatever was there) or ``home`` (no
        app the bridge knows). None without a bridge, or when KWin does not tell it."""
        bus = await self.bus.get()
        snapshot = await self._snapshot(bus) if bus is not None else {}
        if snapshot.get("available") is not True:
            return None
        components = snapshot.get("components") or {}
        for name, over in PANELS.items():
            if (components.get(name) or {}).get("state") in over:
                return "panel"
        return "home" if snapshot.get("active_app") is None else "app"

    @staticmethod
    async def _snapshot(bus) -> dict[str, Any]:
        reply = await call(bus, BRIDGE, BRIDGE_PATH, STATUS, "Status")
        try:
            snapshot = json.loads(reply.body[0]).get("snapshot") if ok(reply) else None  # type: ignore[union-attr]
        except (ValueError, AttributeError, IndexError):
            return {}
        return snapshot if isinstance(snapshot, dict) else {}

    async def _active_app(self, bus) -> str | None:
        active = (await self._snapshot(bus)).get("active_app")
        return active if isinstance(active, str) else None


async def with_surface(coordinator: SurfaceCoordinator, surface: str, show, *, restore_focus=True):
    """Convenience: guard, run ``await show()`` (which maps the surface and returns once it is
    hidden), then restore and end. ``show``'s result decides nothing here."""
    ticket = await coordinator.opening(surface)
    try:
        return await show()
    finally:
        await asyncio.shield(coordinator.closed(ticket, restore_focus=restore_focus))
