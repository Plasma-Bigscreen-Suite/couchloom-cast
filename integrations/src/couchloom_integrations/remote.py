"""``RoomControl`` on Couchloom Remote (``org.bigscreen.Remote`` at ``/org/bigscreen/Remote``).

What Remote offers, read from bigscreen-remote (``adapters/dbus_api.py``, origin/main 880475b):

- properties ``CecConnected`` (b), ``TvPower`` (s: on, standby, unknown), ``ActiveSource``
  (s: self, other, unknown), ``ActiveApp`` (s);
- methods ``PowerOn()``, ``Standby()``, ``MakeActiveSource()``, ``VolumeUp()``, ``VolumeDown()``,
  ``Mute()`` (CEC user-control steps, routed to the TV or the audio system by Remote's own
  ``cec.volume_target``), and ``SendCec(s)`` (a raw frame: never used here).

Remote has no absolute volume, so the volume mode is ``step``: up, down and mute (a CEC toggle),
never a guessed level. Navigation needs ``org.bigscreen.Remote.Navigation`` (``Press(s key)``,
property ``Keys``), which the bigscreen-remote change in ``integrations/UPSTREAM.md`` adds; without
it ``key()`` answers ``unsupported``. Text entry is not offered by Remote at all: ``text()`` is
refused unless a focused, authorized text field is reported, which nothing does yet.
"""

from __future__ import annotations

import asyncio
import logging
import time

from couchloom_protocol.ports import ControlResult, Problem, RoomState, Volume

from .bus import SessionBus, call, get_all, ok

log = logging.getLogger(__name__)

NAME = "org.bigscreen.Remote"
PATH = "/org/bigscreen/Remote"
INTERFACE = "org.bigscreen.Remote"
NAVIGATION = "org.bigscreen.Remote.Navigation"
KEYS = ("up", "down", "left", "right", "ok", "back", "home")  # the contract's closed list
TARGET_LABELS = {"tv": "TV speakers", "audio": "Audio system", "auto": "TV or audio system"}
VOLUME_METHODS = {"volume_up": "VolumeUp", "volume_down": "VolumeDown", "mute": "Mute"}


def _problem(code: str, message: str) -> ControlResult:
    return ControlResult(ok=False, problem=Problem(code, message))


