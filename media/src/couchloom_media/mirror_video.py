"""The picture half of screen mirroring: the newest decoded frame, and the window that shows it.

Receiving never waits for showing. Decoded frames go into a ``LatestFrame`` slot that holds one; a
newer frame replaces one not shown yet, so a slow or stalled window costs pictures, never delay or
memory. Compressed frames are never dropped: the decoder needs all of them. With sound, a picture first
waits in ``PictureQueue`` until it is time for it.

``MpvWindow`` is one mpv for the whole session, fed over a pipe with ``pgmyuv`` images: raw planar
YUV behind a tiny header that carries each picture's own size, so turning the phone or a sender that
adapts its size changes the picture inside the same window. Converting, copying and writing happen
in the window's own thread, not on the event loop.

A landscape picture that is wider than the screen fills it: its sides are left out of the image, and mpv
fits what is left (``sides``). The black beside a film goes first, else the same on both (``Placement``:
players that keep clear of the phone's camera do not put a film in the middle). Because the cut is part
of each picture, turning the phone or changing the setting never shows a picture with the cut of another,
as changing mpv's ``panscan`` from outside would. mpv says what shape the screen has, over a private
socket pair.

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
import json
import os
import socket
import subprocess
import time
from collections import deque
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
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
    # the seam with the TV app: a black window with all it is given (``sides``), no text, no keys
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
DISPLAY = ("display-width", "display-height")  # mpv's properties
FOCUS = "focused"  # and another: whether the window has the keyboard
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

    # Optional: ``prepare(like)`` gets it ready for a picture like this one. ``opened`` says since when
    # (``time.monotonic()``) it is there, ``had`` whether it ever had the keyboard, ``lost`` since when it
    # has not had it any more. ``told(focused, again)`` is called when it gets the keyboard or loses it.


TELEVISION = 16 / 9  # the shape of the screen until mpv has said it


def sides(width: int, height: int, screen: float) -> int:
    """How many columns to leave out on each side so that a landscape picture fills a screen of this
    shape (width / height): an even number, as two columns share their colour. ``Placement`` may take
    more of them from one side.

    0 for a picture that is not wider than the screen, so nothing is ever cut at the top and bottom,
    and on a screen that is not wider than tall, where little of the picture would be left."""
    if screen <= 1 or width <= height * screen:
        return 0
    return 2 * round((width - height * screen) / 4)


def _rows(plane: Any, width: int, height: int, left: int = 0) -> list[memoryview]:
    data, stride = memoryview(plane), plane.line_size
    if stride == width:
        return [data[: width * height]]
    return [data[row * stride + left : row * stride + left + width] for row in range(height)]


ROWS = 24  # looked at in a picture, spread over its height
BLACK = 28  # luma: video's black is 16, and at 300 kbit/s the codecs leave bars up to 10 above it
LIT = 40  # what ends a bar: not a dark part of the film
RUN = 3  # columns in a row, so that a speck is nothing
NOT_BLACK = bytes(int(shade > BLACK) for shade in range(256))
IS_LIT = bytes(int(shade >= LIT) for shade in range(256))


@dataclass(frozen=True, slots=True)
class Edges:
    """Black columns at the sides of a picture. ``left`` and ``right``: up to a straight, sharp edge, 0
    without a bar, None when that cannot be told. ``black_left`` and ``black_right``: in every row."""

    left: int | None
    right: int | None
    black_left: int
    black_right: int


def slack(width: int) -> int:
    """How far apart, in columns, two places of the same edge may be: 8 of 1280."""
    return max(4, width // 160)


def edges(frame: Any) -> Edges:
    """Looks at ``ROWS`` rows of a yuv420p picture, three tenths of the width from each side.

    A bar ends in the same column in at least half of the rows, from black to light within a few columns.
    That is a film's edge. The dark parts of a scene end unevenly or softly, or reach further."""
    width, near = frame.width, slack(frame.width)
    reach = width * 3 // 10
    plane = frame.planes[0]
    luma, run = memoryview(plane), b"\1" * RUN
    found: tuple[list[int], list[int]] = ([], [])
    black = [reach, reach]
    for n in range(ROWS):
        start = (2 * n + 1) * frame.height // (2 * ROWS) * plane.line_size
        left = bytes(luma[start : start + reach])
        right = bytes(luma[start + width - reach : start + width])[::-1]
        for side, row in enumerate((left, right)):
            first = row.translate(NOT_BLACK).find(run)
            if first < 0:
                continue
            black[side] = min(black[side], first)
            lit = row.translate(IS_LIT).find(run)
            if 0 <= lit - first <= near:
                found[side].append(first)
    left_edge, right_edge = (_agreed(sorted(places), near) for places in found)
    return Edges(left_edge, right_edge, *black)


