"""The managed direct player: a supervised ``mpv`` child controlled over a private IPC socket.

Why a child and not libmpv in-process: the television has ``libmpv.so.2`` but no headers and no
Python bindings, and a decoder crash inside the receiver would take every session, the queue
and the pairing state with it. The ``mpv`` binary is the same libmpv; as a child it can crash,
be restarted, and never blocks the receiver's event loop.

Hardening (``ARGS``): ``--no-config`` (no user config, scripts or profiles), ``--ytdl=no`` (no
youtube-dl hook), ``--load-scripts=no`` and no built-in scripts, ``--cookies=no``,
``--resume-playback=no`` (nothing written to the home directory), ``--tls-verify=yes``,
``--load-unsafe-playlists=no`` (mpv's own playlist parsers cannot pull in local paths), and
FFmpeg's ``protocol_whitelist`` limited to network protocols (``http,https,tls,tcp,httpproxy,
crypto``; no ``file``, ``data``, ``rtmp``, ``udp``, ``concat`` ...), which FFmpeg applies to every
nested open of the HLS/DASH demuxers, so a playlist cannot point at local files. (mpv's
``--access-references=no`` is not used: on mpv 0.37 it refuses every HLS stream, verified on the
TV.) No sub/audio/cover auto-loading, no default key bindings. It is started with
``argv`` (never a shell) and a minimal environment without any ``*_proxy`` variable; the
filtering proxy is set through IPC (``http-proxy``) so FFmpeg sends the first URL, every nested
playlist/segment/key and every redirect hop through ``FilteringProxy``. Local transfers are
played from the managed transfer directory only.

The window is full screen, and closes when an item has played to its end. A picture stays until it is
stopped or replaced (mpv would end it after 5 seconds).

The player belongs to the receiver: once it plays, the sender can disconnect.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import os
import shutil
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from couchloom_protocol.ports import PlaybackState, Problem, Volume

from .private import private_dir

PROTOCOLS = "http,https,tls,tcp,httpproxy,crypto"
ARGS = (
    "--no-config",
    "--idle=yes",
    "--keep-open=yes",
    "--force-window=no",
    "--fs",
    "--image-display-duration=inf",
    "--terminal=no",
    "--msg-level=all=error",
    "--ytdl=no",
    "--load-scripts=no",
    "--osc=no",
    "--load-stats-overlay=no",
    "--load-osd-console=no",
    "--load-auto-profiles=no",
    "--cookies=no",
    "--resume-playback=no",
    "--save-position-on-quit=no",
    "--tls-verify=yes",
    "--load-unsafe-playlists=no",
    "--sub-auto=no",
    "--audio-file-auto=no",
    "--cover-art-auto=no",
    "--input-default-bindings=no",
    "--input-terminal=no",
    "--network-timeout=20",
    "--demuxer-max-bytes=150MiB",
    f"--demuxer-lavf-o=protocol_whitelist=[{PROTOCOLS}]",
    "--stream-lavf-o=reconnect=1",
    "--hwdec=auto-safe",
)
ENV_KEEP = (
    "PATH",
    "XDG_RUNTIME_DIR",
    "WAYLAND_DISPLAY",
    "DISPLAY",
    "XAUTHORITY",
    "XDG_SESSION_TYPE",
    "PULSE_SERVER",
    "PIPEWIRE_REMOTE",
    "LANG",
    "LC_ALL",
    "DBUS_SESSION_BUS_ADDRESS",
)
OBSERVED = (
    "path",
    "media-title",
    "time-pos",
    "duration",
    "pause",
    "idle-active",
    "eof-reached",
    "seekable",
    "paused-for-cache",
    "volume",
    "mute",
    "width",
    "height",
    "focused",
)


def find_mpv() -> str | None:
    return shutil.which("mpv")


class MpvError(Exception):
    pass


class MpvProcess:
    """One mpv child and its JSON IPC connection."""

    start_attempts = 100  # x 0.05 s: how long mpv gets to open its control socket
    quit_timeout = 3.0  # after ``quit``, before the child is killed

    def __init__(
        self,
        runtime_dir: Path,
        *,
        binary: str | None = None,
        extra_args: tuple[str, ...] = (),
        home: Path | None = None,
    ):
        self.binary = binary or find_mpv()
        self.runtime_dir = Path(runtime_dir)
        self.extra_args = tuple(extra_args)
        self.home = home
        self.proc: asyncio.subprocess.Process | None = None
        self.socket_path: Path | None = None
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}
        self._task: asyncio.Task | None = None
        self.on_event: Callable[[dict[str, Any]], None] = lambda event: None
        self.on_exit: Callable[[int | None], None] = lambda code: None

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def start(self) -> None:
        if self.running:
            return
        if not self.binary:
            raise MpvError("mpv is not installed")
        private_dir(self.runtime_dir)
        self.socket_path = self.runtime_dir / f"mpv-{os.getpid()}-{next(self._ids)}.sock"
        env = {k: os.environ[k] for k in ENV_KEEP if k in os.environ}
        env["HOME"] = str(self.home or self.runtime_dir)
        argv = [self.binary, *ARGS, *self.extra_args, f"--input-ipc-server={self.socket_path}"]
        self.proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
            start_new_session=True,
        )
        for _ in range(self.start_attempts):
            if self.socket_path.exists():
                try:
                    self._reader, self._writer = await asyncio.open_unix_connection(
                        str(self.socket_path), limit=1 << 20
                    )
                    break
                except OSError:
                    pass
            if self.proc.returncode is not None:
                break
            await asyncio.sleep(0.05)
        if self._writer is None:
            await self.stop()
            raise MpvError("mpv did not open its control socket")
        os.chmod(self.socket_path, 0o600)
        self._task = asyncio.create_task(self._read())
        for n, name in enumerate(OBSERVED, start=1):
            await self.command("observe_property", n, name)

    async def _read(self) -> None:
        assert self._reader is not None
        try:
            while True:
                line = await self._reader.readline()
                if not line:
                    break
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if "request_id" in message and message["request_id"] in self._pending:
                    future = self._pending.pop(message["request_id"])
                    if not future.done():
                        future.set_result(message)
                        # The one who asked goes first: news that follows in the socket is newer.
                        await asyncio.sleep(0)
                elif "event" in message:
                    self.on_event(message)
        finally:
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(MpvError("mpv closed its control socket"))
            self._pending.clear()
            code = None
            if self.proc is not None:
                with contextlib.suppress(TimeoutError):
                    code = await asyncio.wait_for(self.proc.wait(), 2)
            self.on_exit(code)

    async def command(self, *args: Any, timeout: float = 5.0) -> Any:
        if self._writer is None or not self.running:
            raise MpvError("mpv is not running")
        request_id = next(self._ids)
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        self._writer.write(json.dumps({"command": list(args), "request_id": request_id}).encode() + b"\n")
        await self._writer.drain()
        try:
            async with asyncio.timeout(timeout):
                reply = await future
        finally:
            self._pending.pop(request_id, None)
        if reply.get("error") != "success":
            raise MpvError(str(reply.get("error")))
        return reply.get("data")

    async def stop(self) -> None:
        """Quit our own child; kill it (and only it) if it does not quit."""
        proc = self.proc
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(Exception):
                await self.command("quit", timeout=1.0)
            try:
                await asyncio.wait_for(proc.wait(), self.quit_timeout)
            except TimeoutError:
                proc.kill()
                await proc.wait()
        if self._writer is not None:
            self._writer.close()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        self._writer = self._reader = None
        self._task = None
        if self.socket_path is not None:
            with contextlib.suppress(FileNotFoundError):
                self.socket_path.unlink()


def _utc_now() -> datetime:
    return datetime.now(UTC)


class DirectPlayer:
    """Loads one item at a time into mpv and turns its properties into ``PlaybackState``.

    mpv sends each property on its own, the position before the duration. An item is therefore
    ``opening`` until mpv has opened it and answered how long it is and whether it can seek
    (``_file_opened``): a sender never sees it playing as a live stream without seeking first."""

    def __init__(
        self,
        process: MpvProcess,
        *,
        proxy_url: Callable[[], str] | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ):
        self.process = process
        self.proxy_url = proxy_url
        self.clock = clock
        self.props: dict[str, Any] = {}
        self.item_key: str | None = None
        self.loaded_path: str | None = None
        self.title: str | None = None
        self.live_hint = False
        self.image = False
        self.status = "ended"
        self.problem: Problem | None = None
        self.focused = False  # the window has the keyboard
        self.behind = False  # the TV shows something else (``background``)
        self._rested = False  # and what played was paused for it
        self.focus_listeners: list[Callable[[bool], None]] = []
        self.listeners: list[Callable[[PlaybackState | None], None]] = []
        self._opened: asyncio.Task | None = None
        self._closing: asyncio.Task | None = None
        process.on_event = self._event
        process.on_exit = self._exit

    def _emit(self) -> None:
        state = self.state()
        for listener in list(self.listeners):
            listener(state)

    def _event(self, event: dict[str, Any]) -> None:
        kind = event.get("event")
        if kind == "property-change" and event.get("name") == "focused":
            focused = event.get("data") is True
            if focused != self.focused:
                self.focused = focused
                for listener in list(self.focus_listeners):
                    listener(focused)
            return
        if kind == "property-change":
            self.props[event.get("name")] = event.get("data")
            if self.item_key and self.props.get("path") == self.loaded_path:
                if self.props.get("eof-reached"):
                    if self.status != "ended":
                        self._closing = asyncio.create_task(self._close_window(self.item_key))
                    self.status = "ended"
                elif self.status in ("playing", "paused") and self.props.get("time-pos") is not None:
                    self.status = "paused" if self.props.get("pause") else "playing"
        elif kind == "end-file" and self.item_key:
            reason = event.get("reason")
            if reason == "error":
                self.status = "failed"
                self.problem = _problem_for(event.get("file_error"))
            elif reason == "eof":
                self.status = "ended"
        elif kind == "file-loaded" and self.item_key and self.status == "opening":
            self._opened = asyncio.create_task(self._file_opened())
            return
        else:
            return
        self._emit()

    async def _close_window(self, item_key: str) -> None:
        """mpv keeps the last picture of an ended item up, over everything else on the TV."""
        if self.item_key == item_key:  # else the next item has the window
            with contextlib.suppress(MpvError, OSError, TimeoutError):
                await self.process.command("stop")

    async def _file_opened(self) -> None:
        """Ask for what an item is announced with, then announce it."""
        for name in ("duration", "seekable"):
            try:
                self.props[name] = await self.process.command("get_property", name)
            except MpvError as exc:
                if str(exc) != "property unavailable":
                    return  # mpv went away: ``_exit`` reports it
                self.props[name] = None  # a live stream has no duration
            except TimeoutError:
                pass  # a busy mpv: what it announced so far stands
        if self.status == "opening":
            self.status = "paused" if self.props.get("pause") else "playing"
            self._emit()

    async def background(self, on: bool) -> None:
        """Pause while nobody can see the window, and play on once it is in front. A picture has nothing to
        pause, and what a person had paused stays paused. A window that is minimized has to be opened anew:
        a program cannot raise its own."""
        if on == self.behind or self.item_key is None or self.status in ("ended", "failed"):
            return
        self.behind = on
        if on:
            self._rested = not self.image and not self.props.get("pause")
            if self._rested:
                await self._pause(True)
        else:
            rested, self._rested = self._rested, False
            if not self.focused:
                await self.process.command("set_property", "vid", "no")
                await self.process.command("set_property", "vid", "auto")
            if rested:
                await self._pause(False)
        self._emit()

    async def _pause(self, on: bool) -> None:
        await self.process.command("set_property", "pause", on)
        self.props["pause"] = on  # mpv says so as well, a moment later
        if self.status != "opening":
            self.status = "paused" if on else "playing"

    def _exit(self, code: int | None) -> None:
        if self.item_key and self.status not in ("ended", "failed"):
            self.status = "failed"
            self.problem = Problem("internal", "The video player stopped unexpectedly")
            self._emit()

    async def load(
        self,
        location: str,
        *,
        item_key: str,
        start: float | None = None,
        title: str | None = None,
        live: bool = False,
        network: bool = True,
        image: bool = False,
    ) -> None:
        await self.process.start()
        if self.behind:  # the new item gets a window of its own, in front
            self.behind = self._rested = False
            await self.process.command("stop")
        proxy = self.proxy_url() if (network and self.proxy_url) else ""
        await self.process.command("set_property", "http-proxy", proxy)
        await self.process.command(
            "set_property", "start", "none" if start is None or live else f"{float(start):.3f}"
        )
        await self.process.command("set_property", "force-media-title", title or "")
        # An animated picture goes on moving for as long as it is shown.
        await self.process.command("set_property", "loop-file", "inf" if image else "no")
        await self.process.command("set_property", "pause", False)
        if self._opened is not None:
            self._opened.cancel()  # it asks about the item before
        self.item_key, self.loaded_path, self.title, self.live_hint = item_key, location, title, live
        self.image = image
        self.status, self.problem = "opening", None
        for name in ("eof-reached", "time-pos", "duration", "seekable"):
            self.props.pop(name, None)
        await self.process.command("loadfile", location, "replace")
        self._emit()

    def state(self) -> PlaybackState | None:
        if self.item_key is None:
            return None
        p = self.props
        duration = p.get("duration") if isinstance(p.get("duration"), (int, float)) else None
        seekable = bool(p.get("seekable")) and duration is not None
        live = self.live_hint or (self.status == "playing" and duration is None)
        caps = ["play", "pause", "stop"] + (["seek"] if seekable and not live else [])
        level = p.get("volume")
        volume = Volume(
            "absolute",
            min(1.0, float(level) / 100) if isinstance(level, (int, float)) else None,
            bool(p.get("mute")) if p.get("mute") is not None else None,
        )
        position = p.get("time-pos") if isinstance(p.get("time-pos"), (int, float)) else None
        if self.image:  # shown, not played: it has no time, and nothing to pause
            duration, position, live, caps = None, None, False, ["stop"]
        return PlaybackState(
            status=self.status,
            item_key=self.item_key,
            position=position,
            position_at=self.clock() if position is not None else None,
            duration=duration,
            rate=0.0 if p.get("pause") or p.get("paused-for-cache") else 1.0,
            live=live,
            capabilities=tuple(caps) if self.status in ("playing", "paused") else (),
            volume=volume,
            title=self.title or p.get("media-title"),
            problem=self.problem,
            background=self.behind,
        )

    async def control(self, action: str, value: Any = None) -> None:
        commands = {
            "play": ("set_property", "pause", False),
            "pause": ("set_property", "pause", True),
            "stop": ("stop",),
            "seek": ("seek", value, "absolute"),
            "volume_set": ("set_property", "volume", round(float(value or 0) * 100)),
            "volume_up": ("add", "volume", 5),
            "volume_down": ("add", "volume", -5),
            "mute": ("set_property", "mute", True),
            "unmute": ("set_property", "mute", False),
        }
        if action == "play" and self.behind:  # somebody wants to see it
            self._rested = True
            await self.background(False)
            return
        if action == "pause":
            self._rested = False  # and stay paused, also in front
        await self.process.command(*commands[action])
        if action == "stop":
            self.behind = self._rested = False
            self.status = "ended"
            self._emit()


def _problem_for(error: Any) -> Problem:
    text = str(error or "").lower()
    if "403" in text or "401" in text:
        return Problem("expired", "The media server refused the stream")
    if "unrecognized" in text or "format" in text or "codec" in text:
        return Problem("unsupported_media", "The TV cannot play this format")
    return Problem("unsupported_media", "The stream could not be loaded")
