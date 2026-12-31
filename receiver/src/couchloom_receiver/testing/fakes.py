"""In-repo fakes of every port so the receiver runs alone (tests, ``--fixture`` development runs).

They behave like the real adapters where it matters to the receiver: an open with a command id
already seen is never performed twice, ``item_key`` is the real content id, Stremio reports
``ready`` (details shown) rather than ``playing``, a sign-in page fails honestly, and the photo
source has no method that writes. Everything is recorded for assertions.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

from couchloom_protocol.media import media_key
from couchloom_protocol.ports import (
    AssistRefused,
    AssistRequest,
    AssistState,
    Availability,
    Candidate,
    ControlResult,
    Media,
    OpenRequest,
    OpenResult,
    PhotoAlbum,
    PhotoItem,
    PlaybackState,
    PlayerInfo,
    Problem,
    Resolution,
    RoomState,
    ServiceStatus,
    SoundHold,
    TransferInfo,
    Volume,
)

TINY_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002"
    "000154a24f5d0000000049454e44ae426082"
)

YOUTUBE_TITLES = {
    "ALPINELIGHT": ("Alpine Light", "Nature documentary · 2025", 2707.0),
    "COASTBYRAIL": ("Coast by Rail", None, 1112.0),
    "dQw4w9WgXcQ": ("Sample video", None, 213.0),
}


def _now() -> datetime:
    return datetime.now(UTC)


def _soon(callback: Callable[[], None]) -> None:
    try:
        asyncio.get_running_loop().call_soon(callback)
    except RuntimeError:
        callback()


@dataclass
class FakePlayer:
    id: str
    name: str
    media_types: Sequence[str]
    capabilities: Sequence[str] = ("play", "pause", "seek", "stop")
    verified: bool = True
    installed: bool = True
    reachable: bool = True
    availability: Availability | None = None  # None: from installed and reachable
    per_type: dict[str, Availability] = field(default_factory=dict)
    ready_only: bool = False  # Stremio: shows details, playback needs a person
    accept_only: bool = False  # accepts an open and says nothing about playback
    shown: str | None = None
    tells_of_stop: bool = False  # the direct player: says "ended" before it has answered a stop
    makes_sound: bool = False  # the receiver's own player (``OwnSound``)
    show_next: bool = False  # Couchside: the music plays first, then its screen is opened
    show_problem: Problem | None = None
    shows: int = 0
    open_delay: float = 0.0
    volume: Volume = field(default_factory=lambda: Volume("absolute", 0.36, False, "Living Room TV"))
    fail_next: Problem | None = None
    fail_rule: Callable[[OpenRequest], Problem | None] | None = None
    uncertain_next: bool = False
    uncertain_acted: bool = True  # an uncertain open that did reach the app
    opens: list[OpenRequest] = field(default_factory=list)
    duplicate_opens: list[str] = field(default_factory=list)
    controls: list[tuple[str, Any, str | None]] = field(default_factory=list)
    current: PlaybackState | None = None
    listeners: list[Callable[[str, PlaybackState | None], None]] = field(default_factory=list)
    results: dict[str, OpenResult] = field(default_factory=dict)

    async def info(self) -> PlayerInfo:
        return PlayerInfo(
            self.id,
            self.name,
            self.installed,
            self.reachable,
            tuple(self.media_types),
            verified_playback=self.verified,
            note=None if self.installed else f"{self.name} is not installed",
            availability=self.availability,
            per_type=dict(self.per_type),
        )

    def _notify(self) -> None:
        state = self.current
        for listener in list(self.listeners):
            _soon(lambda listener=listener: listener(self.id, state))

    def emit(self, **changes: Any) -> PlaybackState:
        base = self.current or PlaybackState(status="playing", item_key=None)
        self.current = replace(base, position_at=_now(), **changes)
        self._notify()
        return self.current

    def end(self, item_key: str | None = None) -> None:
        """The media reached its end (or a stale end for ``item_key``)."""
        showing = self.current.item_key if self.current else None
        key = item_key if item_key is not None else showing
        ended = PlaybackState(status="ended", item_key=key, position_at=_now())
        if key != showing:  # a stale end for something no longer showing: report it, keep the current item
            for listener in list(self.listeners):
                _soon(lambda listener=listener: listener(self.id, ended))
            return
        self.current = ended
        self._notify()

    async def open(self, request: OpenRequest) -> OpenResult:
        if request.command_id in self.results:
            self.duplicate_opens.append(request.command_id)
            return self.results[request.command_id]
        if self.open_delay:
            await asyncio.sleep(self.open_delay)
        self.opens.append(request)
        key = media_key(request.media.type, request.media.ref)
        problem = self.fail_next or (self.fail_rule(request) if self.fail_rule else None)
        if problem is None and self.id == "couchside" and request.room not in (None, ""):
            # like the real adapter: only None/"" means this TV's own speaker
            problem = Problem("player_missing", "No Music Assistant speaker is set for that room")
        self.fail_next = None
        if problem is not None:
            result = OpenResult(ok=False, status="failed", item_key=key, problem=problem)
        elif self.uncertain_next:
            self.uncertain_next = False
            result = OpenResult(ok=False, status="opening", item_key=key, uncertain=True)
            if self.uncertain_acted:
                self._show(request, key, notify=False)
        else:
            searching = request.media.type == "music_search"
            if not self.accept_only:
                self._show(request, key)
            status = "opening" if self.accept_only else "ready" if self.ready_only or searching else "playing"
            result = OpenResult(
                ok=True,
                status=status,
                item_key=key,
                shown="search" if searching else self.shown,
                show_next=self.show_next and not searching,
            )
        self.results[request.command_id] = result
        return result

    def _show(self, request: OpenRequest, key: str, notify: bool = True) -> None:
        status = "ready" if self.ready_only or request.media.type == "music_search" else "playing"
        self.current = PlaybackState(
            status=status,
            item_key=key,
            position=request.start_time or 0.0,
            position_at=_now(),
            duration=request.media.duration,
            rate=1.0 if status == "playing" else 0.0,
            live=request.media.live,
            capabilities=tuple(c for c in self.capabilities if not (request.media.live and c == "seek")),
            volume=self.volume,
            title=request.media.title,
        )
        if notify:
            self._notify()

    async def control(
        self, action: str, value: float | bool | str | None, item_key: str | None
    ) -> ControlResult:
        self.controls.append((action, value, item_key))
        if item_key is not None and (self.current is None or self.current.item_key != item_key):
            return ControlResult(False, Problem("wrong_item", "Something else is playing"))
        if self.current is None:
            return ControlResult(False, Problem("not_ready", "Nothing is playing"))
        if action == "pause":
            self.emit(status="paused", rate=0.0)
        elif action == "play":
            self.emit(status="playing", rate=1.0)
        elif action == "seek" and isinstance(value, int | float):
            self.emit(position=float(value))
        elif action == "seek_by" and isinstance(value, int | float):
            self.emit(position=max(0.0, (self.current.position or 0.0) + float(value)))
        elif action == "stop":
            ended = PlaybackState(status="ended", item_key=self.current.item_key, position_at=_now())
            self.current = None
            if self.tells_of_stop:
                for listener in list(self.listeners):
                    listener(self.id, ended)
        elif action in ("volume_set", "volume_up", "volume_down", "mute", "unmute"):
            level = self.volume.level or 0.0
            if action == "volume_set" and isinstance(value, int | float):
                level = float(value)
            elif action in ("volume_up", "volume_down"):
                level = min(1.0, max(0.0, level + (0.05 if action == "volume_up" else -0.05)))
            self.volume = Volume(
                self.volume.mode,
                level,
                action == "mute" or (self.volume.muted and action != "unmute"),
                self.volume.target,
            )
            self.emit(volume=self.volume)
        return ControlResult(True)

    async def state(self) -> PlaybackState | None:
        return self.current

    def subscribe(self, listener: Callable[[str, PlaybackState | None], None]) -> Callable[[], None]:
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener) if listener in self.listeners else None

    async def focus(self) -> ControlResult:
        return ControlResult(True)

    async def close(self) -> None:
        return None


class FakeCouchside(FakePlayer):
    """Has a screen of its own to open once the music plays (``AppScreen``)."""

    async def show(self) -> ControlResult:
        self.shows += 1
        return ControlResult(self.show_problem is None, self.show_problem)


def _sign_in_rule(request: OpenRequest) -> Problem | None:
    if request.media.type == "webpage" and "/watch/" in str(request.media.ref.get("url", "")):
        return Problem("sign_in_required", "This page needs a sign-in", ("find_in_stremio", "mirror"))
    if "expired" in str(request.media.ref.get("url", "")):
        return Problem("expired", "This link has expired", ("retry",))
    return None


def default_players() -> list[FakePlayer]:
    return [
        FakePlayer("vacuumtube", "VacuumTube", ("youtube_video", "youtube_playlist", "youtube_live")),
        FakePlayer("stremio", "Stremio TV", ("movie", "series", "episode"), capabilities=(), ready_only=True),
        FakeCouchside(
            "couchside",
            "Couchside",
            ("music_track", "music_album", "music_playlist", "music_search"),
            capabilities=("play", "pause", "seek", "stop", "next", "previous", "shuffle", "repeat"),
            volume=Volume("absolute", 0.42, False, "Living Room speaker"),
            show_next=True,
        ),
        FakePlayer(
            "direct",
            "Video player",
            ("file", "stream", "webpage"),
            fail_rule=_sign_in_rule,
            makes_sound=True,
        ),
        FakePlayer(
            "immich_viewer",
            "Immich",
            ("immich_assets", "immich_album"),
            capabilities=("play", "pause", "next", "previous"),
        ),
        FakePlayer(
            "browser", "Web browser", ("webpage",), capabilities=(), verified=False, fail_rule=_sign_in_rule
        ),
    ]


class FakeResolver:
    """Understands the sample hosts used by fixtures and tests. Never touches the network."""

    id = "fake"

    def claims(self, url: str) -> bool:
        host = (urlsplit(url).hostname or "").lower()
        return host.endswith(("youtube.com", "youtu.be", "music.apple.com", ".example"))

    async def resolve(self, url: str, *, room: str | None) -> Resolution:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        query = parse_qs(parts.query)
        start = None
        for key in ("t", "start"):
            if key in query:
                raw = query[key][0].rstrip("s")
                if raw.isdigit():
                    start = float(raw)
        if host in ("music.youtube.com", "music.apple.com"):
            provider = "ytmusic" if host.startswith("music.youtube") else "apple_music"
            item = (query.get("v") or [parts.path.rsplit("/", 1)[-1] or "violet-hour"])[0]
            media = Media(
                "music_track",
                {"provider": provider, "item_id": item},
                "Violet Hour",
                "June Vale · Afterglow",
                "Music Assistant",
                "fixture:violet-hour.jpg",
                227.0,
            )
            notes = (
                ((f"Plays in {room}",) if room else ())
                + (("substitute",) if "substitute" in query else ())
                + (
                    ("confirm", "Matched by title only; check it is the right one")
                    if "confirm" in query
                    else ()
                )
            )
            return Resolution([Candidate(media, None, None, ("couchside",), notes)])
        if host.endswith(("youtube.com", "youtu.be")):
            if parts.path.startswith("/live/"):
                video = parts.path.split("/")[2]
                media = Media(
                    "youtube_live", {"video_id": video}, "Live stream", None, "YouTube", None, None, True
                )
                return Resolution(
                    [Candidate(media, None, None, ("vacuumtube",), ("Live: seeking is not available",))]
                )
            video = (
                (query.get("v") or [parts.path.strip("/")])[0]
                if host != "youtu.be"
                else parts.path.strip("/")
            )
            if len(video) != 11:
                return Resolution(problem=Problem("invalid_url", "That YouTube link has no video"))
            title, subtitle, duration = YOUTUBE_TITLES.get(video, ("YouTube video", None, None))
            art = {
                "ALPINELIGHT": "fixture:alpine-light.jpg",
                "COASTBYRAIL": "fixture:italian-summer-01.jpg",
            }.get(video)
            media = Media("youtube_video", {"video_id": video}, title, subtitle, "YouTube", art, duration)
            return Resolution(
                [Candidate(media, start, "link" if start is not None else None, ("vacuumtube",))]
            )
        if host == "films.example":
            if "crossing" in parts.path:
                return Resolution(
                    [
                        Candidate(
                            Media(
                                "movie",
                                {"imdb_id": "tt9000001"},
                                "The Crossing",
                                "1961 · Mystery",
                                "Stremio TV",
                                "fixture:the-crossing-1961.jpg",
                                5640.0,
                            ),
                            player_ids=("stremio",),
                        ),
                        Candidate(
                            Media(
                                "movie",
                                {"imdb_id": "tt9000002"},
                                "The Crossing",
                                "2023 · Drama",
                                "Stremio TV",
                                "fixture:the-crossing-2023.jpg",
                                6780.0,
                            ),
                            player_ids=("stremio",),
                        ),
                    ],
                    ambiguous=True,
                )
            if "/watch/" in parts.path:
                media = Media("webpage", {"url": url}, "The Crossing", None, "Website link")
                return Resolution([Candidate(media, player_ids=("direct",))])
            return Resolution(problem=Problem("no_match", "No film matches that title", ("find_in_stremio",)))
        if host == "media.example":
            fmt = "hls" if parts.path.endswith(".m3u8") else "mp4"
            media = Media(
                "stream", {"url": url, "format": fmt}, parts.path.rsplit("/", 1)[-1], None, "Web video"
            )
            return Resolution([Candidate(media, start, "link" if start is not None else None, ("direct",))])
        return Resolution(
            problem=Problem("unsupported_media", "No player on this TV can open this link", ("mirror",))
        )


ITALIAN = [
    ("Vernazza", "photo"),
    ("Vernazza", "photo"),
    ("Manarola", "photo"),
    ("Riomaggiore", "photo"),
    ("Corniglia", "photo"),
    ("Monterosso", "video"),
    ("Monterosso", "photo"),
    ("Portovenere", "photo"),
    ("Lerici", "photo"),
]


class FakePhotoSource:
    """A read-only Immich: there is no method that writes."""

    def __init__(self, artwork_dir: Path | None = None):
        self.artwork_dir = artwork_dir
        self.calls: list[tuple[str, Any]] = []
        self.connected = True
        self.album_assets: dict[str, list[PhotoItem]] = {
            "al-italian-summer": [
                PhotoItem(f"a-italian-{n:02d}", kind, 24.0 if kind == "video" else None, place, 1600, 1067)
                for n, (place, kind) in enumerate(ITALIAN, start=1)
            ],
            "al-red-bicycle": [PhotoItem("a-red-bicycle", "photo", None, "Lerici", 1067, 1600)],
        }
        self.titles = {"al-italian-summer": "Italian summer", "al-red-bicycle": "Red bicycle"}

    async def status(self) -> ControlResult:
        self.calls.append(("status", None))
        return ControlResult(self.connected)

    async def albums(self) -> Sequence[PhotoAlbum]:
        self.calls.append(("albums", None))
        return [PhotoAlbum(a, self.titles[a], len(items)) for a, items in self.album_assets.items()]

    async def album_items(self, album_id: str) -> Sequence[PhotoItem]:
        self.calls.append(("album_items", album_id))
        return list(self.album_assets.get(album_id, []))

    async def items(self, asset_ids: Sequence[str]) -> Sequence[PhotoItem]:
        self.calls.append(("items", tuple(asset_ids)))
        known = {i.asset_id: i for items in self.album_assets.values() for i in items}
        return [known[a] for a in asset_ids if a in known]

    async def thumbnail(self, asset_id: str) -> tuple[bytes, str] | None:
        self.calls.append(("thumbnail", asset_id))
        if asset_id.startswith("a-italian-") and self.artwork_dir is not None:
            path = self.artwork_dir / f"italian-summer-{asset_id[-2:]}.jpg"
            if path.is_file():
                return path.read_bytes(), "image/jpeg"
        known = {i.asset_id for items in self.album_assets.values() for i in items}
        return (TINY_PNG, "image/png") if asset_id in known else None

    async def original(self, asset_id: str) -> AsyncIterator[bytes]:
        self.calls.append(("original", asset_id))
        yield TINY_PNG

    def add(self, album_id: str, item: PhotoItem) -> None:
        """A new photo appears in the album upstream (live album tests)."""
        self.album_assets.setdefault(album_id, []).append(item)


class FakeTransferStore:
    def __init__(self, root: Path, max_bytes: int = 4 * 1024**3, free: int | None = None):
        self.root = root
        self.max_bytes = max_bytes
        self.free = free
        self.items: dict[str, TransferInfo] = {}
        self.released: list[str] = []
        self.owners: dict[str, str] = {}
        self.extended: list[tuple[str, float]] = []
        self.ended: list[str] = []
        self.counter = 0

    def _path(self, transfer_id: str) -> Path:
        return self.root / f"{transfer_id}.part"

    async def create(self, owner: str, name: str, size: int, mime: str | None) -> TransferInfo:
        self.root.mkdir(parents=True, exist_ok=True)
        self.counter += 1
        transfer_id = f"t-{self.counter:04d}"
        if size > self.max_bytes or (self.free is not None and size > self.free):
            code = "too_large" if size > self.max_bytes else "no_space"
            return TransferInfo(
                transfer_id, name, size, 0, "failed", mime, None, Problem(code, "Not enough room")
            )
        self._path(transfer_id).write_bytes(b"")
        info = TransferInfo(transfer_id, name, size, 0, "receiving", mime, self._path(transfer_id))
        self.items[transfer_id] = info
        self.owners[transfer_id] = owner
        return info

    async def write(self, transfer_id: str, offset: int, data: bytes) -> TransferInfo:
        info = self.items[transfer_id]
        if info.state != "receiving" or offset != info.received or info.received + len(data) > info.size:
            failed = replace(info, state="failed", problem=Problem("too_large", "More data than announced"))
            self.items[transfer_id] = failed
            self._path(transfer_id).unlink(missing_ok=True)
            return failed
        with self._path(transfer_id).open("ab") as stream:
            stream.write(data)
        info = replace(info, received=info.received + len(data))
        self.items[transfer_id] = info
        return info

    async def finish(self, transfer_id: str) -> TransferInfo:
        info = self.items[transfer_id]
        if info.mime and not info.mime.startswith(("video/", "audio/", "image/")):
            self._path(transfer_id).unlink(missing_ok=True)
            info = replace(
                info, state="failed", problem=Problem("unsupported_media", "The TV cannot play this file")
            )
        else:
            info = replace(info, state="ready")
        self.items[transfer_id] = info
        return info

    async def cancel(self, transfer_id: str) -> None:
        if transfer_id in self.items:
            self.items[transfer_id] = replace(self.items[transfer_id], state="canceled", path=None)
        self._path(transfer_id).unlink(missing_ok=True)

    async def release(self, transfer_id: str) -> None:
        self.released.append(transfer_id)
        self._path(transfer_id).unlink(missing_ok=True)

    async def cleanup(self, *, startup: bool = False) -> int:
        if not self.root.exists():
            return 0
        removed = 0
        for path in self.root.glob("*.part"):
            if startup or path.stem not in self.items:
                path.unlink(missing_ok=True)
                removed += 1
        return removed

    async def get(self, transfer_id: str) -> TransferInfo | None:
        return self.items.get(transfer_id)

    async def end_owner(self, owner: str) -> int:
        self.ended.append(owner)
        mine = [t for t, o in self.owners.items() if o == owner and t in self.items]
        for transfer_id in mine:
            await self.cancel(transfer_id)
        return len(mine)

    async def extend(self, transfer_id: str, seconds: float) -> None:
        self.extended.append((transfer_id, seconds))


@dataclass
class FakeRoomControl:
    cec_connected: bool = True
    tv_power: str = "on"
    active_source: bool = True
    text_active: bool = False
    volume_mode: str = "step"
    wakes: int = 0
    power_offs: int = 0
    keys: list[str] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)
    volumes: list[tuple[str, float | None]] = field(default_factory=list)

    async def state(self) -> RoomState:
        return RoomState(self.cec_connected, self.tv_power, self.active_source, Volume(self.volume_mode))

    async def wake_and_select(self) -> ControlResult:
        if not self.cec_connected:
            return ControlResult(False, Problem("player_unreachable", "HDMI-CEC is not connected"))
        self.wakes += 1
        self.tv_power, self.active_source = "on", True
        return ControlResult(True)

    async def power_off(self) -> ControlResult:
        self.power_offs += 1
        self.tv_power = "standby"
        return ControlResult(True)

    async def volume(self, action: str, value: float | None = None) -> ControlResult:
        self.volumes.append((action, value))
        return ControlResult(True)

    async def key(self, key: str) -> ControlResult:
        if key not in ("up", "down", "left", "right", "ok", "back", "home"):
            return ControlResult(False, Problem("unsupported", "Not an allowed key"))
        self.keys.append(key)
        return ControlResult(True)

    async def text(self, text: str) -> ControlResult:
        if not self.text_active:
            return ControlResult(False, Problem("not_ready", "No text field"))
        self.texts.append(text)
        return ControlResult(True)

    async def text_entry_active(self) -> bool:
        return self.text_active


class FakeMirrorReceiver:
    def __init__(self) -> None:
        self.started: list[str] = []
        self.signals: list[tuple[str, dict]] = []
        self.stopped: list[str] = []
        self.senders: dict[str, Callable[[dict], Awaitable[None]]] = {}
        self.listeners: list[Callable[[Any], None]] = []
        self.fail_next = False
        self.sound = True  # whether this TV can play the phone's sound
        self.asked: list[tuple[bool, str | None]] = []  # (audio, profile) of every start
        self.fills: list[bool] = []  # "Fill the screen in landscape", as it was given

    def fill_landscape(self, on: bool) -> None:
        self.fills.append(on)

    def capabilities(self) -> dict[str, Any]:
        return {"audio": self.sound, "video_codecs": ["VP8", "H264"], "stats": True, "sound_ahead": True}

    async def stats(self, mirror_id: str) -> dict[str, Any] | None:
        if mirror_id not in self.senders:
            return None
        video: dict[str, Any] = dict.fromkeys(
            ("codec", "width", "height", "received_fps", "decoded_fps", "presented_fps", "bitrate",
             "packets_lost", "jitter", "longest_stall")
        )  # fmt: skip
        video |= {"decoder": "software", "dropped": 0, "pending": 0}
        video["renderer"] = {"backpressure": False, "restarts": 0}
        sound = {"state": "off", "codec": None, "drift": None}
        return {"connection": "connected", "since": 1.0, "silent": 0.1, "video": video, "audio": sound}

    def subscribe(self, listener: Callable[[Any], None]) -> Callable[[], None]:
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener) if listener in self.listeners else None

    def publish(
        self,
        mirror_id: str,
        state: str,
        width: int | None = None,
        height: int | None = None,
        audio: str = "off",
        stalled: bool = False,
        window: int = 1,
    ) -> None:
        """Report a state through ``subscribe`` (the other path is ``send_signal({"state": ...})``)."""
        snapshot = SimpleNamespace(
            mirror_id=mirror_id,
            state=state,
            width=width,
            height=height,
            audio=audio,
            stalled=stalled,
            window=window,
        )
        for listener in list(self.listeners):
            listener(snapshot)

    async def start(
        self,
        mirror_id: str,
        send_signal: Callable[[dict], Awaitable[None]],
        *,
        audio: bool = False,
        profile: str | None = None,
        **told: Any,
    ) -> ControlResult:
        self.asked.append((audio, profile))
        self.told = told
        if self.fail_next:
            self.fail_next = False
            return ControlResult(False, Problem("unsupported", "Mirroring could not start"))
        self.started.append(mirror_id)
        self.senders[mirror_id] = send_signal
        return ControlResult(True)

    async def signal(self, mirror_id: str, message: dict) -> None:
        self.signals.append((mirror_id, message))
        sender = self.senders.get(mirror_id)
        if sender is not None and "sdp" in message:
            await sender({"sdp": {"type": "answer", "sdp": "v=0 fake"}})

    async def go_live(self, mirror_id: str, width: int = 1080, height: int = 2400) -> None:
        await self.senders[mirror_id]({"state": "live", "width": width, "height": height})

    async def stop(self, mirror_id: str) -> None:
        self.stopped.append(mirror_id)
        self.senders.pop(mirror_id, None)


class FakeSoundOutput:
    """The bridge's side of ``SoundOutput``. ``films`` play although nobody cast them; ``log`` holds
    every call, in order, with the ``resume`` it was given."""

    def __init__(self) -> None:
        self.films: list[str] = []
        self.paused: list[str] = []
        self.output = "free"  # what the next ``take`` finds
        self.log: list[tuple[str, str | None, bool]] = []
        self.bridge = True
        self.broken = False
        self.gate = asyncio.Event()  # cleared: ``take`` waits, as for an app that is slow to let go
        self.gate.set()
        self.held: list[str] = []

    async def playing(self) -> Sequence[str]:
        if self.broken:
            raise OSError
        return tuple(self.films)

    async def take(self, *, resume: bool) -> SoundHold | None:
        if self.broken:
            raise OSError
        await self.gate.wait()
        if not self.bridge:
            return None
        hold = SoundHold(f"h{len(self.log)}", self.output, tuple(self.films) if self.output != "free" else ())
        self.paused, self.films = self.paused + self.films, []
        self.held.append(hold.hold_id)
        self.log.append(("take", hold.hold_id, resume))
        return hold

    async def release(self, hold: SoundHold, *, resume: bool) -> None:
        if self.broken:
            raise OSError
        self.held.remove(hold.hold_id)
        self.log.append(("release", hold.hold_id, resume))
        if not self.held:
            self.films, self.paused = (self.films + self.paused if resume else self.films), []


class FakeAssistTurn:
    """What a phone's turn did to the assistant; ``say`` is what the assistant tells back."""

    def __init__(self, assistant: FakeAssistant, request: AssistRequest):
        self.assistant, self.request = assistant, request
        self.heard = bytearray()
        self.ended = self.cancelled = self.closed = False
        self.takes = True  # False: audio is not taken on in time
        self._events: asyncio.Queue[Mapping[str, Any] | None] = asyncio.Queue()

    def say(self, kind: str, **values: Any) -> None:
        self._events.put_nowait({"type": kind, **values})

    def vanish(self) -> None:
        """The stream closes without a last word: the assistant stopped."""
        self._events.put_nowait(None)

    def answer(self, text: str = "Turned off the light", **values: Any) -> None:
        heard = self.request.text or "turn off the hallway light"
        if self.request.source != "text":
            self.say("state", state="processing")
            self.say("transcript", text=heard, final=True)
        spoken = "tv" if self.request.destination == "tv" else "none"
        result = {"action": True, "follow_up": False, "conversation_id": "conversation-1", "spoken": spoken}
        self.say("result", **{"transcript": heard, "response": text, **result, **values})

    async def audio(self, data: bytes) -> bool:
        self.heard += data
        return self.takes

    def end(self) -> None:
        self.ended = True
        if self.assistant.answers:
            self.answer()

    async def receive(self) -> Mapping[str, Any] | None:
        return await self._events.get()

    def cancel(self) -> None:
        self.cancelled = True
        self.vanish()

    async def close(self) -> None:
        self.closed = True


