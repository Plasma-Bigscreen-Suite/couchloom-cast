"""Fakes of Couchloom Remote, Bigscreen Bridge's local interfaces and Glance, on a private bus.

They speak the interfaces as the real services define them (bigscreen-remote ``dbus_api.py``;
bigscreen-bridge ``local.py``, ``status.py``, ``components.py``; contracts sections 1, 2 and 5)
and record what they were asked, so tests can assert what was and was not sent.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from dbus_next import DBusError, Message, MessageType
from dbus_next.aio import MessageBus
from dbus_next.constants import NameFlag, PropertyAccess, RequestNameReply
from dbus_next.service import ServiceInterface, dbus_property, method

from .private_bus import require_private

REMOTE = ("org.bigscreen.Remote", "/org/bigscreen/Remote")
BRIDGE = ("org.bigscreen.Bridge", "/org/bigscreen/Bridge")
GLANCE = ("org.bigscreen.Glance", "/org/bigscreen/Glance")
CAST = ("org.bigscreen.Cast", "/org/bigscreen/Cast")
AMBIENT = ("org.bigscreen.Ambient", "/org/bigscreen/Ambient")
PORTAL = ("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop")
NAV_KEYS = ["up", "down", "left", "right", "ok", "back", "home"]


async def _own(bus: MessageBus, name: str) -> None:
    if await bus.request_name(name, NameFlag.DO_NOT_QUEUE) != RequestNameReply.PRIMARY_OWNER:
        raise RuntimeError(f"{name} is already owned on the private bus")


async def connect(address: str) -> MessageBus:
    return await MessageBus(bus_address=require_private(address)).connect()


# Couchloom Remote


@dataclass
class Tv:
    """What the fake Remote reports. ``wakes``: whether PowerOn and MakeActiveSource take effect."""

    connected: bool = True
    power: str = "on"  # on | standby | unknown
    source: str = "self"  # self | other | unknown
    wakes: bool = True
    switches: bool = True
    volume_target: str = "auto"
    keys: list[str] = field(default_factory=lambda: list(NAV_KEYS))  # what Navigation offers
    refuses: tuple[str, ...] = ()  # methods answered with an error, as a Remote whose CEC write fails
    readable: bool = True  # False: reading the properties fails, as when Remote goes away
    on_call: Callable[[str], None] | None = None  # sees each method name as the call arrives
    calls: list[str] = field(default_factory=list)

    def called(self, member: str) -> None:
        self.calls.append(member)
        if self.on_call is not None:
            self.on_call(member)
        if member.split(" ")[0] in self.refuses:
            raise DBusError("org.bigscreen.Remote.Error.Failed", f"{member} failed")

    def read(self, value: Any) -> Any:
        if not self.readable:
            raise DBusError("org.bigscreen.Remote.Error.Failed", "Remote is going away")
        return value


class _RemoteInterface(ServiceInterface):
    def __init__(self, tv: Tv) -> None:
        super().__init__("org.bigscreen.Remote")
        self.tv = tv

    def _changed(self) -> None:
        self.emit_properties_changed(
            {"TvPower": self.tv.power, "ActiveSource": self.tv.source, "CecConnected": self.tv.connected}
        )

    @method()
    def PowerOn(self):
        self.tv.called("PowerOn")
        if self.tv.connected and self.tv.wakes:
            self.tv.power = "on"
            self._changed()

    @method()
    def Standby(self):
        self.tv.called("Standby")
        if self.tv.connected:
            self.tv.power = "standby"
            self._changed()

    @method()
    def MakeActiveSource(self):
        self.tv.called("MakeActiveSource")
        if self.tv.connected and self.tv.switches:
            self.tv.source = "self"
            self._changed()

    @method()
    def VolumeUp(self):
        self.tv.called("VolumeUp")

    @method()
    def VolumeDown(self):
        self.tv.called("VolumeDown")

    @method()
    def Mute(self):
        self.tv.called("Mute")

    @method()
    def SendCec(self, frame: "s"):
        self.tv.called(f"SendCec {frame}")

    @dbus_property(access=PropertyAccess.READ)
    def TvPower(self) -> "s":
        return self.tv.read(self.tv.power)

    @dbus_property(access=PropertyAccess.READ)
    def ActiveSource(self) -> "s":
        return self.tv.source

    @dbus_property(access=PropertyAccess.READ)
    def CecConnected(self) -> "b":
        return self.tv.connected

    @dbus_property(access=PropertyAccess.READ)
    def ActiveApp(self) -> "s":
        return ""


class _PatchedRemoteInterface(_RemoteInterface):
    """The same with ``VolumeTarget``, as the Remote patch adds it."""

    @dbus_property(access=PropertyAccess.READ)
    def VolumeTarget(self) -> "s":
        return self.tv.volume_target


class _NavigationInterface(ServiceInterface):
    """``org.bigscreen.Remote.Navigation`` as in the bigscreen-remote change (UPSTREAM.md)."""

    def __init__(self, tv: Tv) -> None:
        super().__init__("org.bigscreen.Remote.Navigation")
        self.tv = tv

    @method()
    def Press(self, key: "s"):
        if key not in NAV_KEYS:
            raise DBusError("org.bigscreen.Remote.Error.InvalidKey", "Not a navigation key")
        self.tv.called(f"Press {key}")

    @dbus_property(access=PropertyAccess.READ)
    def Keys(self) -> "as":
        return list(self.tv.keys)


class FakeRemote:
    def __init__(self, tv: Tv | None = None, *, navigation: bool = True) -> None:
        self.tv = tv or Tv()
        self.navigation = navigation
        self.bus: MessageBus | None = None

    async def start(self, address: str) -> "FakeRemote":
        self.bus = await connect(address)
        main = _PatchedRemoteInterface(self.tv) if self.navigation else _RemoteInterface(self.tv)
        self.bus.export(REMOTE[1], main)
        if self.navigation:
            self.bus.export(REMOTE[1], _NavigationInterface(self.tv))
        await _own(self.bus, REMOTE[0])
        return self

    def stop(self) -> None:
        if self.bus is not None:
            self.bus.disconnect()
            self.bus = None


# Bigscreen Bridge (local interfaces only)


class _Interruptions(ServiceInterface):
    def __init__(self, bridge: "FakeBridge") -> None:
        super().__init__("org.bigscreen.Bridge.Interruptions")
        self.bridge = bridge

    async def _start(
        self, owner: str, reason: str, pause: bool, options: dict[str, bool] | None = None
    ) -> str:
        if owner not in self.bridge.owners:
            raise DBusError(
                "org.bigscreen.Bridge.Error.InvalidOwner", "The owner must be glance, ambient or assist"
            )
        name = "org.bigscreen." + owner.capitalize()
        if not await self.bridge.name_owned(name):
            raise DBusError("org.bigscreen.Bridge.Error.UnknownOwner", "The owner is not on the session bus")
        self.bridge.counter += 1
        interruption = f"i{self.bridge.counter}"
        self.bridge.interruptions[interruption] = {"owner": owner, "reason": reason, "pause": pause}
        entry = ("Guard" if not pause else "Begin", owner, reason)
        self.bridge.log.append(entry if options is None else (*entry, options))
        self.bridge.hold(interruption, pause, options or {})
        return interruption

    def _options(self, text: str, known: set[str] | None) -> dict[str, bool]:
        if self.bridge.begin_options is None or known is None:
            raise DBusError("org.freedesktop.DBus.Error.UnknownMethod", "This bridge has no options")
        options = json.loads(text)
        if options.keys() - known:
            raise DBusError("org.freedesktop.DBus.Error.InvalidArgs", f"Only {sorted(known)} are known")
        return options

    # As on the real bridge, `Begin` and `End` exist twice and the signature of the call chooses.
    @method(name="Begin")
    async def BeginOptions(self, owner: "s", reason: "s", options: "s") -> "s":
        chosen = self._options(options, self.bridge.begin_options)
        if self.bridge.answer is not None:
            return self.bridge.answer
        interruption = await self._start(owner, reason, True, chosen)
        return json.dumps(
            {"interruption_id": interruption, "players": self.bridge.interruptions[interruption]["sound"]}
        )

    @method(name="Begin")
    async def Begin_(self, owner: "s", reason: "s") -> "s":
        return await self._start(owner, reason, True)

    @method()
    async def Guard(self, owner: "s", reason: "s") -> "s":
        return await self._start(owner, reason, False)

    @method(name="End")
    def EndOptions(self, interruption_id: "s", options: "s"):
        chosen = self._options(options, {"resume"})
        self.bridge.log.append(("End", interruption_id, chosen))
        self.bridge.end(interruption_id, chosen.get("resume"))

    @method(name="End")
    def End_(self, interruption_id: "s"):
        self.bridge.log.append(("End", interruption_id))
        self.bridge.end(interruption_id)

    @method()
    def List(self) -> "s":
        shown = ("owner", "reason", "pause", "players")
        rows = self.bridge.interruptions.items()
        return json.dumps([{"id": k, **{name: v[name] for name in shown}} for k, v in rows])


class _Control(ServiceInterface):
    def __init__(self, bridge: "FakeBridge") -> None:
        super().__init__("org.bigscreen.Bridge.Control")
        self.bridge = bridge

    @method()
    async def Execute(self, request: "s") -> "s":
        data = json.loads(request)
        self.bridge.log.append(("Control", data.get("command"), data.get("app")))
        if data.get("command") == "pause" and self.bridge.take_back(data.get("app")):
            return json.dumps({"id": data.get("id", ""), "ok": True, "result": {}})
        if self.bridge.apps is not None:
            # End-to-end: the app models of the adapters' fake bridge answer (play, seek, focus ...).
            reply = await self.bridge.apps(request)
            if data.get("command") == "focus" and json.loads(reply).get("ok"):
                self.bridge.active_app = data.get("app")
            return reply
        if data.get("command") == "focus" and data.get("app") in (
            "couchside",
            "stremio",
            "flimmer",
            "vacuumtube",
        ):
            self.bridge.active_app = data["app"]
            return json.dumps({"id": data.get("id", ""), "ok": True, "result": {}})
        return json.dumps(
            {"id": data.get("id", ""), "ok": False, "error": {"code": "unsupported", "message": "x"}}
        )


class _Status(ServiceInterface):
    def __init__(self, bridge: "FakeBridge") -> None:
        super().__init__("org.bigscreen.Bridge.Status")
        self.bridge = bridge

    @method()
    def Status(self) -> "s":
        return json.dumps(
            {
                "snapshot": {
                    "type": "state",
                    "protocol": 1,
                    "device_id": "00000000-0000-4000-8000-000000000b1d",
                    "name": "Living Room TV",
                    "active_app": self.bridge.active_app,
                    "available": self.bridge.available,
                    "apps": [
                        {"id": p["app"], "name": p["name"]} for p in self.bridge.players.values() if p["app"]
                    ],
                    "sessions": [
                        {"id": key, "available": True, "role": "video", **player}
                        for key, player in self.bridge.players.items()
                    ],
                    "components": dict(self.bridge.components),
                    "features": ["components", "events", "interruptions", "overlay_lifecycle"]
                    + (["cast"] if "cast" in self.bridge.owners else []),
                },
                "diagnostics": {"websocket": {"clients": self.bridge.clients}},
                "pairing": None,
            }
        )


class FakeBridge:
    """``patched``: whether ``cast`` is a known component (the bridge patch); an unpatched bridge
    refuses a ``cast`` guard with InvalidOwner and does not watch ``org.bigscreen.Cast``.

    ``players`` are what else plays on the TV (``film``): ``Begin`` pauses those that play and, asked
    for the sound, has them close their output; ``End`` resumes them by the real bridge's rules, and so
    does ``org.bigscreen.Cast`` leaving the bus. ``begin_options`` are the options ``Begin`` knows:
    without ``resume`` it is bridge v0.14.0, and None is v0.13.1 or older, without the forms with
    options. ``answer`` replaces what ``Begin`` with options says.

    Like the real bridge's ``ComponentHook`` it re-reads ``get_state`` after each ``StateChanged``
    and counts reads, so a test can see a feedback loop as a growing count.
    """

    def __init__(
        self, *, patched: bool = True, active_app: str | None = "vacuumtube", clients: int = 1
    ) -> None:
        self.owners = ("glance", "ambient", "assist", "cast") if patched else ("glance", "ambient", "assist")
        self.active_app = active_app
        self.available = True  # KWin tells it about the windows
        self.clients = clients
        # async (Control request JSON) -> reply JSON; None: only ``focus`` is understood.
        self.apps: Callable[[str], Awaitable[str]] | None = None
        self.counter = 0
        self.interruptions: dict[str, dict[str, Any]] = {}
        self.players: dict[str, dict[str, Any]] = {}
        self.begin_options: set[str] | None = {"release_audio", "resume"}
        self.answer: str | None = None
        self.log: list[tuple] = []
        self.components: dict[str, Any] = {}
        self.state_changed = 0
        self.reads = 0
        self._tasks: set[asyncio.Task] = set()
        self.bus: MessageBus | None = None

    async def start(self, address: str) -> "FakeBridge":
        self.bus = await connect(address)
        for interface in (_Interruptions(self), _Control(self), _Status(self)):
            self.bus.export(BRIDGE[1], interface)
        await _own(self.bus, BRIDGE[0])
        if "cast" in self.owners:
            await self._watch_cast()
        return self

    def film(
        self, app: str | None = "stremio", name: str = "Stremio TV", *, closes: bool | None = True
    ) -> dict[str, Any]:
        """A film that nobody cast plays. ``closes``: whether its app closes the sound output when it
        is asked to; None: an app that cannot tell. ``app`` None: one known through MPRIS only."""
        player = {"app": app, "name": name, "state": "playing", "closes": closes}
        player["audio_open"] = None if closes is None else True
        self.players[f"app:{app}" if app else f"mpris:{name}"] = player
        return player

    def hold(self, interruption: str, pause: bool, options: dict[str, bool]) -> None:
        record = self.interruptions[interruption]
        held = {key for key, player in self.players.items() if player["state"] == "playing"}
        for other in self.interruptions.values():
            held |= set(other.get("players", ())) if pause else set()
        sound = [k for k, p in self.players.items() if k in held or p["audio_open"]]
        record.update(players=sorted(held), resume=options.get("resume"), sound=[])
        for key in held if pause else ():
            self.players[key]["state"] = "paused"
        for key in sound if options.get("release_audio") else ():
            player = self.players[key]
            if player["closes"]:
                player["audio_open"] = False
            record["sound"].append({"player": key, "app": player["app"], "released": player["closes"]})

    def take_back(self, app: str | None) -> bool:
        """Somebody commands the player: no interruption resumes it any more."""
        key = f"app:{app}"
        if key not in self.players:
            return False
        self.players[key]["state"] = "paused"
        for record in self.interruptions.values():
            record["players"] = [k for k in record["players"] if k != key]
        return True

    def end(self, interruption: str, resume: bool | None = None) -> None:
        record = self.interruptions.pop(interruption, None)
        if record is None:
            return
        if (record["resume"] if resume is None else resume) is False:
            for other in self.interruptions.values():  # one that says false is enough
                other["players"] = [k for k in other["players"] if k not in record["players"]]
            return
        for key in record["players"]:
            if not any(key in other["players"] for other in self.interruptions.values()):
                self.players[key]["state"] = "playing"

    async def name_owned(self, name: str) -> bool:
        assert self.bus is not None
        reply = await self.bus.call(
            Message(
                destination="org.freedesktop.DBus",
                path="/org/freedesktop/DBus",
                interface="org.freedesktop.DBus",
                member="NameHasOwner",
                signature="s",
                body=[name],
            )
        )
        return bool(reply.body[0])

    async def _watch_cast(self) -> None:
        assert self.bus is not None
        rule = f"type='signal',path='{CAST[1]}',interface='{CAST[0]}',member='StateChanged'"
        await self.bus.call(
            Message(
                destination="org.freedesktop.DBus",
                path="/org/freedesktop/DBus",
                interface="org.freedesktop.DBus",
                member="AddMatch",
                signature="s",
                body=[rule],
            )
        )

        # Like the bridge's ComponentHook: read the component when its name appears, forget it
        # when the name goes, and re-read after each StateChanged.
        owners = f"type='signal',interface='org.freedesktop.DBus',member='NameOwnerChanged',arg0='{CAST[0]}'"
        await self.bus.call(
            Message(
                destination="org.freedesktop.DBus",
                path="/org/freedesktop/DBus",
                interface="org.freedesktop.DBus",
                member="AddMatch",
                signature="s",
                body=[owners],
            )
        )
        if await self.name_owned(CAST[0]):
            await self.refresh_cast()

        def on_signal(message: Message) -> None:
            is_signal = message.message_type == MessageType.SIGNAL
            if is_signal and message.member == "NameOwnerChanged" and message.body[0] == CAST[0]:
                if message.body[2]:
                    task = asyncio.ensure_future(self.refresh_cast())
                    self._tasks.add(task)
                    task.add_done_callback(self._tasks.discard)
                else:
                    self.components.pop("cast", None)
                    for key in [k for k, v in self.interruptions.items() if v["owner"] == "cast"]:
                        self.end(key)
                return
            if is_signal and message.member == "StateChanged" and message.interface == CAST[0]:
                self.state_changed += 1
                task = asyncio.ensure_future(self.refresh_cast())
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

        self.bus.add_message_handler(on_signal)

    async def cast(self, command: str, **arguments: Any) -> dict[str, Any]:
        """What the patched bridge does for ``cast_<command>``: one ``Execute`` on the component."""
        assert self.bus is not None
        request = {
            "id": arguments.pop("id", None) or f"r{self.counter + 1000}",
            "command": command,
            **arguments,
        }
        self.counter += 1
        reply = await self.bus.call(
            Message(
                destination=CAST[0],
                path=CAST[1],
                interface=CAST[0],
                member="Execute",
                signature="s",
                body=[json.dumps(request)],
            )
        )
        if reply.message_type != MessageType.METHOD_RETURN:
            raise RuntimeError(reply.error_name)
        return json.loads(reply.body[0])

    async def refresh_cast(self) -> dict[str, Any] | None:
        try:
            answer = await self.cast("get_state")
        except Exception:
            self.components.pop("cast", None)
            return None
        self.reads += 1
        if answer.get("ok"):
            self.components["cast"] = answer["result"]
        return self.components.get("cast")

    def stop(self) -> None:
        if self.bus is not None:
            self.bus.disconnect()
            self.bus = None


# Couchloom Ambient and the desktop portal's idle inhibition


class _Ambient(ServiceInterface):
    def __init__(self, ambient: "FakeAmbient") -> None:
        super().__init__(AMBIENT[0])
        self.ambient = ambient

    @method()
    def Execute(self, request: "s") -> "s":
        data = json.loads(request)
        self.ambient.log.append(data["command"])
        if data["command"] == "stop":
            self.ambient.showing = False
        return json.dumps({"id": data["id"], "ok": True, "result": {}})


class FakeAmbient:
    """Shows from the start; ``stop`` ends it. ``log`` may be shared, to see an order."""

    def __init__(self, log: list[str] | None = None) -> None:
        self.showing = True
        self.log = [] if log is None else log
        self.bus: MessageBus | None = None

    async def start(self, address: str) -> "FakeAmbient":
        self.bus = await connect(address)
        self.bus.export(AMBIENT[1], _Ambient(self))
        await _own(self.bus, AMBIENT[0])
        return self

    def stop(self) -> None:
        if self.bus is not None:
            self.bus.disconnect()
            self.bus = None


class _PortalRequest(ServiceInterface):
    def __init__(self, portal: "FakePortal", handle: str) -> None:
        super().__init__("org.freedesktop.portal.Request")
        self.portal = portal
        self.handle = handle

    @method()
    def Close(self):
        self.portal.held.pop(self.handle)
        self.portal.log.append("release")


class _PortalInhibit(ServiceInterface):
    def __init__(self, portal: "FakePortal") -> None:
        super().__init__("org.freedesktop.portal.Inhibit")
        self.portal = portal

    @method()
    def Inhibit(self, window: "s", flags: "u", options: "a{sv}") -> "o":
        assert self.portal.bus is not None
        self.portal.counter += 1
        handle = f"{PORTAL[1]}/request/fake/t{self.portal.counter}"
        self.portal.held[handle] = flags
        self.portal.log.append("inhibit")
        self.portal.bus.export(handle, _PortalRequest(self.portal, handle))
        return handle


class FakePortal:
    """``held``: the flags of every inhibition that was not closed, by its request handle."""

    def __init__(self, log: list[str] | None = None) -> None:
        self.held: dict[str, int] = {}
        self.log = [] if log is None else log
        self.counter = 0
        self.bus: MessageBus | None = None

    async def start(self, address: str) -> "FakePortal":
        self.bus = await connect(address)
        self.bus.export(PORTAL[1], _PortalInhibit(self))
        await _own(self.bus, PORTAL[0])
        return self

    def stop(self) -> None:
        if self.bus is not None:
            self.bus.disconnect()
            self.bus = None


# Glance


class _Glance(ServiceInterface):
    def __init__(self, glance: "FakeGlance") -> None:
        super().__init__("org.bigscreen.Glance")
        self.glance = glance

    @method()
    def Execute(self, request: "s") -> "s":
        data = json.loads(request)
        request_id = data.get("id", "")
        command = data.get("command")
        if command == "get_state":
            state = {
                "protocol": 1,
                "component": "glance",
                "version": "0.3.0",
                "ready": True,
                "state": "passive" if self.glance.shown else "idle",
                "capabilities": ["show", "open", "expand", "minimize", "dismiss", "toggle", "get_state"],
            }
            return json.dumps({"id": request_id, "ok": True, "result": state})
        if command == "show":
            if self.glance.locked:
                error = {"code": "locked", "message": "The session is locked"}
                return json.dumps({"id": request_id, "ok": False, "error": error})
            self.glance.shown.append(data)
            return json.dumps(
                {"id": request_id, "ok": True, "result": {"overlay_id": f"o{len(self.glance.shown)}"}}
            )
        return json.dumps({"id": request_id, "ok": False, "error": {"code": "unsupported", "message": "x"}})

    @dbus_property(access=PropertyAccess.READ)
    def State(self) -> "s":
        return "passive" if self.glance.shown else "idle"


class FakeGlance:
    def __init__(self, *, locked: bool = False) -> None:
        self.locked = locked
        self.shown: list[dict[str, Any]] = []
        self.bus: MessageBus | None = None

    async def start(self, address: str) -> "FakeGlance":
        self.bus = await connect(address)
        self.bus.export(GLANCE[1], _Glance(self))
        await _own(self.bus, GLANCE[0])
        return self

    def stop(self) -> None:
        if self.bus is not None:
            self.bus.disconnect()
            self.bus = None


async def start_fakes(address: str, *, remote: bool = True, bridge: bool = True, glance: bool = True):
    """Start the chosen fakes on the private bus at ``address``; returns (remote, bridge, glance)."""
    started = (
        await FakeRemote().start(address) if remote else None,
        await FakeBridge().start(address) if bridge else None,
        await FakeGlance().start(address) if glance else None,
    )
    return started
