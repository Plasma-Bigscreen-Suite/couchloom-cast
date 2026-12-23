"""Taking the TV's sound output for a cast, and giving it back.

With Dolby or DTS passthrough one application has the sound output to itself: Stremio TV often holds
the ALSA device directly, and a plain pause leaves it open. A cast that makes sound then stays silent.
So before one starts, the receiver asks Bigscreen Bridge to pause what plays *and* have it close its
output, and waits for the answer (bigscreen-bridge ``docs/protocol.md``, "Media interruptions"):

1. ``Interruptions.Begin(owner, reason, {"release_audio": true, "resume": …})`` answers within 3 s and
   says per player whether it let go: true, false (not in time) or null (the app cannot tell);
2. the cast plays, whatever the answer was;
3. ``Interruptions.End(id, {"resume": …})`` once the cast's own output is closed.

``resume`` is the TV's setting for what a cast paused. It is given at ``Begin`` too, because that one
applies when this process dies: its name leaves the bus and the bridge ends the interruption.

Older bridges, found out by their error because introspection does not tell:

- ``InvalidArgs`` (v0.14.0): ``Begin`` does not know ``resume``. Asked again without it;
- ``UnknownMethod`` (v0.13.1 and older): no options at all. The plain ``Begin`` pauses, and nothing
  says whether the output is free.

With either, a film that is to stay paused is paused once more by an explicit command. That takes it
back from the bridge, so neither ``End`` nor a crash resumes it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import Any

from couchloom_protocol.ports import SoundHold
from dbus_next import Message

from .bus import SessionBus, call, ok
from .focus import BRIDGE, BRIDGE_PATH, CONTROL, INTERRUPTIONS, OWNER, STATUS

log = logging.getLogger(__name__)

REASON = "sound for a cast"
BEGIN_TIMEOUT_S = 4.5  # the bridge answers within 3 s, and asks for at least 4
END_TIMEOUT_S = 5.0  # it may wait for a player to go on
INVALID_ARGS = "org.freedesktop.DBus.Error.InvalidArgs"
UNKNOWN_METHOD = "org.freedesktop.DBus.Error.UnknownMethod"


def players_playing(snapshot: Mapping[str, Any]) -> dict[str, tuple[str | None, str]]:
    """What ``Begin`` would pause: the bridge's player id -> (its app or None, a name for people)."""
    names = {a.get("id"): a.get("name") for a in snapshot.get("apps") or [] if isinstance(a, dict)}
    found = {}
    for player in snapshot.get("sessions") or []:
        if (
            isinstance(player, dict)
            and player.get("state") == "playing"
            and player.get("available", True)
            and player.get("role") != "music_assistant"
        ):
            app = player.get("app")
            found[str(player.get("id"))] = (app, _name(names, app, player.get("name")))
    return found


def _name(names: Mapping[Any, Any], app: Any, own: Any = None) -> str:
    return str(names.get(app) or own or app or "another app")[:64]