class FakeAssistant:
    """``answers``: every request gets an answer by itself (``couchloom-castd --fakes``); otherwise a test
    says what comes back, through ``turns[-1]``. ``opening`` cleared: ``open`` does not come back."""

    def __init__(self) -> None:
        self.now = AssistState(None, True, True, ("tv", "silent"), instance=":1.1")
        self.listeners: list[Callable[[AssistState], None]] = []
        self.turns: list[FakeAssistTurn] = []
        self.answers = True
        self.refuse: AssistRefused | None = None
        self.broken = False
        self.opening = asyncio.Event()
        self.opening.set()

    def state(self) -> AssistState:
        return self.now

    def subscribe(self, listener: Callable[[AssistState], None]) -> Callable[[], None]:
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener)

    async def refresh(self) -> None:
        if self.broken:
            raise OSError

    def change(self, **values: Any) -> None:
        self.now = replace(self.now, **values)
        for listener in list(self.listeners):
            listener(self.now)

    async def open(self, request: AssistRequest) -> FakeAssistTurn | AssistRefused:
        if self.broken:
            raise OSError(request.text)
        await self.opening.wait()
        if self.refuse is not None:
            return self.refuse
        turn = FakeAssistTurn(self, request)
        self.turns.append(turn)
        if self.answers and request.source == "text":
            turn.answer()
        return turn


