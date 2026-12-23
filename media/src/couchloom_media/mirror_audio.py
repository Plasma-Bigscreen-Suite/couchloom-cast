"""The sound half of screen mirroring: the phone's Opus audio on the TV's default output, in step
with the picture.

aiortc decodes to 48 kHz stereo; ``AudioPlayer`` writes it to PulseAudio (PipeWire's server on the
TV) from a thread of its own. The stream follows the TV's default output, volume and mute, also when
the output changes, because the sound server moves it. ``libpulse-simple`` is used through ctypes: it
is there wherever mpv is, natively and in the Flatpak's runtime, and it reports its real latency,
which a ``pacat`` or ``pw-cat`` child would not.

**Buffer.** ``BUFFER`` seconds in the sound server; what waits here is bounded. The phone's sound
clock and the TV's differ by some parts per million, so the buffer would slowly fill or run dry:
``Level`` watches it and makes single packets three samples (0.3%) longer or shorter, which nobody
hears. A backlog after a network pause is skipped, not played late.

**In step.** Sound sets the pace: it cannot be held or skipped without being heard. Both streams'
RTCP sender reports map their timestamps to the phone's clock, so the delay from capture to the
speaker and from capture to the screen can be compared (``LipSync``). The picture is normally
earlier; it is held for at most ``MAX_HOLD``, and never so long that the next picture would be
dropped, so that the sound is no more than ``TOLERANCE`` behind.
Without sound, or before both reports arrived, pictures are never held.
"""

from __future__ import annotations

import ctypes
import logging
import os
import threading
import time
from array import array
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

LOG = logging.getLogger(__name__)

RATE = 48000
CHANNELS = 2
FRAME_BYTES = 2 * CHANNELS  # signed 16-bit
BUFFER = 0.06
MAX_WAITING = 25  # packets of 20 ms kept while the output is slow or away
RETRY = 2.0  # between two tries to open the output


class AudioError(Exception):
    """The sound server cannot be reached, or closed the stream."""


class Output(Protocol):
    def write(self, pcm: bytes) -> None: ...  # blocks while the buffer is full
    def latency(self) -> float: ...  # seconds until what was written last is heard
    def close(self) -> None: ...  # at once: what is buffered is not played


class _SampleSpec(ctypes.Structure):
    _fields_ = (("format", ctypes.c_int), ("rate", ctypes.c_uint32), ("channels", ctypes.c_uint8))


class _BufferAttr(ctypes.Structure):
    _fields_ = tuple((n, ctypes.c_uint32) for n in ("maxlength", "tlength", "prebuf", "minreq", "fragsize"))


def load_pulse() -> Any | None:
    """``libpulse-simple``, or None on a machine without it."""
    try:
        lib = ctypes.CDLL("libpulse-simple.so.0")
    except OSError:
        return None
    lib.pa_simple_new.restype = ctypes.c_void_p
    lib.pa_simple_get_latency.restype = ctypes.c_uint64
    lib.pa_simple_get_latency.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    lib.pa_simple_write.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p]
    lib.pa_simple_flush.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    lib.pa_simple_free.argtypes = [ctypes.c_void_p]
    lib.pa_simple_free.restype = None
    return lib


def pulse_reachable() -> bool:
    """Whether a sound server is there to talk to (checked without connecting)."""
    if os.environ.get("PULSE_SERVER"):
        return True
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    return bool(runtime) and (Path(runtime) / "pulse" / "native").exists()