class SoundOutput:
    """The receiver's ``SoundOutput`` port."""

    def __init__(self, bus: SessionBus, ensure_owner=None) -> None:
        """``ensure_owner``: as for ``focus.SurfaceCoordinator``."""
        self.bus = bus
        self.ensure_owner = ensure_owner

    async def playing(self) -> tuple[str, ...]:
        bus = await self.bus.get()
        if bus is None:
            return ()
        return tuple(name for _, name in players_playing(await self._snapshot(bus)).values())

    async def take(self, *, resume: bool) -> SoundHold | None:
        bus = await self.bus.get()
        if bus is None:
            return None
        if self.ensure_owner is not None:
            await self.ensure_owner()
        before = await self._snapshot(bus)  # an older bridge does not say what it paused
        reply = await self._begin(bus, {"release_audio": True, "resume": resume})
        kept = True  # whether the bridge knows what to do when this process dies
        if _error(reply) == INVALID_ARGS:
            kept = False
            reply = await self._begin(bus, {"release_audio": True})
        if _error(reply) == UNKNOWN_METHOD:
            return await self._take_plainly(bus, players_playing(before), resume)
        if not ok(reply):
            return self._refused(reply)
        try:
            answer = json.loads(reply.body[0])  # type: ignore[union-attr]
            hold_id, players = str(answer["interruption_id"]), list(answer.get("players") or [])
        except (ValueError, TypeError, KeyError):
            log.warning("Bigscreen Bridge gave an unreadable answer about the sound output")
            return None
        names = {a.get("id"): a.get("name") for a in before.get("apps") or []}
        known = players_playing(before)
        silent = [p for p in players if p.get("released") is not True]
        busy = any(p.get("released") is False for p in silent)
        hold = SoundHold(
            hold_id,
            "busy" if busy else "unknown" if silent else "free",
            tuple(known.get(p.get("player"), (None, _name(names, p.get("app"))))[1] for p in silent),
        )
        if not kept and not resume:
            await self._pause(bus, (p.get("app") for p in players))
            hold = replace(hold, left_paused=True)
        return hold

    async def _take_plainly(
        self, bus, players: Mapping[str, tuple[str | None, str]], resume: bool
    ) -> SoundHold | None:
        reply = await self._begin(bus, None)
        if not ok(reply):
            return self._refused(reply)
        if not resume:
            await self._pause(bus, (app for app, _ in players.values()))
        return SoundHold(
            reply.body[0],  # type: ignore[union-attr]
            "unknown",
            tuple(name for _, name in players.values()),
            options=False,
            left_paused=not resume,
        )

    async def release(self, hold: SoundHold, *, resume: bool) -> None:
        bus = await self.bus.get()
        if bus is None:
            return
        body, signature = [hold.hold_id], "s"
        if hold.options:
            body, signature = [hold.hold_id, json.dumps({"resume": resume})], "ss"
        elif not resume and not hold.left_paused:  # changed since: the plain End would resume it
            await self._pause(bus, await self._held(bus, hold.hold_id))
        await call(bus, BRIDGE, BRIDGE_PATH, INTERRUPTIONS, "End", signature, body, timeout_s=END_TIMEOUT_S)

    # -- the bridge's calls ---------------------------------------------------------------------
    @staticmethod
    async def _begin(bus, options: Mapping[str, bool] | None) -> Message | None:
        body = [OWNER, REASON] + ([] if options is None else [json.dumps(options)])
        return await call(
            bus,
            BRIDGE,
            BRIDGE_PATH,
            INTERRUPTIONS,
            "Begin",
            "s" * len(body),
            body,
            timeout_s=BEGIN_TIMEOUT_S,
        )

    @staticmethod
    def _refused(reply: Message | None) -> None:
        if reply is not None:
            log.info("Bigscreen Bridge refused to free the sound output: %s", reply.error_name)

    @staticmethod
    async def _snapshot(bus) -> dict[str, Any]:
        reply = await call(bus, BRIDGE, BRIDGE_PATH, STATUS, "Status")
        try:
            snapshot = json.loads(reply.body[0]).get("snapshot") if ok(reply) else None  # type: ignore[union-attr]
        except (ValueError, AttributeError):
            return {}
        return snapshot if isinstance(snapshot, dict) else {}

    @staticmethod
    async def _held(bus, hold_id: str) -> list[str | None]:
        """The apps an interruption still holds, from its players' ids (``app:<app>``)."""
        reply = await call(bus, BRIDGE, BRIDGE_PATH, INTERRUPTIONS, "List")
        rows = json.loads(reply.body[0]) if ok(reply) else []  # type: ignore[union-attr]
        players = next((row.get("players") or [] for row in rows if row.get("id") == hold_id), [])
        return [p.removeprefix("app:") for p in players if p.startswith("app:")]

    @staticmethod
    async def _pause(bus, apps: Iterable[str | None]) -> None:
        async def pause(app: str) -> None:
            request = json.dumps({"id": str(uuid.uuid4()), "command": "pause", "app": app})
            await call(bus, BRIDGE, BRIDGE_PATH, CONTROL, "Execute", "s", [request], timeout_s=END_TIMEOUT_S)

        await asyncio.gather(*(pause(app) for app in dict.fromkeys(apps) if app))


def _error(reply: Message | None) -> str | None:
    return reply.error_name if reply is not None and not ok(reply) else None