def _agreed(places: list[int], near: int) -> int | None:
    """The place at least half of the rows agree on; a few columns of black are no bar."""
    half = ROWS // 2
    for low, high in zip(places, places[half - 1 :], strict=False):
        if high - low <= near:
            place = places[places.index(low) + half // 2]
            return place if place > near else 0
    return None


class Placement:
    """Where in a picture the cut goes: how many of the columns to leave out are left out on the left.

    In the middle, unless there are black bars: then what is not black is in the middle of the screen, so
    the cut takes the black first, and content only when no black is left. It moves in one step, and only
    for a reason that has been there for a while: a move is seen, and a dark scene is no bar."""

    EVERY = 0.2  # seconds between two looks
    LOOKS = 4  # that agree, at least: a still screen comes once a second
    STEADY = 2.0  # seconds a new place must be right for: longer than most shots' cuts and flashes
    # For what a dark scene can look like (more black beside bars that are known), and for content
    # beside a film that tells no place of its own, like a player's buttons.
    DOUBTFUL = 10.0

    def __init__(self) -> None:
        self._shape: tuple[int, int, int] | None = None
        self._start((0, 0, 0))

    def _start(self, shape: tuple[int, int, int]) -> None:
        self._shape, self._place = shape, shape[2]
        self._bars = (0, 0)
        self._looked = float("-inf")
        self._next: int | None = None  # the place that may be right now
        self._since, self._agree = 0.0, 0

    def left(self, frame: Any, cut: int, now: float) -> int:
        """For a yuv420p picture of which ``2 * cut`` columns are to go. Another size starts anew."""
        shape = (frame.width, frame.height, cut)
        if shape != self._shape:
            self._start(shape)
        if cut and now - self._looked >= self.EVERY:
            self._looked = now
            self.look(frame, cut, now)
        return self._place

    def look(self, frame: Any, cut: int, now: float) -> None:
        seen, near = edges(frame), slack(frame.width)
        known = self._bars
        if seen.left is not None and seen.right is not None:
            bars = (seen.left, seen.right)
            place = min(max(2 * round((2 * cut + bars[0] - bars[1]) / 4), 0), 2 * cut)
            wider = any(known) and bars[0] >= known[0] - near and bars[1] >= known[1] - near
            wait = self.DOUBTFUL if wider else self.STEADY
        elif seen.black_left < known[0] - near or seen.black_right < known[1] - near:
            bars, place, wait = (0, 0), cut, self.DOUBTFUL
        else:
            self._next = None  # too dark to tell
            return
        if abs(place - self._place) <= near // 2:
            self._next = None
            if seen.left is not None and seen.right is not None:
                self._bars = bars
            return
        if self._next is None or abs(place - self._next) > near // 2:
            self._next, self._since, self._agree = place, now, 0
        self._agree += 1
        if self._agree >= self.LOOKS and now - self._since >= wait:
            self._place, self._bars, self._next = place, bars, None


def _even(frame: Any) -> Any:
    width, height = frame.width & ~1, frame.height & ~1
    if frame.format.name != "yuv420p" or (width, height) != (frame.width, frame.height):
        return frame.reformat(width=width, height=height, format="yuv420p")
    return frame


def pgmyuv(frame: Any, left: int = 0, right: int = 0) -> bytes:
    """One frame as a ``pgmyuv`` image: the Y rows, then rows of half a U and half a V line. ``left`` and
    ``right``, even numbers, are how many columns to leave out there.

    The header is padded with a comment to whole ``BLOCK``s, or the end of a picture would wait in
    FFmpeg's reader for the start of the next one."""
    frame = _even(frame)
    width, height = frame.width - left - right, frame.height
    y, u, v = frame.planes
    half = [
        memoryview(plane)[row * plane.line_size + left // 2 : row * plane.line_size + (left + width) // 2]
        for row in range(height // 2)
        for plane in (u, v)
    ]
    size = f"{width} {height * 3 // 2}\n255\n".encode()
    # "P5\n#" and the comment's own "\n" are 5 bytes
    padding = -(5 + len(size) + width * height * 3 // 2) % BLOCK
    return b"".join([b"P5\n#", b"." * padding, b"\n", size, *_rows(y, width, height, left), *half])


BT709 = 1  # AVCOL_SPC_BT709


class MpvWindow:
    """One mpv, started once. ``show`` blocks for as long as mpv does not read. ``fill`` is asked for
    every picture: whether a landscape one fills the screen (``sides``)."""

    quit_timeout = 0.5  # after SIGTERM, before the child is killed

    def __init__(
        self,
        binary: str,
        *,
        env: Mapping[str, str] | None = None,
        extra_args: tuple[str, ...] = (),
        fill: Callable[[], bool] = lambda: False,
    ) -> None:
        self.binary = binary
        self.fill = fill
        self.extra_args = extra_args
        self.env = {k: os.environ[k] for k in (*ENV_KEEP, "HOME") if k in os.environ} | dict(env or {})
        self.proc: subprocess.Popen | None = None
        self._pipe: int | None = None
        self._control: socket.socket | None = None  # mpv's JSON IPC
        self._said = b""  # the start of a line that is still coming
        self.had = False  # the keyboard, at some time
        self.opened: float | None = None  # since when there is a window
        self.told: Callable[[bool, bool], None] = lambda _focused, _again: None
        self._display: dict[str, Any] = {}
        self.lost: float | None = None  # since when the window has not had the keyboard that it once had
        self._loop: asyncio.AbstractEventLoop | None = None
        self._placement = Placement()
        self._thread = ThreadPoolExecutor(1, thread_name_prefix="mirror-window")
        self._writing: asyncio.Future | None = None

    def _start(self, matrix: str) -> None:
        reader, writer = os.pipe()
        self._control, theirs = socket.socketpair()
        self._control.setblocking(False)
        # The screen's own pixels, whatever the desktop's scale; changes are announced as well.
        for n, name in enumerate((*DISPLAY, FOCUS), start=1):
            self._control.send(json.dumps({"command": ["observe_property", n, name]}).encode() + b"\n")
        control = f"--input-ipc-client=fd://{theirs.fileno()}"
        try:
            self.proc = subprocess.Popen(
                # untagged raw pictures: mpv would guess the colour matrix from the size
                [
                    self.binary,
                    *MPV_ARGS,
                    f"--vf=format:colormatrix={matrix}",
                    control,
                    *self.extra_args,
                    "-",
                ],
                stdin=reader,
                pass_fds=(theirs.fileno(),),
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
            theirs.close()
        self._pipe = writer
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._listen)

    def _listen(self) -> None:
        """In the loop: mpv's news is read as it comes, so that ``lost`` is right to the moment."""
        if self._loop is not None and self._control is not None:  # else closed already
            self._loop.add_reader(self._control, self._hear)

    def _hear(self) -> None:
        assert self._control is not None and self._loop is not None
        try:
            news = self._control.recv(65536)
        except BlockingIOError:
            return
        except OSError:
            news = b""
        if not news:  # mpv is gone: the pipe says so too
            self._loop.remove_reader(self._control)
            return
        *whole, self._said = (self._said + news).split(b"\n")
        for line in whole:
            with contextlib.suppress(ValueError, AttributeError):
                message = json.loads(line)
                name, data = message.get("name"), message.get("data")
                if name in DISPLAY:
                    self._display[name] = data
                    if data and self.opened is None:
                        self.opened = time.monotonic()
                elif name == FOCUS and data is True:
                    again, self.lost, self.had = self.lost is not None, None, True
                    self.told(True, again)
                elif name == FOCUS and self.had and self.lost is None:
                    self.lost = time.monotonic()
                    self.told(False, False)

    def _screen(self) -> float:
        """The shape of the screen the window is on, from what mpv has said about it so far."""
        width, height = (self._display.get(name) for name in DISPLAY)
        return width / height if width and height else TELEVISION

    def _write(self, frame: Any) -> None:
        """In the window's thread. A picture is written whole or the window is given up."""
        self._open(frame)
        screen = self._screen()
        frame = _even(frame)
        cut = sides(frame.width, frame.height, screen) if self.fill() else 0
        left = self._placement.left(frame, cut, time.monotonic())
        image = memoryview(pgmyuv(frame, left, 2 * cut - left))
        assert self._pipe is not None
        try:
            while image:
                image = image[os.write(self._pipe, image) :]
        except OSError as error:
            raise WindowError("mpv stopped") from error

    def _open(self, frame: Any) -> None:
        if self.proc is None:
            self._start("bt.709" if getattr(frame, "colorspace", None) == BT709 else "bt.601")

    def prepare(self, like: Any) -> None:
        """Starts mpv before the first picture, which will be one like this. Its window opens with it."""
        self._run(self._open, like)

    async def show(self, frame: Any) -> None:
        # Shielded: canceling the caller must not leave a thread nobody waits for.
        await asyncio.shield(self._run(self._write, frame))

    def _run(self, work: Callable[[Any], None], frame: Any) -> asyncio.Future:
        self._loop = asyncio.get_running_loop()
        self._writing = self._loop.run_in_executor(self._thread, work, frame)
        # Closing breaks a picture that is being written. With its caller canceled, and ``close`` perhaps
        # too, nobody would ask how it went, and asyncio would log that as an error.
        self._writing.add_done_callback(lambda writing: writing.cancelled() or writing.exception())
        return self._writing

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
        if self._control is not None:
            if self._loop is not None:
                self._loop.remove_reader(self._control)
            self._control.close()
            self._control = None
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
