"""VacuumTube and Stremio TV, reached through the Bigscreen Bridge.

Vocabularies kept apart on purpose:

- bridge ``open`` content types: VacuumTube ``video``/``playlist``/``search``; Stremio ``movie``/
  ``series``/``episode`` (episode content id ``{"series_id", "video_id"}``);
- bridge player commands: ``play``/``pause``/``stop``/``seek`` (``position``, absolute seconds),
  VacuumTube also ``volume_set`` (``volume_level``) and ``volume_mute`` (``muted``);
- hook acknowledgements: VacuumTube ``delivery: video_selected``/``playlist_selected`` (the view
  was observed, *not* playback); Stremio ``delivery: detail`` (details page, never playback);
- app media states: ``playing``/``paused``/``buffering``/``idle``; Couchloom statuses:
  ``opening``/``ready``/``playing``/``paused``/``ended``/``failed``.

VacuumTube start time: after ``video_selected`` we wait until the bridge snapshot shows *the
requested* ``video_id`` with a player state, ``seek`` advertised and a known duration longer
than the start time, and the duration is not growing like a live stream's (two samples). Only
then one ``seek`` (absolute) is sent. A different video appearing while loading is never seeked.
Live links (``/live/``) are never seeked. The position reported is always the observed one.
"""

from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime
from typing import Any

from couchloom_protocol.ports import (
    ControlResult,
    OpenRequest,
    OpenResult,
    PlaybackState,
    PlayerInfo,
    Problem,
    Volume,
)

from ..base import AdapterBase, fail, problem, refuse
from ..bridge import BridgeError, BridgeLink, request_id

VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
PLAYLIST_ID = re.compile(r"[A-Za-z0-9_-]{10,128}")
STREMIO_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9:._-]{0,255}")
STATES = {"playing": "playing", "paused": "paused", "buffering": "opening"}


