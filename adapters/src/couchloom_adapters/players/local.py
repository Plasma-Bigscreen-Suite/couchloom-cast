"""Players that live on the TV itself: the Immich viewer, the direct player and the page opener."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import shutil
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

from couchloom_media.immich import ImmichError, ImmichPhotoSource
from couchloom_media.mpv import DirectPlayer, MpvError
from couchloom_media.slideshow import Options, PhotoSession, SessionError
from couchloom_media.sniff import IMAGE_EXTENSIONS
from couchloom_protocol.ports import (
    ControlResult,
    OpenRequest,
    OpenResult,
    PlaybackState,
    PlayerInfo,
    Problem,
    SafeFetcher,
)
from couchloom_protocol.sandbox import flatpak_id

from ..base import AdapterBase, fail, refuse

SLIDESHOW_ACTIONS = ("play", "pause", "next", "previous", "stop")


class ImmichViewerAdapter(AdapterBase):
    """Shows exactly the resolved assets, in their order. Reads only; the session is the state.

    ``media.ref``: ``immich_assets`` ``{"asset_ids": [...], "start_index"?}``;
    ``immich_album`` ``{"album_id", "start_index"?, "live"?, "asset_ids"?}`` (``asset_ids``
    present means a partial selection from the album, which can never go live).
    """

    id = "immich_viewer"
    name = "Immich"

    def __init__(self, source: ImmichPhotoSource, *, tick: float = 0.5, live_every: float = 60.0):
        super().__init__()
        self.source = source
        self.tick = tick
        self.live_every = live_every
        self.session: PhotoSession | None = None
        self.behind = False  # the TV shows something else
        self._rested = False  # and the slideshow, which ran, was paused for it
        self._front = asyncio.Event()
        self._front.set()
        self.key: str | None = None
        self.on_session: list[Callable[[PhotoSession | None], None]] = []

    async def info(self) -> PlayerInfo:
        if self.source.http is None:
            return PlayerInfo(
                self.id,
                self.name,
                False,
                False,
                ("immich_assets", "immich_album"),
                note="Immich is not connected on this TV (Settings → Connections)",
            )
        status = await self.source.status()
        return PlayerInfo(
            self.id,
            self.name,
            True,
            status.ok,
            ("immich_assets", "immich_album"),
            note=None if status.ok else (status.problem.message if status.problem else None),
        )

    async def _open(self, request: OpenRequest) -> OpenResult:
        media, ref = request.media, dict(request.media.ref or {})
        start = ref.get("start_index", 0)
        if type(start) is not int:
            return fail("unsupported", "The starting photo is not valid")
        try:
            if media.type == "immich_assets":
                ids = ref.get("asset_ids")
                if not isinstance(ids, list) or not ids:
                    return fail("no_match", "No photos were chosen")
                items = await self.source.items(ids)
                if len(items) != len(dict.fromkeys(ids)):
                    return fail("no_match", "Some chosen photos are not available to this TV")
                session = PhotoSession(items, start_index=start)
            elif media.type == "immich_album":
                album, items = await self.source.album(str(ref.get("album_id") or ""))
                chosen = ref.get("asset_ids")
                whole = chosen is None
                if not whole:
                    wanted = set(chosen) if isinstance(chosen, list) else set()
                    items = [i for i in items if i.asset_id in wanted]
                    if len(items) != len(wanted):
                        return fail("no_match", "Some chosen photos are no longer in this album")
                options = Options(live=bool(ref.get("live")) and whole)
                if ref.get("live") and not whole:
                    return fail("unsupported", "Only a whole album can follow new photos")
                session = PhotoSession(
                    items,
                    start_index=start,
                    album=(album.id, album.title),
                    whole_album=whole,
                    options=options,
                )
            else:
                return fail("unsupported", "The Immich viewer shows Immich photos and albums only")
        except ImmichError as exc:
            return fail(exc.code if exc.code != "no_match" else "no_match", str(exc))
        except SessionError as exc:
            return fail(exc.code, str(exc))
        await self._replace(session, request.command_id)
        return OpenResult(True, "playing", item_key=self.key)

    async def _replace(self, session: PhotoSession | None, command_id: str | None) -> None:
        for task in list(self._tasks):
            task.cancel()
        self._in_front()
        self.session = session
        self.key = f"immich:{command_id}" if session else None
        if session is not None:
            session.listeners.append(lambda s: self.emit(self._state_now()))
            self.spawn(self._clock(session))
        for listener in list(self.on_session):
            listener(session)
        self.emit(self._state_now())

    async def _clock(self, session: PhotoSession) -> None:
        since_live = 0.0
        while self.session is session:
            await asyncio.sleep(self.tick)
            await self._front.wait()
            session.tick()
            since_live += self.tick
            if session.options.live and session.album and since_live >= self.live_every:
                since_live = 0.0
                try:
                    _album, items = await self.source.album(session.album[0])
                    session.apply_album(items)
                except ImmichError:
                    pass

    def _in_front(self) -> None:
        self.behind = self._rested = False
        self._front.set()

    async def background(self, on: bool) -> None:
        """No photo passes by unseen: the slideshow waits, and goes on if it ran."""
        session = self.session
        if session is None or on == self.behind:
            return
        if on:
            self.behind, self._rested = True, session.playing
            self._front.clear()
            session.pause()
        else:
            rested = self._rested
            self._in_front()
            session.play() if rested else self.emit(self._state_now())

    def _state_now(self) -> PlaybackState | None:
        session = self.session
        if session is None:
            return None
        caps = ("play", "pause", "next", "previous", "stop")
        current = session.current
        return PlaybackState(
            status="playing" if session.playing else "paused",
            item_key=self.key,
            capabilities=caps,
            title=session.album[1] if session.album else None,
            subtitle=f"{session.index + 1} of {len(session.items)}",
            duration=current.duration if current.kind == "video" else None,
            background=self.behind,
        )

    async def state(self) -> PlaybackState | None:
        return self._state_now()

    async def control(
        self, action: str, value: float | bool | str | None, item_key: str | None
    ) -> ControlResult:
        session = self.session
        if session is None:
            return refuse("not_ready", "No photos are showing")
        if item_key is not None and item_key != self.key:
            return refuse("wrong_item", "Other photos are showing now")
        try:
            if action == "play":
                self._in_front()  # the person decides, also from another room
                session.play()
            elif action == "pause":
                self._rested = False
                session.pause()
            elif action == "next":
                session.next()
            elif action == "previous":
                session.previous()
            elif action == "goto":
                session.goto(int(value))  # type: ignore[arg-type]
            elif action == "stop":
                await self._replace(None, None)
            else:
                return refuse("unsupported", f"The slideshow does not offer {action}")
        except (SessionError, TypeError, ValueError) as exc:
            return refuse("unsupported", str(exc))
        return ControlResult(True)

    def set_options(self, **options: Any) -> ControlResult:
        if self.session is None:
            return refuse("not_ready", "No photos are showing")
        try:
            self.session.set_options(**options)
        except SessionError as exc:
            return refuse(exc.code, str(exc))
        return ControlResult(True)

    async def focus(self) -> ControlResult:
        return ControlResult(True)  # the TV app shows the session; nothing external to raise


def _key(location: str) -> str:
    return "direct:" + hashlib.sha256(location.encode()).hexdigest()[:16]


SiteStream = Callable[[str], Awaitable[str | Problem | None]]


class DirectAdapter(AdapterBase):
    """``stream`` (validated http(s) media) and ``file`` (a managed transfer) in the managed mpv.

    ``site_stream`` (``VideoSiteResolver.open_stream``) turns a Twitch or Vimeo page into its
    checked stream address when the item is opened, since such addresses are signed and expire."""

    id = "direct"
    name = "Video player"
    makes_sound = True  # ``OwnSound``: the receiver frees the TV's sound output for it

    def __init__(
        self,
        player: DirectPlayer,
        fetcher: SafeFetcher,
        *,
        proxy_start: Callable[[], Awaitable[None]],
        transfer_root: Path,
        site_stream: SiteStream | None = None,
    ):
        super().__init__()
        self.player = player
        self.fetcher = fetcher
        self.site_stream = site_stream
        self.proxy_start = proxy_start
        self.transfer_root = Path(transfer_root)
        player.listeners.append(lambda state: self.emit(state))

    def _in_transfer_root(self, path: Path) -> bool:
        return path.resolve().parent == self.transfer_root.resolve() and path.is_file()

    async def info(self) -> PlayerInfo:
        installed = bool(self.player.process.binary)
        return PlayerInfo(
            self.id,
            self.name,
            installed,
            installed,
            ("stream", "file"),
            note=None if installed else "mpv is not installed on this TV",
        )

    async def _open(self, request: OpenRequest) -> OpenResult:
        media, image = request.media, False
        if not self.player.process.binary:
            return fail("player_missing", "mpv is not installed on this TV")
        if media.type == "stream":
            url = (media.ref or {}).get("url")
            if not isinstance(url, str):
                return fail("invalid_url", "There is no address to play")
            found = await self.site_stream(url) if self.site_stream is not None else None
            if isinstance(found, Problem):
                return OpenResult(False, "failed", problem=found)
            url = found or url
            blocked = await self.fetcher.check(url)  # checked again at the time of use
            if blocked is not None:
                return OpenResult(False, "failed", problem=blocked)
            location, network = url, True
            await self.proxy_start()
        elif media.type == "file":
            path = request.local_path
            if path is None or not await asyncio.to_thread(self._in_transfer_root, Path(path)):
                return fail("expired", "The temporary copy of this file is gone")
            location, network = str(path), False
            image = Path(path).suffix in IMAGE_EXTENSIONS  # the transfer store named it by its contents
        else:
            return fail("unsupported", "The video player plays streams and files", "choose_player")
        key = _key(f"{request.command_id}:{location}")
        try:
            await self.player.load(
                location,
                item_key=key,
                start=request.start_time,
                title=media.title,
                live=media.live,
                network=network,
                image=image,
            )
        except (MpvError, OSError, TimeoutError) as exc:
            return fail("player_unreachable", f"The video player could not start ({type(exc).__name__})")
        return OpenResult(True, "opening", item_key=key)

    async def state(self) -> PlaybackState | None:
        return self.player.state()

    async def control(
        self, action: str, value: float | bool | str | None, item_key: str | None
    ) -> ControlResult:
        state = self.player.state()
        if state is None or state.status in ("ended", "failed"):
            return refuse("not_ready", "Nothing is playing in the video player")
        if item_key is not None and item_key != state.item_key:
            return refuse("wrong_item", "Something else is playing now")
        allowed = set(state.capabilities) | {"volume_set", "volume_up", "volume_down", "mute", "unmute"}
        allowed.add("stop")  # also while it opens: it then never starts
        if action not in allowed:
            return refuse("unsupported", f"The video player cannot {action} this")
        try:
            await self.player.control(action, value)
        except MpvError as exc:
            return refuse("player_unreachable", str(exc))
        return ControlResult(True)

    def on_focus(self, listener: Callable[[bool], None]) -> None:
        self.player.focus_listeners.append(listener)

    async def background(self, on: bool) -> None:
        with contextlib.suppress(MpvError):  # it went away: its state says so
            await self.player.background(on)

    async def focus(self) -> ControlResult:
        return ControlResult(True)

    async def close(self) -> None:
        await super().close()
        await self.player.process.stop()


Launcher = Callable[[Sequence[str]], Awaitable[int]]


async def _launch(argv: Sequence[str]) -> int:
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True,
    )
    return await proc.wait()


class BrowserAdapter(AdapterBase):
    """A page opener: hands a public page to the TV's default browser. It cannot see playback,
    so it reports ``ready`` at most and says ``verified_playback=False`` (P23)."""

    id = "browser"
    name = "Web browser"

    def __init__(self, fetcher: SafeFetcher, *, launcher: Launcher = _launch, which=shutil.which):
        super().__init__()
        self.fetcher = fetcher
        self.launcher = launcher
        self.which = which
        self.opened: str | None = None

    def _opener(self) -> list[str] | None:
        # Inside the Flatpak only xdg-open: the runtime's one hands the link to the OpenURI portal,
        # so the host's browser opens it; gio and kde-open would look inside the sandbox.
        openers = [["xdg-open"]] if flatpak_id() else [["xdg-open"], ["gio", "open"], ["kde-open"]]
        for argv in openers:
            if self.which(argv[0]):
                return [self.which(argv[0]), *argv[1:]]
        return None

    async def info(self) -> PlayerInfo:
        ok = self._opener() is not None
        return PlayerInfo(
            self.id,
            self.name,
            ok,
            ok,
            ("webpage", "stream"),
            verified_playback=False,
            note="Opens the page only; the TV cannot confirm playback"
            if ok
            else "No web browser opener is installed on this TV",
        )

    async def _open(self, request: OpenRequest) -> OpenResult:
        url = (request.media.ref or {}).get("url")
        if request.media.type not in ("webpage", "stream") or not isinstance(url, str):
            return fail("unsupported", "The browser opens web pages only")
        blocked = await self.fetcher.check(url)
        if blocked is not None:
            return OpenResult(False, "failed", problem=blocked)
        opener = self._opener()
        if opener is None:
            return fail("player_missing", "No web browser opener is installed on this TV")
        # The URL passed the http(s) check, so it can never be read as an option.
        code = await self.launcher([*opener, url])
        if code != 0:
            return fail("player_unreachable", "The browser could not be opened")
        self.opened = _key(url)
        return OpenResult(True, "ready", item_key=self.opened)

    async def state(self) -> PlaybackState | None:
        return PlaybackState("ready", self.opened) if self.opened else None

    async def control(
        self, action: str, value: float | bool | str | None, item_key: str | None
    ) -> ControlResult:
        return refuse("unsupported", "The TV cannot control playback inside a web page")

    async def focus(self) -> ControlResult:
        return ControlResult(True)
