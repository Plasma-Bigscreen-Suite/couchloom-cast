"""The sound half of screen mirroring: the phone's Opus audio on the TV's default output, in step
with the picture.

aiortc decodes to 48 kHz stereo; ``AudioPlayer`` writes it to PulseAudio (PipeWire's server on the
TV) from a thread of its own. The stream follows the TV's default output, volume and mute, also when
the output changes, because the sound server moves it. ``libpulse-simple`` is used through ctypes: it
is there wherever mpv is, natively and in the Flatpak's runtime, and it reports its real latency,
which a ``pacat`` or ``pw-cat`` child would not.

**Buffer.** Everything that arrives goes to the sound server at once, which plays on while this
process or the network is late; what waits here is bounded. How much must be there depends on the
network: ``Level`` starts with ``START`` seconds and then looks at what the latest packet of the last
quarter of a minute still found, and keeps that at ``SPARE``. A phone that starts late, or slows down, changes
that by 60 ms in a few seconds: whole periods of the sound are then taken out or repeated where it
matches itself (``splice``), up to 10 ms at a time, which keeps the pitch. What is left is the drift
between the phone's sound clock and the TV's: a rate, at most 0.04%, that changes slowly, as a sample
more or less in evenly spread packets. Silence is only added where the sound did run out; a backlog
after a long pause of the network is cut out once, not played late.

What tells that the sound ran out is the *playout offset*: now + latency - what was written. It stands
still while the sound plays, whatever the buffer does, and steps by the length of a gap. A latency and
a time that do not belong together (the process stood still between reading them) look the same, so
``AudioPlayer`` never uses such a pair.

**In step.** Sound sets the pace: it cannot be held or skipped without being heard. Both streams'
RTCP sender reports map their timestamps to the phone's clock, so the delay from capture to the
speaker and from capture to the screen can be compared (``LipSync``). The picture is normally
earlier; it is held for at most ``MAX_HOLD``, and never so long that the next picture would be
dropped (27 ms at 30 a second), to bring the sound to ``TOLERANCE`` behind. So this evens out little:
sound that waits longer in its buffer than that stays behind, by the time stamps. Holding pictures until
they match the stamps would delay all of them, and put a Pixel 10's sound ahead of its picture: what it
sends has the sound some 55 ms earlier than its stamps say (flash and beep, 2026-12-23).
Without sound, or before both reports arrived, pictures are never held.

**Measured.** ``LipSync.offset`` compares when the sound left the sound server's output with when the
window took the picture, each since the phone's time stamp on it: neither the panel nor the speaker is
in it, nor what the phone did before it stamped them. Nor can it know that a sender says "captured now"
of a packet of sound when its last sample is there, not its first, as libwebrtc does when its audio
source gives no time: then the figure is 20 ms, one packet, too low. ``SoundDelay`` is the time from a
packet's arrival to the same moment at the output.
"""

from __future__ import annotations

import ctypes
import logging
import math
import os
import threading
import time
from array import array
from collections import deque
from collections.abc import Callable
from functools import lru_cache
from operator import mul
from pathlib import Path
from typing import Any, Protocol

LOG = logging.getLogger(__name__)

RATE = 48000
CHANNELS = 2
FRAME_BYTES = 2 * CHANNELS  # signed 16-bit
CAPACITY = 0.25  # seconds the sound server takes; ``Level`` decides how much of it is used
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
        size = int(CAPACITY * RATE) * FRAME_BYTES
        request = RATE // 100 * FRAME_BYTES
        keep = 0xFFFFFFFF  # the server's default
        attr = _BufferAttr(keep, size, request, request, keep)  # plays as soon as there is anything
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


@lru_cache(maxsize=8)
def _between(count: int, change: int) -> list[tuple[int, int, int, int, float, float, float, float]]:
    """For each sample of ``count + change``: the four samples around its place, and their weights
    (Catmull-Rom: straight lines would dull the treble)."""
    step, table = (count - 1) / (count + change - 1), []
    for i in range(count + change):
        left = min(int(i * step), count - 2)
        x = i * step - left
        table.append(
            (
                max(left - 1, 0),
                left,
                left + 1,
                min(left + 2, count - 1),
                x * (x * (2 - x) - 1) / 2,
                (x * x * (3 * x - 5) + 2) / 2,
                x * (x * (4 - 3 * x) + 1) / 2,
                x * x * (x - 1) / 2,
            )
        )
    return table


