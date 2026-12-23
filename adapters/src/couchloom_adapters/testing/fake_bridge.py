"""A fake Bigscreen Bridge speaking the real wire formats (bigscreen-bridge ``docs/protocol.md``).

- WebSocket ``/ws``: ``Authorization: Bearer`` required, any ``Origin`` refused (401); the first
  frame is ``{"type": "state", "protocol": 1, "device_id", "name", "active_app", "apps": [...]}``
  and every change pushes a whole new ``state``; requests ``{"id", "command", ...}`` are answered
  ``{"type": "result", "id", "ok", "result" | "error": {"code", "message"}}`` with a per-connection
  cache (a repeated id with the same body gets the first answer, a different body is refused).
- ``control(payload)``: ``org.bigscreen.Bridge.Control.Execute`` semantics: only
  ``CONTROL_COMMANDS``, the components' envelope without ``type`` and the closed error codes.
  ``ControlInterface`` exports it on a (private, test) session bus with dbus-next.
- Apps: ``FakeVacuumTube`` (scripted Leanback hook: slow readiness, a wrong video first, live
  streams), ``FakeStremio`` (``delivery: detail``, never plays by itself), ``FakeCouchside``.

Every ``open`` and player command that reached an app is appended to ``calls``.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import OrderedDict
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from aiohttp import web

from .fixtures import BRIDGE_TOKEN

CONTROL_COMMANDS = frozenset(
    ("get_state", "focus", "play", "pause", "stop", "seek", "set_volume", "mute", "unmute")
)
CODES = frozenset(
    (
        "invalid_request",
        "unsupported",
        "not_ready",
        "not_found",
        "busy",
        "unavailable",
        "locked",
        "untrusted",
        "timeout",
        "internal",
    )
)
RENAMED = {
    "internal_error": "internal",
    "command_timeout": "timeout",
    "readiness_timeout": "timeout",
    "state_not_confirmed": "timeout",
    "unknown_app": "not_found",
    "not_installed": "not_found",
}


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class AppError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class FakeApp:
    id = ""
    name = ""
    commands: tuple[str, ...] = ()

    def __init__(self, bridge: FakeBridge, *, installed: bool = True, hooked: bool = True):
        self.bridge = bridge
        self.installed = installed
        self.hooked = hooked
        self.running = False
        self.ready = True
        self.media: dict[str, Any] = {"state": "idle"}
        self.caps: list[str] = []
        self.content_types: list[str] = []

    def entry(self) -> dict[str, Any]:
        entry = {
            "id": self.id,
            "name": self.name,
            "installed": self.installed,
            "running": self.running,
            "capabilities": ["focus"] if self.installed else [],
            "state": "idle" if self.running else "off",
        }
        if not self.hooked:
            return entry
        entry["content_types"] = list(self.content_types)
        entry["browse"] = False
        entry["hook_installed"] = True
        entry["control_available"] = self.running and self.ready
        if entry["control_available"]:
            media = {**self.media, "updated_at": _now()}
            entry["media"] = media
            entry["state"] = media.get("state", "idle")
            loaded = entry["state"] in ("playing", "paused", "buffering")
            entry["capabilities"] += [
                c
                for c in self.commands
                if c in self.caps
                and (loaded or c.startswith("volume_"))
                and (c != "seek" or (media.get("duration") or 0) > 0)
            ]
        return entry

    async def player(self, command: str, request: dict) -> dict:
        if command not in self.caps:
            raise AppError("unsupported", f"{self.name} does not support this player command")
        if command == "seek":
            self.media["position"] = float(request["position"])
        elif command in ("play", "pause"):
            self.media["state"] = "playing" if command == "play" else "paused"
            # Like Leanback: pause is offered while playing, play while paused.
            other = "pause" if command == "play" else "play"
            self.caps = [other if c == command else c for c in self.caps]
        elif command == "stop":
            self.media = {"state": "idle"}
        self.bridge.changed()
        return {"delivery": "player_called"}


class FakeVacuumTube(FakeApp):
    id = "vacuumtube"
    name = "VacuumTube"
    commands = ("play", "pause", "stop", "seek", "volume_set", "volume_mute")

    def __init__(self, bridge: FakeBridge, *, step: float = 0.05, **kw: Any):
        super().__init__(bridge, **kw)
        self.content_types = ["youtube_video", "youtube_playlist", "youtube_search"]
        self.step = step
        self.ready_after = 0.0  # seconds of "Leanback not ready" after an open arrives
        self.wrong_first: str | None = None  # a different video id shown before the requested one
        self.live = False
        self.durations: dict[str, float] = {}
        self.volume = 0.36
        self._task: asyncio.Task | None = None

    async def open(self, request: dict) -> dict:
        kind, value = request.get("content_type"), request.get("content_id")
        if kind not in ("video", "playlist", "search"):
            raise AppError("unsupported", "Unsupported YouTube content type")
        self.running = True
        if self.ready_after:
            self.ready = False
            self.bridge.changed()
            await asyncio.sleep(self.ready_after)
            self.ready = True
        if kind == "video":
            if self._task:
                self._task.cancel()
            self._task = asyncio.create_task(self._load(value))
            return {"delivery": "video_selected"}
        self.media = {"state": "buffering", "playlist_id": value}
        self.bridge.changed()
        return {"delivery": "playlist_selected"}

    async def _load(self, video: str) -> None:
        """Leanback: maybe another video flashes first, buffering, then playing at 0."""
        if self.wrong_first:
            self.media = {
                "video_id": self.wrong_first,
                "title": "Coast by Rail",
                "state": "playing",
                "position": 3.0,
                "duration": 1112.0,
            }
            self.caps = ["pause", "stop", "seek"]
            self.bridge.changed()
            await asyncio.sleep(self.step * 6)
        self.media = {
            "video_id": video,
            "title": None,
            "state": "buffering",
            "position": 0.0,
            "duration": 0.0,
            "volume": self.volume,
            "muted": False,
        }
        self.caps = ["stop", "volume_set", "volume_mute"]
        self.bridge.changed()
        await asyncio.sleep(self.step * 2)
        duration = self.durations.get(video, 2707.0)
        started = time.monotonic()
        self.media.update(
            state="playing", title="Alpine Light" if not self.live else "Harbour live", duration=duration
        )
        self.caps = ["pause", "stop", "seek", "volume_set", "volume_mute"]
        self.bridge.changed()
        while self.live:  # a live stream's duration grows with the clock, seek still advertised
            await asyncio.sleep(self.step * 4)
            self.media["duration"] = duration + (time.monotonic() - started)
            self.media["position"] = self.media["duration"] - 2
            self.bridge.changed()

    async def player(self, command: str, request: dict) -> dict:
        if command == "seek" and request["position"] > (self.media.get("duration") or 0):
            raise AppError("invalid_request", "Seek exceeds duration")
        if command == "volume_set":
            self.volume = self.media["volume"] = float(request["volume_level"])
            self.bridge.changed()
            return {"delivery": "player_called"}
        if command == "volume_mute":
            self.media["muted"] = bool(request["muted"])
            self.bridge.changed()
            return {"delivery": "player_called"}
        return await super().player(command, request)


class FakeStremio(FakeApp):
    id = "stremio"
    name = "Stremio TV"
    commands = ("play", "pause", "stop", "seek")

    def __init__(self, bridge: FakeBridge, *, known: set[str] | None = None, **kw: Any):
        super().__init__(bridge, **kw)
        self.content_types = ["stremio_movie", "stremio_series", "stremio_episode"]
        self.known = known if known is not None else set()
        self.details: list[Any] = []

    async def open(self, request: dict) -> dict:
        kind, content = request.get("content_type"), request.get("content_id")
        if request.get("resume"):
            raise AppError("resume_unavailable", "No matching stored playback to resume")
        series = content["series_id"] if kind == "episode" else content
        if self.known and series not in self.known:
            raise AppError("content_not_found", "Title not found")
        self.running = True
        self.media = {"state": "idle"}  # Stremio closes its player and shows details; nothing plays
        self.details.append(content)
        self.bridge.changed()
        video = content["video_id"] if kind == "episode" else None
        return {
            "type": "movie" if kind == "movie" else "series",
            "id": series,
            "video_id": video,
            "delivery": "detail",
        }


class FakeCouchside(FakeApp):
    id = "couchside"
    name = "Couchside"

    def __init__(self, bridge: FakeBridge, **kw: Any):
        super().__init__(bridge, **kw)
        self.content_types = [
            "couchside_now_playing",
            "couchside_search",
            "couchside_track",
            "couchside_album",
            "couchside_playlist",
        ]
        self.views: list[str] = []
        self.view: dict[str, Any] | None = None
        self.on_open: Callable[[], None] | None = None  # the bridge gives the TV's speaker back

    def entry(self) -> dict[str, Any]:
        entry = super().entry()
        entry.pop("media", None)
        entry.pop("hook_installed", None)
        entry.pop("control_available", None)
        entry["playback_owner"] = "music_assistant"
        if self.running and self.view:
            entry["view"] = self.view
        return entry

    async def open(self, request: dict) -> dict:
        self.running = True
        self.views.append(request.get("content_type"))
        self.view = {"type": request.get("content_type"), "id": request.get("content_id")}
        if self.on_open:
            self.on_open()
        self.bridge.changed()
        return {"view": self.view, "playback_owner": "music_assistant"}


class FakeBridge:
    def __init__(self, *, token: str = BRIDGE_TOKEN, sendspin_player: str | None = None):
        self.token = token
        self.tasks: set[asyncio.Future] = set()  # keeps fire-and-forget sends alive
        self.vacuumtube = FakeVacuumTube(self)
        self.stremio = FakeStremio(self)
        self.couchside = FakeCouchside(self)
        self.apps = {a.id: a for a in (self.couchside, self.stremio, self.vacuumtube)}
        self.sendspin_player = sendspin_player
        self.clients: set[web.WebSocketResponse] = set()
        self.calls: list[dict] = []  # requests that reached an app: open and player commands
        self.ws_requests: list[dict] = []  # every frame received over the WebSocket
        self.local_cache: OrderedDict[str, tuple[dict, dict]] = OrderedDict()
        self.runner: web.AppRunner | None = None
        self.port = 0
        self.available = True  # the window manager answers
        self.refuse_open: dict[str, AppError] = {}  # app id -> what its next opens are answered with
        self.drop_after_open = False  # close the socket instead of answering an open (uncertain)

    # -- state ----------------------------------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        snap = {
            "type": "state",
            "protocol": 1,
            "device_id": "fixture-tv",
            "name": "Living Room TV",
            "active_app": next((a.id for a in self.apps.values() if a.running), None),
            "available": self.available,
            "apps": [a.entry() for a in self.apps.values()],
            "now_playing": None,
        }
        if self.sendspin_player:
            snap["sendspin"] = {"available": True, "status": "connected", "player_id": self.sendspin_player}
        return snap

    def changed(self) -> None:
        frame = self.snapshot()
        for ws in list(self.clients):
            if not ws.closed:
                self.tasks.add(asyncio.ensure_future(ws.send_json(frame)))

    # -- commands -------------------------------------------------------------------------------
    async def execute(self, request: dict) -> Any:
        command = request.get("command")
        app = self.apps.get(request.get("app")) if request.get("app") else None
        if command == "get_state":
            return self.snapshot()
        if command == "focus":
            if app is None or not app.installed:
                raise AppError("not_installed", "Application is not installed")
            app.running = True
            self.changed()
            return {"app": app.id}
        if command == "open":
            if app is None or not app.hooked:
                raise AppError("unsupported", "No verified content hook for this application")
            if not app.installed:
                raise AppError("not_installed", "Application is not installed")
            if app.id in self.refuse_open:
                raise self.refuse_open[app.id]
            self.calls.append(dict(request))
            return {"app": app.id, **await app.open(request)}
        if command in ("play", "pause", "stop", "seek", "volume_set", "volume_mute"):
            if app is None or not app.hooked:
                raise AppError("unsupported", "No verified playback controller for this application")
            if not (app.running and app.ready):
                raise AppError("not_ready", f"{app.name} player is unavailable")
            self.calls.append(dict(request))
            return await app.player(command, request)
        raise AppError("unsupported", "Command is not supported")

    async def handle(self, data: dict, cache: OrderedDict, allowed: frozenset | None = None) -> dict:
        rid = data.get("id") if isinstance(data, dict) else None
        try:
            if not isinstance(rid, str) or not 1 <= len(rid) <= 128:
                rid = None
                raise AppError("invalid_request", "A request ID is required")
            if allowed is not None and data.get("command") not in allowed:
                raise AppError("unsupported", "This command is not available here")
            if rid in cache:
                if cache[rid][0] == data:
                    return cache[rid][1]
                raise AppError("invalid_request", "Request ID reused with different data")
            response = {"type": "result", "id": rid, "ok": True, "result": await self.execute(data)}
        except AppError as exc:
            response = {
                "type": "result",
                "id": rid,
                "ok": False,
                "error": {"code": exc.code, "message": str(exc)},
            }
        if rid:
            cache[rid] = (data, response)
        return response

    async def control(self, payload: str) -> str:
        """``org.bigscreen.Bridge.Control.Execute``."""
        try:
            data = json.loads(payload)
        except ValueError:
            data = {}
        response = await self.handle(data, self.local_cache, CONTROL_COMMANDS)
        if response["ok"]:
            return json.dumps({"id": response["id"] or "", "ok": True, "result": response["result"]})
        code = response["error"]["code"]
        code = code if code in CODES else RENAMED.get(code, "unavailable")
        return json.dumps(
            {
                "id": response["id"] or "",
                "ok": False,
                "error": {"code": code, "message": response["error"]["message"]},
            }
        )

    # -- WebSocket server -------------------------------------------------------------------------
    async def _ws(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Origin") or request.headers.get("Authorization") != f"Bearer {self.token}":
            raise web.HTTPUnauthorized()
        ws = web.WebSocketResponse(max_msg_size=16384)
        await ws.prepare(request)
        self.clients.add(ws)
        cache: OrderedDict = OrderedDict()
        await ws.send_json(self.snapshot())
        try:
            async for msg in ws:
                if msg.type != web.WSMsgType.TEXT:
                    break
                try:
                    data = json.loads(msg.data)
                except ValueError:
                    data = {}
                self.ws_requests.append(data)

                async def answer(data=data):
                    response = await self.handle(data, cache)
                    if data.get("command") == "open" and self.drop_after_open:
                        await ws.close()
                        return
                    if not ws.closed:
                        await ws.send_json(response)

                self.tasks.add(asyncio.ensure_future(answer()))
        finally:
            self.clients.discard(ws)
        return ws

    async def start(self) -> FakeBridge:
        app = web.Application()
        app.router.add_get("/ws", self._ws)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        return self

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/ws"

    async def stop(self) -> None:
        for ws in list(self.clients):
            await ws.close()
        if self.runner:
            await self.runner.cleanup()


def control_interface(bridge: FakeBridge):
    """dbus-next ``ServiceInterface`` for ``org.bigscreen.Bridge.Control`` (private test buses only)."""
    from dbus_next.service import ServiceInterface, method

    class ControlInterface(ServiceInterface):
        def __init__(self) -> None:
            super().__init__("org.bigscreen.Bridge.Control")

        @method()
        async def Execute(self, request: s) -> s:  # noqa: F821
            return await bridge.control(request)

    return ControlInterface()