class PulseOutput:
    """One playback stream on the default output."""

    S16LE = 3
    PLAYBACK = 1
    FAILED = (1 << 64) - 1  # (pa_usec_t) -1

    def __init__(self, lib: Any) -> None:
        self._lib = lib
        spec = _SampleSpec(self.S16LE, RATE, CHANNELS)
        size = int(BUFFER * RATE) * FRAME_BYTES
        keep = 0xFFFFFFFF  # the server's default
        attr = _BufferAttr(keep, size, size, size // 6, keep)
        error = ctypes.c_int(0)
        self._stream = lib.pa_simple_new(
            None,
            b"Couchloom Cast",
            self.PLAYBACK,
            None,
            b"Screen mirroring",
            ctypes.byref(spec),
            None,
            ctypes.byref(attr),
            ctypes.byref(error),
        )
        if not self._stream:
            raise AudioError(f"no sound output (PulseAudio error {error.value})")

    def write(self, pcm: bytes) -> None:
        if self._lib.pa_simple_write(self._stream, pcm, len(pcm), None) < 0:
            raise AudioError("the sound output went away")

    def latency(self) -> float:
        microseconds = self._lib.pa_simple_get_latency(self._stream, None)
        if microseconds == self.FAILED:
            raise AudioError("the sound output went away")
        return microseconds / 1_000_000

    def close(self) -> None:
        self._lib.pa_simple_flush(self._stream, None)
        self._lib.pa_simple_free(self._stream)


def stretch(pcm: bytes, change: int) -> bytes:
    """The same sound in ``change`` more (or fewer) samples, linearly interpolated."""
    source = array("h", pcm)
    count = len(source) // CHANNELS
    if not change or count < 2 or count + change < 2:
        return pcm
    out = array("h")
    step = (count - 1) / (count + change - 1)
    for i in range(count + change):
        at = i * step
        left = min(int(at), count - 2)
        part = at - left
        for channel in range(CHANNELS):
            a = source[left * CHANNELS + channel]
            b = source[(left + 1) * CHANNELS + channel]
            out.append(round(a + (b - a) * part))
    return out.tobytes()


class Level:
    """Keeps what is buffered where it was when the sound started."""

    SETTLE = 50  # packets (one second) that set the reference
    SLACK = 0.010
    SKIP = 0.12  # this much too late: skip instead of catching up inaudibly
    STEP = 3  # samples

    def __init__(self) -> None:
        self.restart()

    def restart(self) -> None:
        self.reference: float | None = None
        self.average: float | None = None
        self._seen = 0

    def correction(self, buffered: float) -> int | None:
        """Samples to add to the next packet (negative: to take away); None: leave it out."""
        self.average = buffered if self.average is None else self.average + 0.05 * (buffered - self.average)
        self._seen += 1
        if self.reference is None:
            if self._seen >= self.SETTLE:
                self.reference = self.average
            return 0
        late = self.average - self.reference
        if buffered - self.reference > self.SKIP:
            self.average = buffered
            return None
        if abs(late) <= self.SLACK:
            return 0
        return -self.STEP if late > 0 else self.STEP


class AudioPlayer:
    """Plays packets of PCM from its own thread; ``push`` and ``close`` never block the event loop
    for longer than ``close_timeout``."""

    close_timeout = 1.0

    def __init__(
        self,
        output: Callable[[], Output],
        *,
        heard: Callable[[int | None, float], None] = lambda timestamp, at: None,
        changed: Callable[[str], None] = lambda state: None,
        retry: float = RETRY,
    ) -> None:
        self._output = output
        self._heard = heard
        self._changed = changed
        self._retry = retry
        self._packets: deque[tuple[bytes, int | None]] = deque()
        self._wake = threading.Condition()
        self._closing = False
        self.state = "off"
        self.skipped = 0
        self.level = Level()
        self._thread = threading.Thread(target=self._run, name="mirror-audio", daemon=True)
        self._thread.start()

    def push(self, pcm: bytes, timestamp: int | None = None) -> None:
        """One packet; ``timestamp`` comes back to ``heard`` with the time its first sample plays."""
        with self._wake:
            if len(self._packets) >= MAX_WAITING:
                self._packets.popleft()
                self.skipped += 1
            self._packets.append((pcm, timestamp))
            self._wake.notify()

    def close(self) -> None:
        """Silence now. A sound server that hangs keeps its (daemon) thread, not the session."""
        with self._wake:
            self._closing = True
            self._packets.clear()
            self._wake.notify()
        self._thread.join(self.close_timeout)

    def _next(self) -> tuple[bytes, int | None, int] | None:
        with self._wake:
            self._wake.wait_for(lambda: self._packets or self._closing)
            if self._closing:
                return None
            return (*self._packets.popleft(), len(self._packets))

    def _set(self, state: str) -> None:
        if state != self.state and not self._closing:
            self.state = state
            self._changed(state)

    def _open(self) -> Output | None:
        try:
            output = self._output()
        except AudioError as error:
            if self.state != "unavailable":
                LOG.info("Mirrored sound cannot be played: %s", error)
            self._set("unavailable")
            return None
        with self._wake:  # what piled up while it opened would only be late
            while len(self._packets) > 1:
                self._packets.popleft()
        self.level.restart()
        return output

    def _run(self) -> None:
        output: Output | None = None
        retry_at = 0.0
        while (packet := self._next()) is not None:
            pcm, timestamp, waiting = packet
            if output is None:
                if time.monotonic() < retry_at:
                    continue
                if (output := self._open()) is None:
                    retry_at = time.monotonic() + self._retry
                    continue
            seconds = len(pcm) / FRAME_BYTES / RATE
            try:
                change = self.level.correction(output.latency() + (waiting + 1) * seconds)
                if change is None:
                    self.skipped += 1
                    continue
                output.write(stretch(pcm, change))
                self._heard(timestamp, time.monotonic() + output.latency() - seconds)
            except AudioError as error:
                LOG.info("Mirrored sound stopped: %s", error)
                output.close()
                output = None
                retry_at = time.monotonic() + self._retry
                self._set("unavailable")
                continue
            self._set("playing")
        if output is not None:
            output.close()


class SenderClock:
    """RTP timestamps of one stream in seconds of the phone's clock, from its RTCP sender reports."""

    def __init__(self, rate: int) -> None:
        self.rate = rate
        self._report: tuple[float, int] | None = None

    def report(self, ntp: int, rtp: int) -> None:
        """A sender report: 64-bit NTP time and the RTP timestamp of the same moment."""
        self._report = (ntp / (1 << 32), rtp)

    def captured(self, timestamp: int | None) -> float | None:
        if self._report is None or timestamp is None:
            return None
        ntp, rtp = self._report
        ahead = (timestamp - rtp + (1 << 31)) % (1 << 32) - (1 << 31)  # timestamps wrap
        return ntp + ahead / self.rate


def _smooth(average: float | None, value: float) -> float:
    return value if average is None or abs(value - average) > 1 else average + 0.1 * (value - average)


class LipSync:
    """How far the sound is behind the picture, and how long to hold pictures for it."""

    TOLERANCE = 0.04  # sound this much later than its picture goes unnoticed
    MAX_HOLD = 0.06
    MAX_PICTURES = 0.9  # one picture waits at a time: holding it for longer would drop the next
    DISPLAY = 0.02  # from handing a picture to the window to seeing it: assumed, about one refresh

    def __init__(self) -> None:
        self.video = SenderClock(90000)
        self.audio = SenderClock(RATE)
        self._picture: float | None = None  # capture to ready to show, on our clock
        self._sound: float | None = None  # capture to heard, on our clock
        self._ready: float | None = None  # when the last picture was
        self._interval = 1 / 30

    def picture_ready(self, timestamp: int | None, at: float) -> None:
        if self._ready is not None and at - self._ready < 0.1:  # a still screen has no rate
            self._interval += 0.1 * (at - self._ready - self._interval)
        self._ready = at
        if (captured := self.video.captured(timestamp)) is not None:
            self._picture = _smooth(self._picture, at - captured)

    def sound_heard(self, timestamp: int | None, at: float) -> None:
        if (captured := self.audio.captured(timestamp)) is not None:
            self._sound = _smooth(self._sound, at - captured)

    def sound_ended(self) -> None:
        self._sound = None

    @property
    def lag(self) -> float | None:
        """Seconds the sound would be behind if no picture were held."""
        if self._sound is None or self._picture is None:
            return None
        return self._sound - self._picture - self.DISPLAY

    @property
    def hold(self) -> float:
        lag = self.lag
        if lag is None:
            return 0.0
        return min(max(lag - self.TOLERANCE, 0.0), self.MAX_HOLD, self.MAX_PICTURES * self._interval)

    @property
    def offset(self) -> float | None:
        """Seconds the sound is behind the picture as shown (negative: ahead)."""
        lag = self.lag
        return None if lag is None else lag - self.hold