def stretch(pcm: bytes, change: int) -> bytes:
    """The same sound in ``change`` more (or fewer) samples."""
    source = array("h", pcm)
    count = len(source) // CHANNELS
    if not change or count < 2 or count + change < 2:
        return pcm
    table = _between(count, change)
    out = array("h", bytes((count + change) * FRAME_BYTES))
    for channel in range(CHANNELS):
        one = source[channel::CHANNELS]
        out[channel::CHANNELS] = array(
            "h",
            [
                max(-32768, min(32767, round(one[a] * p + one[b] * q + one[c] * r + one[d] * s)))
                for a, b, c, d, p, q, r, s in table
            ],
        )
    return out.tobytes()


def splice(pcm: bytes, longer: bool, least: float) -> bytes:
    """The same sound without some of its periods, or with some repeated: up to 10 ms, faded over where it
    matches itself best. Unchanged when no match reaches ``least`` (1: exact). The ends stay as they are."""
    source = array("h", pcm)
    if len(source) != CHANNELS * 960:
        return pcm
    mono = [a + b for a, b in zip(source[::2], source[1::2], strict=True)]

    def match(lag: int, step: int) -> float:
        one = mono[_AT : _AT + _FADE : step]
        two = mono[_AT + lag : _AT + lag + _FADE : step]
        energy = sum(map(mul, one, one)) * sum(map(mul, two, two))
        return sum(map(mul, one, two)) / math.sqrt(energy) if energy else 0.0

    lag = _LAGS[-1]
    if max(map(abs, mono)) > _QUIET:  # in silence any place will do
        near = max(_LAGS, key=lambda lag: match(lag, 6))
        lag = max(range(max(near - 5, _LAGS[0]), min(near + 5, _LAGS[-1]) + 1), key=lambda lag: match(lag, 2))
        if match(lag, 1) < least:
            return pcm
    before, after = (_AT + lag, _AT) if longer else (_AT, _AT + lag)
    out = source[: before * CHANNELS]
    for i in range(_FADE):
        part = (i + 0.5) / _FADE
        for channel in range(CHANNELS):
            a, b = source[(before + i) * CHANNELS + channel], source[(after + i) * CHANNELS + channel]
            out.append(round(a + (b - a) * part))
    return (out + source[(after + _FADE) * CHANNELS :]).tobytes()


_AT, _FADE = 60, 360  # where in the packet, and over how many samples
_LAGS = range(120, 481, 6)  # periods from 2.5 to 10 ms
_QUIET = 60  # of 65536, both channels together