class FakeConnection:
    def __init__(self, cid: str, name: str, state: str = "not_configured"):
        self.id, self.name, self.state = cid, name, state
        self.configured: list[Mapping[str, str]] = []
        self.sign_in: ServiceStatus | Problem | None = None  # what ``import_from`` answers, when not success

    async def import_from(self, source: str) -> ServiceStatus | Problem:
        if self.id != "music_assistant" or source != "couchside":
            return Problem("invalid_request", "There is no sign-in to use from there")
        if self.sign_in is None:
            self.state = "connected"
        return self.sign_in or await self.status()

    async def status(self) -> ServiceStatus:
        return ServiceStatus(self.id, self.name, self.state)

    async def test(self) -> ServiceStatus:
        return ServiceStatus(
            self.id, self.name, self.state, "Test passed" if self.state == "connected" else None
        )

    async def configure(self, values: Mapping[str, str]) -> ServiceStatus:
        self.configured.append({k: ("***" if "key" in k or "token" in k else v) for k, v in values.items()})
        if self.id == "airplay":
            self.state = "connected" if values.get("enabled") == "true" else "off"
        else:
            self.state = "connected"
        return await self.status()

    async def disconnect(self) -> ServiceStatus:
        self.state = "off"
        return await self.status()

    def describe(self) -> Mapping[str, Any]:
        return {
            "fields": [
                {"name": "url", "label": "Server address", "secret": False},
                {"name": "api_key", "label": "API key", "secret": True},
            ]
        }