class RemoteRoomControl:
    """Reads before it acts; wakes and switches only what is not already so, with bounded retries.

    ``attempts``: how many times ``MakeActiveSource`` (and ``PowerOn`` for a TV seen in standby)
    may be sent in one ``wake_and_select``; ``settle_s``: how long to watch the state after each
    attempt; ``poll_s``: how often to read it meanwhile. ``volume_target``: a name for the volume
    target shown to people (T16, P09), e.g. "Living Room speaker"; by default the name follows
    Remote's ``VolumeTarget`` when the patched Remote reports it, else none.
    """

    def __init__(
        self,
        bus: SessionBus,
        *,
        attempts: int = 3,
        settle_s: float = 4.0,
        poll_s: float = 0.5,
        volume_target: str | None = None,
        clock=time.monotonic,
    ) -> None:
        self.bus = bus
        self.attempts = max(1, attempts)
        self.settle_s = settle_s
        self.poll_s = poll_s
        self.volume_target = volume_target
        self.clock = clock
        self._wake_lock = asyncio.Lock()

    # Reading

    async def _properties(self) -> dict | None:
        bus = await self.bus.get()
        if bus is None:
            return None
        return await get_all(bus, NAME, PATH, INTERFACE)

    async def _navigation(self) -> dict | None:
        bus = await self.bus.get()
        if bus is None:
            return None
        return await get_all(bus, NAME, PATH, NAVIGATION)

    async def state(self) -> RoomState:
        props = await self._properties()
        if props is None:
            return RoomState(volume=Volume(mode="none"))
        connected = bool(props.get("CecConnected", False))
        power = props.get("TvPower", "unknown")
        target = self.volume_target
        if target is None:
            target = TARGET_LABELS.get(str(props.get("VolumeTarget", "")))
        return RoomState(
            cec_connected=connected,
            tv_power=power if power in ("on", "standby") else "unknown",
            active_source=props.get("ActiveSource") == "self",
            # Steps only while CEC is up: a step sent without it is dropped by Remote.
            volume=Volume(mode="step" if connected else "none", level=None, muted=None, target=target),
        )

    # Acting

    async def _invoke(self, member: str, interface: str = INTERFACE, signature: str = "", body=None) -> bool:
        bus = await self.bus.get()
        if bus is None:
            return False
        reply = await call(bus, NAME, PATH, interface, member, signature, body or [])
        return ok(reply)

    async def wake_and_select(self) -> ControlResult:
        """Make the TV show this PC: ``PowerOn`` only for a TV not known to be on, and
        ``MakeActiveSource`` only while another input (or an unknown one) is shown. The caller has
        checked approval, permission and ``cec.wake_and_switch``; this checks nothing of that."""
        async with self._wake_lock:
            props = await self._properties()
            if props is None:
                return _problem("player_unreachable", "Couchloom Remote is not running")
            if not props.get("CecConnected", False):
                return _problem("player_unreachable", "HDMI-CEC is not connected")
            for _ in range(self.attempts):
                power, source = props.get("TvPower"), props.get("ActiveSource")
                if power == "on" and source == "self":
                    return ControlResult(ok=True)
                # An unknown power state cannot be told from standby: Remote's own wake sends
                # "on" in that case too, and an "on" to a TV that is on changes nothing.
                if power != "on" and not await self._invoke("PowerOn"):
                    return _problem("player_unreachable", "Couchloom Remote did not accept PowerOn")
                if source != "self" and not await self._invoke("MakeActiveSource"):
                    return _problem("player_unreachable", "Couchloom Remote did not accept MakeActiveSource")
                props = await self._watch()
                if props is None:
                    return _problem("player_unreachable", "Couchloom Remote went away")
                if not props.get("CecConnected", False):
                    return _problem("player_unreachable", "HDMI-CEC was disconnected")
            if props.get("TvPower") == "on" and props.get("ActiveSource") == "self":
                return ControlResult(ok=True)
            return _problem("timeout", "The TV did not confirm that it shows this input")

    async def _watch(self) -> dict | None:
        """Read the state until it is on and active, or ``settle_s`` has passed."""
        deadline = self.clock() + self.settle_s
        props = await self._properties()
        while props is not None and self.clock() < deadline:
            if props.get("TvPower") == "on" and props.get("ActiveSource") == "self":
                break
            await asyncio.sleep(self.poll_s)
            props = await self._properties()
        return props

    async def power_off(self) -> ControlResult:
        props = await self._properties()
        if props is None:
            return _problem("player_unreachable", "Couchloom Remote is not running")
        if not props.get("CecConnected", False):
            return _problem("player_unreachable", "HDMI-CEC is not connected")
        if props.get("TvPower") == "standby":
            return ControlResult(ok=True)
        if not await self._invoke("Standby"):
            return _problem("player_unreachable", "Couchloom Remote did not accept Standby")
        return ControlResult(ok=True)

    async def volume(self, action: str, value: float | None = None) -> ControlResult:
        method = VOLUME_METHODS.get(action)
        if method is None:
            # volume_set needs a level and unmute needs to know the mute state: CEC steps have neither.
            return _problem("unsupported", "Only volume up, volume down and mute are available")
        props = await self._properties()
        if props is None:
            return _problem("player_unreachable", "Couchloom Remote is not running")
        if not props.get("CecConnected", False):
            return _problem("player_unreachable", "HDMI-CEC is not connected")
        if not await self._invoke(method):
            return _problem("player_unreachable", f"Couchloom Remote did not accept {method}")
        return ControlResult(ok=True)

    async def key(self, key: str) -> ControlResult:
        if key not in KEYS:
            return _problem("unsupported", "Not a remote key")
        navigation = await self._navigation()
        if navigation is None:
            return _problem("unsupported", "Couchloom Remote has no navigation interface")
        allowed = set(navigation.get("Keys") or ())
        if key not in allowed:
            return _problem("unsupported", "Couchloom Remote does not offer this key")
        if not await self._invoke("Press", NAVIGATION, "s", [key]):
            return _problem("player_unreachable", "Couchloom Remote did not accept the key")
        return ControlResult(ok=True)

    async def text(self, text: str) -> ControlResult:
        if not await self.text_entry_active():
            return _problem("unsupported", "No text field on the TV is waiting for text")
        return _problem("unsupported", "Text entry is not available")  # pragma: no cover - never active

    async def text_entry_active(self) -> bool:
        # Neither Remote nor KWin reports a focused text field that a phone may type into. Until a
        # verified source exists, text entry stays off (contract: only into a focused, authorized field).
        return False
