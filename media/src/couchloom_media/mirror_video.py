"""The picture half of screen mirroring: the newest decoded frame, and the window that shows it.

Receiving never waits for showing. Decoded frames go into a ``LatestFrame`` slot that holds one; a
newer frame replaces one not shown yet, so a slow or stalled window costs pictures, never delay or
memory. Compressed frames are never dropped: the decoder needs all of them. With sound, a picture first
waits in ``PictureQueue`` until it is time for it.

``MpvWindow`` is one mpv for the whole session, fed over a pipe with ``pgmyuv`` images: raw planar
YUV behind a tiny header that carries each picture's own size, so turning the phone or a sender that
adapts its size changes the picture inside the same window. Converting, copying and writing happen
in the window's own thread, not on the event loop.

Measured on the television with mpv 0.37 (the README has the numbers): the Y4M pipe used before
declared 30 frames per second, and mpv pauses on an underrun until a second of *stream* time is
queued, which is 30 frames: at the 5.9 pictures per second a real session had, the window stood
still for 5.2 s, showed 34 pictures at once and stood still again. ``--cache-pause=no`` never pauses
for that, ``--demuxer-readahead-secs=0`` never queues ahead, ``--untimed`` shows a picture when it
comes whatever time it carries, and the decoder options below leave nothing else to wait for.
(``--profile=low-latency`` is not used: it makes mpv 0.37 refuse this stream.)
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
import time
from collections import deque
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Protocol

from .mpv import ENV_KEEP

WINDOW_TITLE = "Couchloom Cast screen mirroring"
WINDOW_APP_ID = "io.github.plasmabigscreensuite.CouchloomCast.mirror"

MPV_ARGS = (
    "--no-config",
    "--terminal=no",
    "--msg-level=all=error",
    "--ytdl=no",
    "--load-scripts=no",
    # the seam with the TV app: a black window with the whole picture, no text, no keys
    "--fs",
    "--keepaspect=yes",
    "--panscan=0",
    "--osc=no",
    "--osd-level=0",
    "--input-default-bindings=no",
    "--input-vo-keyboard=no",
    "--input-cursor=no",
    "--cursor-autohide=always",
    f"--title={WINDOW_TITLE}",
    f"--wayland-app-id={WINDOW_APP_ID}",
    f"--x11-name={WINDOW_APP_ID}",
    # a phone that shows a still screen sends nothing for minutes: the TV must not dim meanwhile
    "--stop-screensaver=always",
    # every picture at once, none kept back
    "--no-audio",
    "--untimed",
    "--cache=no",
    "--cache-pause=no",
    "--demuxer-readahead-secs=0",
    "--stream-buffer-size=4k",
    "--demuxer-lavf-format=pgmyuv_pipe",
    "--demuxer-lavf-probesize=32",
    "--demuxer-lavf-analyzeduration=0",
    "--vd-queue-enable=no",
    "--vd-lavc-threads=1",
    "--video-latency-hacks=yes",
    "--hwdec=no",
)
BLOCK = 4096  # FFmpeg reads the pipe in blocks of this size and waits for a whole one


class LatestFrame:
    """At most one decoded frame waiting to be shown; the newest wins."""

    def __init__(self) -> None:
        self._frame: Any = None
        self._ready = asyncio.Event()
        self.dropped = 0

    @property
    def pending(self) -> int:
        return int(self._frame is not None)

    def put(self, frame: Any) -> None:
        if self._frame is not None:
            self.dropped += 1
        self._frame = frame
        self._ready.set()

    async def get(self) -> Any:
        await self._ready.wait()
        frame, self._frame = self._frame, None
        self._ready.clear()
        return frame


class PictureQueue:
    """Pictures that wait until their sound is heard (``LipSync`` says when), in front of ``LatestFrame``.

    Only what is not due yet waits here: a picture that is goes on at once, and if the window is slow the
    newest of them wins, as without this queue. It never holds more than ``LONGEST``."""

    LONGEST = 10  # 0.15 s at 60 a second; 4 or 5 at 30

    def __init__(self, slot: LatestFrame) -> None:
        self._slot = slot
        self._pictures: deque[tuple[Any, float, float]] = deque()  # each with when it came and is due
        self._filled = asyncio.Event()
        self.waited = 0.0  # seconds, on average, lately

    def __len__(self) -> int:
        return len(self._pictures)

    def put(self, frame: Any, came: float, due: float) -> None:
        if not self._pictures and due <= came:
            self._pass(frame, 0.0)
            return
        if len(self._pictures) == self.LONGEST:
            self._next(came)
        self._pictures.append((frame, came, due))
        self._filled.set()

    def _next(self, now: float) -> None:
        frame, came, _due = self._pictures.popleft()
        self._pass(frame, now - came)

    def _pass(self, frame: Any, waited: float) -> None:
        self.waited += 0.1 * (waited - self.waited)
        self._slot.put(frame)

    async def run(self) -> None:
        while True:
            await self._filled.wait()
            now = time.monotonic()
            while self._pictures and self._pictures[0][2] <= now:
                self._next(now)
            if self._pictures:
                await asyncio.sleep(self._pictures[0][2] - now)
            else:
                self._filled.clear()


class WindowError(Exception):
    """The window is gone: it could not start, or stopped taking pictures."""


class Window(Protocol):
    async def show(self, frame: Any) -> None: ...  # returns once the window took the whole picture
    async def close(self) -> None: ...  # at once, also while ``show`` is blocked


def _rows(plane: Any, width: int, height: int) -> list[memoryview]:
    data, stride = memoryview(plane), plane.line_size
    if stride == width:
        return [data[: width * height]]
    return [data[row * stride : row * stride + width] for row in range(height)]


def pgmyuv(frame: Any) -> bytes:
    """One frame as a ``pgmyuv`` image: the Y rows, then rows of half a U and half a V line.

    The header is padded with a comment to whole ``BLOCK``s, or the end of a picture would wait in
    FFmpeg's reader for the start of the next one."""
    width, height = frame.width & ~1, frame.height & ~1
    if frame.format.name != "yuv420p" or (width, height) != (frame.width, frame.height):
        frame = frame.reformat(width=width, height=height, format="yuv420p")
    y, u, v = frame.planes
    half = [
        memoryview(plane)[row * plane.line_size : row * plane.line_size + width // 2]
        for row in range(height // 2)
        for plane in (u, v)
    ]
    size = f"{width} {height * 3 // 2}\n255\n".encode()
    # "P5\n#" and the comment's own "\n" are 5 bytes
    padding = -(5 + len(size) + width * height * 3 // 2) % BLOCK
    return b"".join([b"P5\n#", b"." * padding, b"\n", size, *_rows(y, width, height), *half])


BT709 = 1  # AVCOL_SPC_BT709


class MpvWindow:
    """One mpv, started once. ``show`` blocks for as long as mpv does not read."""

    quit_timeout = 0.5  # after SIGTERM, before the child is killed

    def __init__(
        self, binary: str, *, env: Mapping[str, str] | None = None, extra_args: tuple[str, ...] = ()
    ) -> None:
        self.binary = binary
        self.extra_args = extra_args
        self.env = {k: os.environ[k] for k in (*ENV_KEEP, "HOME") if k in os.environ} | dict(env or {})
        self.proc: subprocess.Popen | None = None
        self._pipe: int | None = None
        self._thread = ThreadPoolExecutor(1, thread_name_prefix="mirror-window")
        self._writing: asyncio.Future | None = None

    def _start(self, matrix: str) -> None:
        reader, writer = os.pipe()
        try:
            self.proc = subprocess.Popen(
                # untagged raw pictures: mpv would guess the colour matrix from the size
                [self.binary, *MPV_ARGS, f"--vf=format:colormatrix={matrix}", *self.extra_args, "-"],
                stdin=reader,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=self.env,
                start_new_session=True,
            )
        except OSError as error:
            os.close(writer)
            raise WindowError(f"mpv did not start ({type(error).__name__})") from error
        finally:
            os.close(reader)
        self._pipe = writer

    def _write(self, frame: Any) -> None:
        """In the window's thread. A picture is written whole or the window is given up."""
        image = memoryview(pgmyuv(frame))
        if self.proc is None:
            self._start("bt.709" if getattr(frame, "colorspace", None) == BT709 else "bt.601")
        assert self._pipe is not None
        try:
            while image:
                image = image[os.write(self._pipe, image) :]
        except OSError as error:
            raise WindowError("mpv stopped") from error

    async def show(self, frame: Any) -> None:
        self._writing = asyncio.get_running_loop().run_in_executor(self._thread, self._write, frame)
        # Closing breaks a picture that is being written. With its caller canceled, and ``close`` perhaps
        # too, nobody would ask how it went, and asyncio would log that as an error.
        self._writing.add_done_callback(lambda writing: writing.cancelled() or writing.exception())
        # Shielded: canceling the caller must not leave a thread nobody waits for.
        await asyncio.shield(self._writing)

    async def close(self) -> None:
        """Ends mpv at once; a write that is blocked on it fails and returns."""
        await asyncio.to_thread(self._end)
        if self._writing is not None:
            with contextlib.suppress(Exception):
                await self._writing
        await asyncio.to_thread(self._end)  # a start that was under way
        if self._pipe is not None:
            os.close(self._pipe)
            self._pipe = None
        self._thread.shutdown(wait=False)

    def _end(self) -> None:
        if self.proc is None:
            return
        self.proc.terminate()
        try:
            self.proc.wait(self.quit_timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