class Level:
    """How much sound to keep in the sound server: enough for the latest packet of this network, and
    no more. See the module's text."""

    START = 0.1  # silence before the first packet
    SPARE = 0.04  # what the latest packet should still find: the server takes up to 21 ms at a time
    REFILL = 0.02  # silence added where the sound ran out: this network needs more
    EXCESS = 0.2  # this much too much for a second is a backlog, not jitter: cut to ``KEEP``
    KEEP = 0.06
    SETTLE = 1.0  # seconds that show how much of the latency is the device's own
    WINDOW = 15  # seconds the latest packet is looked for in
    FIRST = 10.0  # at first, and after a gap, only the last ``SOON``: what came late then says little
    SOON = 3
    SHORT = 0.015  # this much too little is made up at once, by repeating periods
    LONG = 0.02  # and this much too much taken out
    FULL = 0.2  # with this much in the server nothing is repeated: it takes 0.25
    SWING = 0.2  # more to spare on a restless network: this part of what the fill swings by
    MOST = 0.03  # and at most so much
    REST = 5  # packets between two splices: at most a tenth faster or slower
    JUMP = 0.01  # the playout offset is this far from where it was: the sound ran out, or moved
    BLOCK = 0.025  # with less than this the server may already play silence
    SURE = 3  # packets in a row that say the sound moved to another output
    LIMIT = 0.0004  # the most the rate is changed: 0.7 cents
    FAR = 0.06  # this much too much is brought down at ``FAST``: 1.7 cents
    FAST = 0.001
    PULL = 40.0  # seconds a deviation is corrected in, where ``LIMIT`` allows it
    SLEW = 2e-6  # the most the rate changes per packet: from none to ``LIMIT`` in four seconds

    def __init__(self) -> None:
        self.gaps = 0  # how often the sound ran out, on every output of the session
        self.restart()

    def restart(self) -> None:
        self.floor: float | None = None  # latency that is not ours: the device's own
        self._start: float | None = None  # when the first sample would play on a device without latency
        self._fresh = 0.0  # when the sound last started, or started again after a gap
        self._written = 0.0
        self._offset = 0.0  # now + latency - written: stands still while the sound plays
        self._waking: tuple[float, float] | None = None  # the last time and offset, until it plays
        self._early: list[float] = []
        self._odd = 0
        self._moved = 0.0  # what the corrections added since the start
        # the least and the most a packet found, per second, less ``_moved`` of then
        self._lows: deque[tuple[int, float, float]] = deque()
        self._rate = 0.0
        self._due = 0.0  # the part of a sample the rate asks for and no packet had yet
        self._cut = 0
        self._fill = 0.0  # what the packet planned last still found
        self._rest = 0
        self.splice = 0  # what the packet planned last should be: 1 longer, -1 shorter by some periods
        self.match = 1.0  # and how well they must match

    def plan(
        self, latency: float | None, waiting: float, now: float, seconds: float
    ) -> tuple[float, int] | None:
        """Before a packet of ``seconds`` is written, with ``waiting`` seconds more behind it: the
        seconds of silence to put before it and the samples to add to it (negative: to take away).
        ``latency`` is None when it could not be read at ``now``. None: leave the packet out.
        ``splice`` says whether to try that too; ``spliced`` is told what came of it."""
        self.splice = 0
        if self._start is None:
            self._start = self._fresh = now
            self._waking = (now, now)
            return self._write(seconds, self.START, 0)
        offset = None if latency is None else now + latency - self._written
        if self.floor is None:
            return self._write(seconds, self._settle(offset, now), 0)
        silence = 0.0 if offset is None else self._follow(offset, now)
        self._fill = self._offset + self._written - now - self.floor
        self._note(self._fill, now)
        if self._too_much(waiting, seconds):
            self._lows.clear()  # it was behind the pause, not in the buffer
            self._fresh = now
            return None
        self._splices()
        return self._write(seconds, silence, self._correction(waiting, seconds))

    def spliced(self, samples: int) -> None:
        self._written += samples / RATE
        self._moved += samples / RATE
        self._rest = self.REST

    def _write(self, seconds: float, silence: float, change: int) -> tuple[float, int]:
        self._written += seconds + silence + change / RATE
        self._moved += silence + change / RATE
        return silence, change

    def _settle(self, offset: float | None, now: float) -> float:
        """The first second: by the clock, until the device's own latency is known."""
        assert self._start is not None
        silence = 0.0
        if now - self._start >= self._written:  # nothing left
            self._start = now - self._written
            self._early.clear()
            silence = self.REFILL
        elif offset is not None:
            if self._waking is not None:
                before, was = self._waking
                asleep = abs((offset - was) - (now - before)) < 0.1 * (now - before)
                self._start += now - before if asleep else 0.0  # the output has not started to play
                self._waking = (now, offset) if asleep or not self._early else None
            self._early.append(offset)
            if self._written >= self.START + self.SETTLE:
                self._offset = sorted(self._early)[len(self._early) // 2]
                self.floor = max(self._offset - self._start, 0.0)
        return silence

    def _follow(self, offset: float, now: float) -> float:
        """Keep up with the playout offset. The silence to add when it says that the sound ran out."""
        assert self.floor is not None
        step = offset - self._offset
        if abs(step) <= self.JUMP:
            self._odd = 0
            self._offset += step / 10  # what the server says swings by some milliseconds
            return 0.0
        if step > 0 and self._offset + self._written - now - self.floor < self.BLOCK:
            self._odd = 0
            self._offset = offset
            self.gaps += 1
            self._lows.clear()
            self._fresh = now
            return self.REFILL
        self._odd += 1
        if self._odd == self.SURE:  # another output, with another latency
            self._odd = 0
            self._offset = offset
            self.floor = max(self.floor + step, 0.0)
        return 0.0

    def _note(self, fill: float, now: float) -> None:
        second, low = int(now), fill - self._moved
        high = low
        if self._lows and self._lows[-1][0] == second:
            _second, lowest, highest = self._lows.pop()
            low, high = min(low, lowest), max(high, highest)
        self._lows.append((second, low, high))
        window = self.SOON if now - self._fresh < self.FIRST else self.WINDOW
        while self._lows[0][0] < second - window:
            self._lows.popleft()

    def _low(self, seconds: int) -> float:
        """The least a packet found in the last seconds, as it would be after the corrections since."""
        return (
            min(low for second, low, _high in self._lows if second >= self._lows[-1][0] - seconds)
            + self._moved
        )

    def _too_much(self, waiting: float, seconds: float) -> bool:
        if not self._cut and len(self._lows) > 1:
            over = self._over(1)
            if over > self.EXCESS:
                self._cut = int((over + waiting - self.KEEP) / seconds)
        if not self._cut:
            return False
        self._cut -= 1
        return True

    def _over(self, seconds: int) -> float:
        """How much more than wanted the latest packet of the last seconds found."""
        high = max(high for _second, _low, high in self._lows) + self._moved
        swing = high - self._low(self.WINDOW)
        return self._low(seconds) - self.SPARE - min(self.SWING * swing, self.MOST)

    def _splices(self) -> None:
        over = self._over(self.WINDOW)
        if self._rest:
            self._rest -= 1
        elif over < -self.SHORT and self._fill < self.FULL:
            self.splice, self.match = 1, -1.0  # any is better than a gap
        elif over > self.LONG and len(self._lows) > self.SOON:
            self.splice, self.match = -1, 0.0 if over > self.FAR else 0.85

    def _correction(self, waiting: float, seconds: float) -> int:
        over = self._over(self.WINDOW)
        rate = max(-self.LIMIT, min(self.LIMIT, -over / self.PULL))
        if over > self.FAR:
            rate = -self.FAST
        if waiting:  # the server is full, or this process was held up: longer would only be later
            rate = min(rate, 0.0)
        self._rate += max(-self.SLEW, min(self.SLEW, rate - self._rate))
        self._due += self._rate * seconds * RATE
        change = int(self._due)
        self._due -= change
        return change


class AudioPlayer:
    """Plays packets of PCM from its own thread; ``push`` and ``close`` never block the event loop
    for longer than ``close_timeout``."""

    close_timeout = 1.0
    prompt = 0.005  # a latency that took longer to read belongs to no time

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
        self.queued: float | None = None  # seconds from the sound server to the speaker, as it says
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

    def _latency(self, output: Output) -> tuple[float | None, float]:
        """The latency and the time it was read at; None when this process stood still each time."""
        for _ in range(3):
            before = time.monotonic()
            latency = output.latency()
            now = time.monotonic()
            if now - before < self.prompt:
                return latency, now
        return None, now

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
                latency, now = self._latency(output)
                plan = self.level.plan(latency, waiting * seconds, now, seconds)
                if plan is None:
                    self.skipped += 1
                    continue
                silence, change = plan
                pcm = stretch(pcm, change)
                if self.level.splice and not change:
                    joined = splice(pcm, self.level.splice > 0, self.level.match)
                    if joined is not pcm:
                        self.level.spliced((len(joined) - len(pcm)) // FRAME_BYTES)
                        pcm = joined
                output.write(bytes(int(silence * RATE) * FRAME_BYTES) + pcm)
                latency, now = self._latency(output)
                if latency is not None:
                    self.queued = latency
                    self._heard(timestamp, now + latency - len(pcm) / FRAME_BYTES / RATE)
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
            LOG.info(
                "Mirrored sound ended: ran out %d time(s), %d packet(s) left out",
                self.level.gaps,
                self.skipped,
            )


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
        self._shown: float | None = None  # capture to taken by the window
        self._sound: float | None = None  # capture to heard, on our clock
        self._ready: float | None = None  # when the last picture was
        self._interval = 1 / 30

    def picture_ready(self, timestamp: int | None, at: float) -> None:
        if self._ready is not None and at - self._ready < 0.1:  # a still screen has no rate
            self._interval += 0.1 * (at - self._ready - self._interval)
        self._ready = at
        if (captured := self.video.captured(timestamp)) is not None:
            self._picture = _smooth(self._picture, at - captured)

    def picture_shown(self, timestamp: int | None, at: float) -> None:
        if (captured := self.video.captured(timestamp)) is not None:
            self._shown = _smooth(self._shown, at - captured)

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
        """Seconds the sound left the output after the window took its picture (negative: before).
        Measured, holding and all; what is seen is about ``DISPLAY`` later."""
        return None if self._sound is None or self._shown is None else self._sound - self._shown


class SoundDelay:
    """How long sound is in the receiver: from a packet's arrival to its first sample at the output."""

    KEEP = 100  # packets on their way: two seconds

    def __init__(self) -> None:
        self.seconds: float | None = None
        self._arrived: dict[int, float] = {}  # by RTP timestamp, oldest first

    def arrived(self, timestamp: int, at: float) -> None:
        self._arrived.setdefault(timestamp, at)
        while len(self._arrived) > self.KEEP:
            self._arrived.pop(next(iter(self._arrived)), None)

    def heard(self, timestamp: int | None, at: float) -> None:
        if timestamp is not None and (arrived := self._arrived.pop(timestamp, None)) is not None:
            self.seconds = _smooth(self.seconds, at - arrived)

    def ended(self) -> None:
        self.seconds = None