def _when(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _number(value: Any) -> float | None:
    return (
        float(value)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0
        else None
    )


def _bridge_failure(exc: BridgeError, label: str) -> OpenResult:
    if exc.sent:
        return OpenResult(
            False,
            "failed",
            uncertain=True,
            problem=problem("timeout", f"{label} did not confirm; checking what it shows"),
        )
    if exc.code in ("not_installed", "unknown_app", "not_found"):
        return fail("player_missing", f"{label} is not installed on this TV", "choose_player")
    if exc.code in (
        "readiness_timeout",
        "not_ready",
        "window_manager_unavailable",
        "launch_failed",
        "player_unreachable",
    ):
        return fail("player_unreachable", f"{label} did not become ready", "choose_player")
    if exc.code == "content_not_found":
        return fail("no_match", f"{label} could not find this title", "manual_search")
    return fail("unsupported", f"{label} cannot open this", "choose_player")


class _Bridged(AdapterBase):
    app = ""
    kinds: tuple[str, ...] = ()
    media_types: tuple[str, ...] = ()

    def __init__(self, bridge: BridgeLink):
        super().__init__()
        self.bridge = bridge
        self._last: PlaybackState | None = None
        self._changed = asyncio.Event()
        bridge.subscribe(self._snapshot)

    def _snapshot(self, _frame: dict) -> None:
        self._changed.set()
        state = self._state_now()
        if state != self._last:
            self._last = state
            self.emit(state)

    def entry(self) -> dict[str, Any] | None:
        return self.bridge.app(self.app)

    async def info(self) -> PlayerInfo:
        entry = await self.bridge.fresh_app(self.app)
        if entry is None:
            note = self.bridge.last_error or "The Bigscreen Bridge is not running"
            return PlayerInfo(self.id, self.name, False, False, self.media_types, note=note)
        installed = bool(entry.get("installed"))
        types = entry.get("content_types") or []
        hooked = any(t in types for t in self.kinds)
        note = None
        if not installed:
            note = f"{self.name} is not installed on this TV"
        elif not hooked:
            note = (
                f"{self.name} is installed, but the bridge has no verified control hook for it "
                f"(install the bigscreen-bridge build and enable {self.app}_control)"
            )
        return PlayerInfo(self.id, self.name, installed, installed and hooked, self.media_types, note=note)

    async def focus(self) -> ControlResult:
        try:
            await self.bridge.control("focus", app=self.app)
        except BridgeError as exc:
            return refuse("player_unreachable", str(exc))
        return ControlResult(True)

    async def state(self) -> PlaybackState | None:
        await self.bridge.fresh_app(self.app)
        return self._state_now()

    def _state_now(self) -> PlaybackState | None:
        raise NotImplementedError

    async def _wait_change(self, timeout: float) -> None:
        self._changed.clear()
        try:
            async with asyncio.timeout(timeout):
                await self._changed.wait()
        except TimeoutError:
            pass

    async def _player(
        self, action: str, value: Any, item_key: str | None, current: str | None, caps: list[str], live: bool
    ) -> ControlResult:
        if item_key is not None and item_key != current:
            return refuse("wrong_item", "Something else is playing now")
        if action in ("play", "pause", "stop", "seek"):
            if action not in caps or (action == "seek" and live):
                return refuse("unsupported", f"{self.name} cannot {action} right now")
            arguments: dict[str, float] = {}
            if action == "seek":
                try:
                    arguments["position"] = float(value)  # type: ignore[arg-type]
                except (TypeError, ValueError):
                    arguments["position"] = -1.0
                if arguments["position"] < 0:
                    return refuse("unsupported", "Seek needs a position")
            try:
                await self.bridge.control(action, app=self.app, **arguments)
            except BridgeError as exc:
                return refuse("player_unreachable" if not exc.sent else "timeout", str(exc))
            return ControlResult(True)
        return refuse("unsupported", f"{self.name} does not offer {action}")


class _Expect:
    def __init__(self, request: OpenRequest, key: str, live: bool):
        self.request = request
        self.key = key
        self.live = live
        self.done = False
        self.problem: Problem | None = None
        self.detected_live = False
        self.wrong_seen: set[str] = set()
        self.seeked = False


class VacuumTubeAdapter(_Bridged):
    id = "vacuumtube"
    name = "VacuumTube"
    app = "vacuumtube"
    kinds = ("youtube_video", "youtube_playlist")
    media_types = ("youtube_video", "youtube_playlist", "youtube_live")

    def __init__(
        self,
        bridge: BridgeLink,
        *,
        settle_timeout: float = 45.0,
        live_sample: float = 2.0,
        poll: float = 0.5,
        clock=time.monotonic,
    ):
        super().__init__(bridge)
        self.settle_timeout = settle_timeout
        self.live_sample = live_sample
        self.poll = poll
        self.clock = clock
        self.expect: _Expect | None = None

    async def _open(self, request: OpenRequest) -> OpenResult:
        media = request.media
        ref = media.ref or {}
        if media.type in ("youtube_video", "youtube_live"):
            kind, value = "video", ref.get("video_id")
            valid = isinstance(value, str) and VIDEO_ID.fullmatch(value)
        elif media.type == "youtube_playlist":
            kind, value = "playlist", ref.get("playlist_id")
            valid = isinstance(value, str) and PLAYLIST_ID.fullmatch(value)
        else:
            return fail("unsupported", "VacuumTube plays YouTube videos and playlists only", "choose_player")
        if not valid:
            return fail("invalid_url", "This is not a valid YouTube id")
        info = await self.info()
        if not info.installed:
            return fail("player_missing", info.note or "VacuumTube is not installed", "choose_player")
        if not info.reachable:
            return fail("player_unreachable", info.note or "VacuumTube cannot be controlled", "choose_player")
        try:
            result = await self.bridge.ws_request(
                "open",
                rid=request_id(request.command_id, "open"),
                timeout=60,
                app=self.app,
                content_type=kind,
                content_id=value,
            )
        except BridgeError as exc:
            return _bridge_failure(exc, self.name)
        delivery = (result or {}).get("delivery") if isinstance(result, dict) else None
        if delivery not in ("video_selected", "playlist_selected"):
            return OpenResult(
                False, "failed", uncertain=True, problem=problem("timeout", "VacuumTube did not confirm")
            )
        live = media.live or media.type == "youtube_live"
        key = value if kind == "video" else None
        self.expect = _Expect(request, key or "", live)
        if kind == "video":
            self.spawn(self._follow(self.expect))
        else:
            self.expect.done = True
        return OpenResult(True, "opening", item_key=key)

    async def _follow(self, expect: _Expect) -> None:
        """Seek to the link's start time once the right video is really loaded, or not at all."""
        start = expect.request.start_time
        deadline = self.clock() + self.settle_timeout
        sample: tuple[float, float] | None = None
        try:
            while self.clock() < deadline and self.expect is expect:
                entry = self.entry() or {}
                media = entry.get("media") or {}
                video = media.get("video_id")
                if video and video != expect.key:
                    expect.wrong_seen.add(video)  # loading something else: never seek it
                elif video == expect.key and media.get("state") in ("playing", "paused"):
                    if start is None or start <= 0:
                        break
                    if expect.live:
                        expect.problem = problem(
                            "unsupported", "Live video: the start time from the link was not used"
                        )
                        break
                    duration = _number(media.get("duration"))
                    caps = entry.get("capabilities") or []
                    if "seek" in caps and duration:
                        now = self.clock()
                        if sample is None:
                            sample = (now, duration)
                        elif now - sample[0] >= self.live_sample:
                            grown = duration - sample[1]
                            if grown > 0.5 * (now - sample[0]):
                                expect.detected_live = True
                                expect.problem = problem(
                                    "unsupported", "This is live: the start time was not used"
                                )
                                break
                            if start >= duration:
                                expect.problem = problem(
                                    "unsupported", "The start time is past the end of the video"
                                )
                                break
                            await self.bridge.control(
                                "seek",
                                rid=request_id(expect.request.command_id, "seek"),
                                app=self.app,
                                position=float(start),
                            )
                            expect.seeked = True
                            break
                await self._wait_change(self.poll)
            else:
                if self.expect is expect and not expect.seeked and start:
                    code = "wrong_item" if expect.wrong_seen else "not_ready"
                    expect.problem = problem(
                        code, "The start time was not applied: the video did not load in time"
                    )
        except BridgeError as exc:
            expect.problem = problem("timeout" if exc.sent else "player_unreachable", "Seeking failed")
        finally:
            expect.done = True
            self._snapshot({})

    def _state_now(self) -> PlaybackState | None:
        entry = self.entry()
        if not entry or not entry.get("control_available"):
            return None
        media = entry.get("media") or {}
        video = media.get("video_id")
        expect = self.expect
        mine = expect is not None and expect.key == video
        status = STATES.get(media.get("state"))
        if status is None:
            if not video:
                return None
            status = "ended" if media.get("state") == "idle" else "opening"
        live = bool(mine and (expect.live or expect.detected_live))
        caps = [c for c in ("play", "pause", "stop", "seek") if c in (entry.get("capabilities") or [])]
        if live:
            caps = [c for c in caps if c != "seek"]
        volume = Volume()
        if "volume_set" in (entry.get("capabilities") or []):
            volume = Volume(
                "absolute",
                _number(media.get("volume")),
                media.get("muted") if isinstance(media.get("muted"), bool) else None,
                "VacuumTube",
            )
        return PlaybackState(
            status=status,
            item_key=video,
            position=_number(media.get("position")),
            position_at=_when(media.get("updated_at")),
            duration=None if live else _number(media.get("duration")),
            rate=1.0 if status == "playing" else 0.0,
            live=live,
            capabilities=tuple(caps),
            volume=volume,
            title=media.get("title") or None,
            artwork_url=media.get("poster"),
            problem=expect.problem if mine else None,
        )

    async def control(
        self, action: str, value: float | bool | str | None, item_key: str | None
    ) -> ControlResult:
        entry = self.entry() or {}
        media = entry.get("media") or {}
        caps = list(entry.get("capabilities") or [])
        state = self._state_now()
        live = bool(state and state.live)
        if item_key is not None and item_key != media.get("video_id"):
            return refuse("wrong_item", "Something else is playing now")
        if action in ("volume_set", "volume_up", "volume_down", "mute", "unmute"):
            if "volume_set" not in caps:
                return refuse("unsupported", "VacuumTube's volume is not available")
            try:
                if action in ("mute", "unmute"):
                    await self.bridge.ws_request("volume_mute", app=self.app, muted=action == "mute")
                else:
                    level = _number(media.get("volume")) or 0.0
                    target = (
                        float(value or 0)
                        if action == "volume_set"
                        else level + (0.05 if action == "volume_up" else -0.05)
                    )
                    await self.bridge.ws_request(
                        "volume_set", app=self.app, volume_level=round(min(1.0, max(0.0, target)), 2)
                    )
            except BridgeError as exc:
                return refuse("player_unreachable", str(exc))
            return ControlResult(True)
        return await self._player(action, value, None, media.get("video_id"), caps, live)


class StremioAdapter(_Bridged):
    """Opens the exact details page or episode. Never ``resume``, never a source, never autoplay."""

    id = "stremio"
    name = "Stremio TV"
    app = "stremio"
    kinds = ("stremio_movie", "stremio_series", "stremio_episode")
    media_types = ("movie", "series", "episode")

    def __init__(self, bridge: BridgeLink):
        super().__init__(bridge)
        self.opened: str | None = None

    async def _open(self, request: OpenRequest) -> OpenResult:
        media = request.media
        ref = media.ref or {}
        if media.type == "episode":
            content: Any = {"series_id": ref.get("series_id"), "video_id": ref.get("video_id")}
            valid = all(isinstance(v, str) and STREMIO_ID.fullmatch(v) for v in content.values())
            key = content["video_id"]
        elif media.type in ("movie", "series"):
            content = ref.get("imdb_id") or ref.get("stremio_id")
            valid = isinstance(content, str) and bool(STREMIO_ID.fullmatch(content))
            key = content
        else:
            return fail("unsupported", "Stremio TV opens films, series and episodes", "choose_player")
        if not valid:
            return fail("invalid_url", "This is not a valid Stremio id")
        info = await self.info()
        if not info.installed:
            return fail("player_missing", info.note or "Stremio TV is not installed", "choose_player")
        if not info.reachable:
            return fail("player_unreachable", info.note or "Stremio TV cannot be controlled", "choose_player")
        try:
            result = await self.bridge.ws_request(
                "open",
                rid=request_id(request.command_id, "open"),
                timeout=60,
                app=self.app,
                content_type=media.type,
                content_id=content,
            )
        except BridgeError as exc:
            return _bridge_failure(exc, self.name)
        if not isinstance(result, dict) or result.get("delivery") != "detail":
            return OpenResult(
                False, "failed", uncertain=True, problem=problem("timeout", "Stremio TV did not confirm")
            )
        self.opened = key
        # "Ready in Stremio TV": details shown, a person chooses the source. Not playing.
        return OpenResult(True, "ready", item_key=key)

    def _state_now(self) -> PlaybackState | None:
        entry = self.entry()
        if not entry or not entry.get("control_available"):
            return None
        media = entry.get("media") or {}
        key = media.get("video_id") or media.get("content_id") or media.get("imdb_id") or None
        status = STATES.get(media.get("state"))
        if status is None:
            if self.opened is None:
                return None
            status, key = "ready", self.opened
        caps = [c for c in ("play", "pause", "stop", "seek") if c in (entry.get("capabilities") or [])]
        title = media.get("title") or None
        return PlaybackState(
            status=status,
            item_key=key,
            position=_number(media.get("position")),
            position_at=_when(media.get("updated_at")),
            duration=_number(media.get("duration")),
            rate=1.0 if status == "playing" else 0.0,
            capabilities=tuple(caps) if status != "ready" else (),
            title=title,
            subtitle=media.get("episode") or None,
            artwork_url=media.get("poster") or None,
        )

    async def control(
        self, action: str, value: float | bool | str | None, item_key: str | None
    ) -> ControlResult:
        entry = self.entry() or {}
        media = entry.get("media") or {}
        current = media.get("video_id") or media.get("content_id") or media.get("imdb_id")
        return await self._player(
            action, value, item_key, current, list(entry.get("capabilities") or []), False
        )