class FakePublisher:
    def __init__(self) -> None:
        self.snapshots: list[Mapping[str, Any]] = []

    async def publish(self, snapshot: Mapping[str, Any]) -> None:
        self.snapshots.append(snapshot)


@dataclass
class Fakes:
    players: dict[str, FakePlayer]
    resolver: FakeResolver
    photos: FakePhotoSource
    transfers: FakeTransferStore
    room: FakeRoomControl
    mirror: FakeMirrorReceiver
    connections: dict[str, FakeConnection]
    publisher: FakePublisher
    sound: FakeSoundOutput
    assistant: FakeAssistant


def install_fakes(registry: Any, *, artwork_dir: Path | None = None) -> Fakes:
    """Register a fake for every port on ``registry`` and return them for scripting."""
    players = {p.id: p for p in default_players()}
    for player in players.values():
        registry.add_player(player)
    resolver = FakeResolver()
    registry.add_resolver(resolver)
    photos = FakePhotoSource(artwork_dir)
    registry.set_photo_source(photos)
    transfers = FakeTransferStore(Path(registry.cache_dir) / "transfers")
    registry.set_transfer_store(transfers)
    room = FakeRoomControl()
    registry.set_room_control(room)
    mirror = FakeMirrorReceiver()
    registry.set_mirror_receiver(mirror)
    sound = FakeSoundOutput()
    registry.set_sound_output(sound)
    assistant = FakeAssistant()
    registry.set_assistant(assistant)
    connections = {
        "immich": FakeConnection("immich", "Immich", "connected"),
        "music_assistant": FakeConnection("music_assistant", "Music Assistant", "connected"),
        "home_assistant": FakeConnection("home_assistant", "Home Assistant", "not_configured"),
        "airplay": FakeConnection("airplay", "AirPlay", "off"),
    }
    for connection in connections.values():
        registry.add_connection(connection)
    publisher = FakePublisher()
    registry.add_publisher(publisher)
    return Fakes(players, resolver, photos, transfers, room, mirror, connections, publisher, sound, assistant)
