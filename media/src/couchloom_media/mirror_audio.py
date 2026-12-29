"""The sound half of screen mirroring: the phone's Opus audio on the TV's default output, in step
with the picture.

aiortc decodes to 48 kHz stereo; ``AudioPlayer`` writes it to PulseAudio (PipeWire's server on the
TV) from a thread of its own. The stream follows the TV's default output, volume and mute, also when
the output changes, because the sound server moves it. ``libpulse-simple`` is used through ctypes: it
is there wherever mpv is, natively and in the Flatpak's runtime, and it reports its real latency,
which a ``pacat`` or ``pw-cat`` child would not.

**Buffer.** What arrives goes to the sound server as soon as it fits, and that plays on while this
process or the network is late; what waits here is bounded. How much must be there depends on the
network: ``Level`` starts with ``START`` seconds and then looks at what the latest packet of the last
quarter of a minute still found, and keeps that at ``SPARE`` and some more if the network is restless. A
phone that starts late, or slows down, changes that by 60 ms in a few seconds: 10 to 30 ms of the sound are
then left out or said twice, which keeps the pitch, but only at a place where the joint does not stand out
(``mirror_splice``), and seldom: sound is left out when there was too much for a whole minute. So the
buffer stays deeper for that long after the network was slow, and longer while music offers no such place;
the alternative was a joint in every few seconds. Where a packet found so little that the next gap is near
(``DIRE``), the best joint there is will do, and is counted as forced. What is left is the drift between
the phone's sound clock and the TV's: a rate, at most 0.04%, that changes slowly, as a sample more or less
in evenly spread packets. Silence is only added where the sound did run out; a backlog
after a long pause of the network is cut out once, not played late.

**After a disturbance.** PipeWire takes 0.135 s of the 0.25 it is asked for, and the rest waits in
``AudioPlayer``. A TV that had no time for a second leaves 0.3 s there, which the server's latency does not
show. So what a packet found is also counted with what it had to wait for the packets before it. More than
``HEAP`` over all that is ever wanted, for ``SOON``, is a *heap*: it is brought down to ``FAR`` by joints in
quick succession at good places, in silence by every other packet, and after ``PATIENCE`` what is still too
much is left out in one piece, with a fade over the cut. Ten seconds after the disturbance it is gone. What
piled up behind a gap of ``STALL`` and more is left out at once: there is no better place than after silence.

**After a stop.** When this process gets no time for longer than the server has sound, libpulse's clock runs
on as if there had been some, and it never goes back: until as much was really played it says that less is
left than there is, or nothing. Taken for another output with less latency, and then for one with more, that
made ``floor`` 0.1 s too high for good: the server seemed nearly empty while it was full, and pieces were
said twice without end (a Pixel's session, 2026-12-26). So a gap is also seen by this process's own clock,
and until the server's can have caught up (``CATCH``) it is not believed when it says less. Nor is it for
``LipSync`` (``Level.believed``): pictures would be shown too early for as long.

What tells that the sound ran out is the *playout offset*: now + latency - what was written. It stands
still while the sound plays, whatever the buffer does, and steps by the length of a gap. A latency and
a time that do not belong together (the process stood still between reading them) look the same, so
``AudioPlayer`` never uses such a pair. A gap can be as short as a block of the server, 5 ms on the TV, which
is hardly more than that figure swings by: after the server was nearly empty several readings decide.
**The floor:** libpulse does not pass on what the server says but runs a clock of its own, which stops in a
gap and starts again from a place known to one block. So a gap of one block may read as none and is then not
counted, two and more are, and ``silent`` is too low by up to a block for each. Only libpulse's asynchronous
interface tells of every underrun. ``silent`` is also without the ``REFILL`` that follows a longer gap.

**In step.** Sound sets the pace: it cannot be held or skipped without being heard. Both streams'
RTCP sender reports map their timestamps to the phone's clock, so the delay from capture to the
speaker and from capture to the screen can be compared (``LipSync``). The picture is normally
earlier, by as much as the sound's buffer, so each picture waits (``mirror_video.PictureQueue``) until
the sound that was captured with it is ``BEHIND`` from being heard: by its own time stamp, which also
evens out what the network did to it. For at most ``MAX_HOLD``: a person who uses the phone while
looking at the TV sees every touch that much later, and sound that is later still stays behind. How long
pictures wait changes by a tenth of the time that passes, so motion never stops or skips for it. What a
phone says of its own stamps (``ahead``) is taken into account: a Pixel 10 stamps sound some 55 ms before
the picture of the same moment (flash and beep, 2026-12-23 and 25). Without sound, or before both reports
arrived, pictures are never held.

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
from pathlib import Path
from statistics import median
from typing import Any, Protocol

from couchloom_media.mirror_splice import Splicer, quiet

LOG = logging.getLogger(__name__)

RATE = 48000
CHANNELS = 2
FRAME_BYTES = 2 * CHANNELS  # signed 16-bit
CAPACITY = 0.25  # seconds asked for; PipeWire takes this for its own delay as well and leaves 0.135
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


class Level:
    """How much sound to keep in the sound server: enough for the latest packet of this network, and
    no more. See the module's text."""

    START = 0.1  # silence before the first packet
    SPARE = 0.04  # what the latest packet should still find: the server takes up to 21 ms at a time
    REFILL = 0.02  # silence added where the sound ran out: this network needs more
    EXCESS = 0.45  # this much too much for a second is a backlog, not jitter: cut to ``KEEP``
    KEEP = 0.06
    SETTLE = 1.0  # seconds that show how much of the latency is the device's own
    WINDOW = 15  # seconds the latest packet is looked for in
    MEMORY = 60  # and before anything is left out: what comes back within that time needs no joints
    FIRST = 10.0  # at first, and after a gap, only the last ``SOON``: what came late then says little
    SOON = 3
    SHORT = 0.015  # this much too little is made up by saying a piece twice, where a joint is not heard
    LONG = 0.02  # and this much too much by leaving one out
    DIRE = 0.04  # a packet that found less than this: the next gap is near, and any joint better than it
    FULL = 0.2  # with this much in the server nothing is repeated: it takes 0.25
    LID = 0.115  # the TV's server has no room for a packet more: what waits for that is not missing in it
    SWING = 0.3  # more to spare on a restless network: this part of what the fill swings by
    MOST = 0.05  # and at most so much
    REST = 25  # packets between two joints: half a second
    HASTE = 10  # and where more than ``FAR`` is missing, or too much
    FAR = 0.05
    HEAP = 0.1  # this much too much for ``SOON`` is not waited out: down to ``FAR`` by joints in quick
    PATIENCE = 5.0  # succession, and what is still too much after so many seconds is left out at once
    AFTER = 2  # seconds to look at before anything is left out
    JUMP = 0.01  # the playout offset is this far from where it was: the sound ran out, or moved
    SLIP = 0.0035  # and this far, for the ``LOOK`` readings after the server was nearly empty: it ran out
    LOOK = 5  # for less than ``JUMP``. The TV's server fills 5 ms with silence when a block is not whole;
    # of a gap that short the clock may show nothing, and no limit here can change that
    BLOCK = 0.025  # with less than this the server may already play silence
    STALL = 0.1  # a gap as long as this: what piled up behind it is left out at once, but for ``KEEP``
    CATCH = 1.0  # seconds after a gap, and its own length: until then the server's clock may be ahead
    SURE = 3  # packets in a row that say the sound moved to another output
    LIMIT = 0.0004  # the most the rate is changed: 0.7 cents
    PULL = 40.0  # seconds a deviation is corrected in, where ``LIMIT`` allows it
    SLEW = 2e-6  # the most the rate changes per packet: from none to ``LIMIT`` in four seconds

    def __init__(self) -> None:
        # all on every output of the session
        self.gaps = 0  # how often the sound ran out, at least
        self.silent = 0.0  # for how many seconds in all, at least
        self.removed = self.repeated = 0  # joints that left something out, or said it twice
        self.forced = 0  # those of the latter that had to be made where they may be heard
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
        self._least = math.inf  # what the server had, by the clock, since a latency was last understood
        self._steps: list[float] = []  # of the offset, since the server was nearly empty
        self._same = False  # the last gap was seen by our clock: what the readings add to it is no other
        self._ahead_until = 0.0  # the server's clock may say that more was played than was
        self._stalled_until = 0.0  # what piled up during a long gap may still arrive
        self._moved = 0.0  # what the corrections added since the start
        # the least and the most a packet found, per second, less ``_moved`` of then
        self._lows: deque[tuple[int, float, float]] = deque()
        self._ahead: deque[tuple[int, float]] = deque()  # the least, with what does not fit into the server
        self._rate = 0.0
        self._due = 0.0  # the part of a sample the rate asks for and no packet had yet
        self._cut = 0
        self._heap: float | None = None  # since when there is far too much
        self._calm = 0  # until this second only a heap is brought down: the last one has just gone
        self._fill = 0.0  # what the packet planned last still found
        self._starved = False  # it found next to nothing, but only because the player was late
        self._rest = self.REST  # packets since the last joint
        self.splice = 0  # what the packet planned last should be: 1 longer, -1 shorter
        self.most = 0.0  # by at most so many seconds
        self.must = False  # also where it may be heard
        self.quiet = False  # told by the player: nothing is heard in the packet planned next

    def plan(
        self,
        latency: float | None,
        waiting: float,
        now: float,
        seconds: float,
        kept: float = 0.0,
        held: float = 0.0,
    ) -> tuple[float, int] | None:
        """Before a packet of ``seconds`` is written, with ``waiting`` seconds more behind it: the
        seconds of silence to put before it and the samples to add to it (negative: to take away).
        ``latency`` is None when it could not be read at ``now``. None: leave the packet out.
        ``splice`` says whether to try that too; ``spliced`` is told what came of it. ``kept``: seconds
        planned before that are still here, not in the server. ``held``: seconds the packet waited because
        those before it did not fit into the server, or took long: it found so much more before it."""
        self.splice = 0
        if self._start is None:
            self._start = self._fresh = now
            self._waking = (now, now)
            return self._write(seconds, self.START, 0)
        offset = None if latency is None else now + latency + kept - self._written
        if self.floor is None:
            return self._write(seconds, self._settle(offset, now), 0)
        silence = self._follow(offset, now, kept)
        if now < self._stalled_until and waiting >= self.KEEP + seconds:
            self._cut = max(self._cut, int((waiting - self.KEEP) / seconds))
        if held:  # there is sound, it was only not handed on: silence would make it later still
            silence = 0.0
        fill = self._offset + self._written - now - self.floor
        self._fill = max(fill, min(fill + held, self.LID))
        self._starved = held > 0 and fill < self.DIRE
        self._note(self._fill, now)
        self._note_heap(fill + held, now)
        if self._too_much(now, seconds):
            self._moved -= seconds
            self._rest = 0
            return None
        self._splices()
        return self._write(seconds, silence, self._correction(waiting, seconds))

    def believed(self, latency: float, now: float, kept: float = 0.0) -> float:
        """The latency read ``now``, after a packet was written; or what it must be, while the server's clock
        may be ahead and says less. ``kept`` as in ``plan``."""
        left = self._offset + self._written - now - kept
        return left if now < self._ahead_until and latency < left - self.JUMP else latency

    @property
    def heaped(self) -> bool:
        """Whether there is far too much, and it is being brought down."""
        return self._heap is not None

    @property
    def splices(self) -> dict[str, int]:
        return {"removed": self.removed, "repeated": self.repeated, "forced": self.forced}

    def rejoined(self, samples: int) -> None:
        """So much of what was to be left out was played after all, for a better joint."""
        self._written += samples / RATE
        self._moved += samples / RATE

    def spliced(self, samples: int) -> None:
        self._written += samples / RATE
        self._moved += samples / RATE
        self.removed += samples < 0
        self.repeated += samples > 0
        self.forced += samples > 0 and self.must
        self._rest = 0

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

    def _follow(self, offset: float | None, now: float, kept: float) -> float:
        """Keep up with the playout offset. The silence to add when it says that the sound ran out."""
        assert self.floor is not None
        left = self._offset + self._written - now - self.floor - kept
        self._least = min(self._least, left)
        if left < self.BLOCK:
            self._ahead_until = max(self._ahead_until, now + self.CATCH)
        step = None if offset is None else offset - self._offset
        if left < -self.JUMP:  # nothing can be left, whatever the server's clock says
            return self._dried_up(max(step or 0.0, -left), now)
        if step is None or (step < -self.JUMP and now < self._ahead_until):
            return 0.0
        if abs(step) <= self.JUMP:
            self._odd = 0
            if self._steps or self._least < self.BLOCK:
                self._slipped(step)
            else:
                self._offset += step / 10  # what the server says swings by some milliseconds
                self._least = math.inf
            return 0.0
        if step > 0 and self._least < self.BLOCK:
            return self._dried_up(step, now)
        self._odd += 1
        if self._odd == self.SURE:  # another output, with another latency
            self._odd = 0
            if step <= self.BLOCK and now < self._ahead_until:  # no: what is left of a gap
                self.gaps -= self._same
                self._ran_out(step)
                return 0.0
            self._offset = offset
            self.floor = max(self.floor + step, 0.0)
            self._steps.clear()
            self._least = math.inf
        return 0.0

    def _dried_up(self, step: float, now: float) -> float:
        self._ran_out(step)
        self._same = True
        self._lows.clear()
        self._ahead.clear()
        self._fresh = now
        self._ahead_until = max(self._ahead_until, now + step + self.CATCH)
        if step >= self.STALL:
            self._stalled_until = now + self.CATCH
        return self.REFILL

    def _ran_out(self, step: float) -> None:
        self._odd = 0
        self._offset += step
        self._steps.clear()
        self._least = math.inf
        self.gaps += 1
        self.silent += step

    def _slipped(self, step: float) -> None:
        """A gap shorter than ``JUMP`` is told from a reading that swings by looking at some of them."""
        self._steps.append(step)
        if len(self._steps) == self.LOOK:
            step = median(self._steps)
            if step > self.SLIP:
                self.gaps -= self._same
                self._ran_out(step)
            else:
                self._offset += step / 2
                self._steps.clear()
                self._least = math.inf
            self._same = self._same and step < -self.SLIP

    def _note(self, fill: float, now: float) -> None:
        second, low = int(now), fill - self._moved
        high = low
        if self._lows and self._lows[-1][0] == second:
            _second, lowest, highest = self._lows.pop()
            low, high = min(low, lowest), max(high, highest)
        self._lows.append((second, low, high))
        window = self.SOON if now - self._fresh < self.FIRST else self.MEMORY
        while self._lows[0][0] < second - window:
            self._lows.popleft()

    def _note_heap(self, ahead: float, now: float) -> None:
        """``ahead``: what is played before this packet, in the server or not. Kept as in ``_note``."""
        second, ahead = int(now), ahead - self._moved
        if self._ahead and self._ahead[-1][0] == second:
            ahead = min(ahead, self._ahead.pop()[1])
        self._ahead.append((second, ahead))
        while self._ahead[0][0] < second - self.SOON:
            self._ahead.popleft()

    def _heaped_by(self, seconds: int) -> float:
        """How much more than the most that is ever wanted was there all the last seconds."""
        since = self._ahead[-1][0] - seconds
        low = min(ahead for second, ahead in self._ahead if second >= since) + self._moved
        return low - self.SPARE - self.MOST

    def _low(self, seconds: int) -> float:
        """The least a packet found in the last seconds, as it would be after the corrections since."""
        return (
            min(low for second, low, _high in self._lows if second >= self._lows[-1][0] - seconds)
            + self._moved
        )

    def _too_much(self, now: float, seconds: float) -> bool:
        """Whether to leave this packet out. That there is far too much is dealt with in ``SOON`` and
        ``PATIENCE`` seconds, by joints that are not heard if there are places for them."""
        if not self._cut and len(self._ahead) > 1:
            if (over := self._heaped_by(1)) > self.EXCESS:
                self._cut = int((over - self.KEEP) / seconds)
            over = self._heaped_by(self.SOON)
            if not self.heaped:
                if over > self.HEAP and self._ahead[-1][0] - self._ahead[0][0] >= self.SOON:
                    self._heap = now
            elif over < self.FAR or now - self._heap > self.PATIENCE:
                self._cut = int(over / seconds) if over >= self.FAR else 0
                self._calm = int(now) + self.MEMORY
                self._level_out(now)
        if not self._cut:
            return False
        self._level_out(now)
        self._cut -= 1
        return True

    def _level_out(self, now: float) -> None:
        """The heap is gone, and what was found while it was there says nothing about the network."""
        self._heap = None
        self._lows.clear()
        self._fresh = now
        self._note(self._fill, now)

    def _over(self, seconds: int) -> float:
        """How much more than wanted the latest packet of the last seconds found."""
        since = self._lows[-1][0] - self.WINDOW
        high = max(high for second, _low, high in self._lows if second >= since) + self._moved
        swing = high - self._low(self.WINDOW)
        return self._low(seconds) - self.SPARE - min(self.SWING * swing, self.MOST)

    def _splices(self) -> None:
        self._rest += 1
        over = self._over(self.WINDOW)
        self.must = self._starved or (over < -self.SHORT and self._fill < self.DIRE and not self.heaped)
        if self.heaped:
            over = self._heaped_by(self.SOON)
        elif over > 0:
            over = max(self._over(self.MEMORY), 0.0)
        rest = self.HASTE if self.must or abs(over) > self.FAR else self.REST
        if self._rest < (0 if self.heaped and self.quiet else rest):
            return
        if self._starved or (over < -self.SHORT and self._fill < self.FULL):
            self.splice, self.most = 1, self.LONG - min(over, 0.0)
        elif (
            over > self.LONG
            and len(self._lows) > self.AFTER
            and (self.heaped or self._lows[-1][0] >= self._calm)
        ):
            self.splice, self.most = -1, over

    def _correction(self, waiting: float, seconds: float) -> int:
        over = self._over(self.WINDOW)
        rate = max(-self.LIMIT, min(self.LIMIT, -over / self.PULL))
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
        self._packets: deque[tuple[bytes, int | None, float]] = deque()  # and when it came
        self._wake = threading.Condition()
        self._closing = False
        self.state = "off"
        self.skipped = 0
        self.queued: float | None = None  # seconds from the sound server to the speaker, as it says
        self.level = Level()
        self._splicer = Splicer()
        self._thread = threading.Thread(target=self._run, name="mirror-audio", daemon=True)
        self._thread.start()

    def push(self, pcm: bytes, timestamp: int | None = None) -> None:
        """One packet; ``timestamp`` comes back to ``heard`` with the time its first sample plays."""
        with self._wake:
            if len(self._packets) >= MAX_WAITING:
                self._packets.popleft()
                self.skipped += 1
            self._packets.append((pcm, timestamp, time.monotonic()))
            self._wake.notify()

    def close(self) -> None:
        """Silence now. A sound server that hangs keeps its (daemon) thread, not the session."""
        with self._wake:
            self._closing = True
            self._packets.clear()
            self._wake.notify()
        self._thread.join(self.close_timeout)

    def _next(self) -> tuple[bytes, int | None, float, int] | None:
        """A packet, its time stamp, how long it waited for those before it, and how many are behind it."""
        free = time.monotonic()
        with self._wake:
            self._wake.wait_for(lambda: self._packets or self._closing)
            if self._closing:
                return None
            pcm, timestamp, came = self._packets.popleft()
            return pcm, timestamp, max(free - came, 0.0), len(self._packets)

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
        self._splicer = Splicer()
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
            pcm, timestamp, held, waiting = packet
            if output is None:
                if time.monotonic() < retry_at:
                    continue
                if (output := self._open()) is None:
                    retry_at = time.monotonic() + self._retry
                    continue
            seconds = len(pcm) / FRAME_BYTES / RATE
            try:
                latency, now = self._latency(output)
                level, splicer = self.level, self._splicer
                kept = len(splicer.kept) / FRAME_BYTES / RATE
                level.quiet = level.heaped and quiet(pcm)
                plan = level.plan(latency, waiting * seconds, now, seconds, kept, held)
                if plan is None:
                    self.skipped += 1
                    splicer.leave_out(pcm)
                    continue
                silence, change = plan
                whole = splicer.rejoin(stretch(pcm, change))
                level.rejoined((len(whole) - len(pcm)) // FRAME_BYTES - change)
                pcm = whole
                sound, joined = splicer.feed(
                    pcm, int(silence * RATE), level.splice, int(level.most * RATE), level.must
                )
                if joined:
                    level.spliced(joined)
                if sound:
                    output.write(sound)
                latency, now = self._latency(output)
                if latency is not None:
                    kept = len(splicer.kept) / FRAME_BYTES / RATE
                    self.queued = latency = level.believed(latency, now, kept)
                    after = kept - len(pcm) / FRAME_BYTES / RATE
                    self._heard(timestamp, now + latency + after)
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
                "Mirrored sound ended: ran out %d time(s), %d packet(s) left out; splices: %d removed, "
                "%d repeated, %d of them forced; at least %.0f ms of silence where it ran out",
                self.level.gaps,
                self.skipped,
                self.level.removed,
                self.level.repeated,
                self.level.forced,
                self.level.silent * 1000,
            )


class SenderClock:
    """RTP timestamps of one stream in seconds of the phone's clock, from its RTCP sender reports."""

    def __init__(self, rate: int) -> None:
        self.rate = rate
        self._report: tuple[float, int] | None = None

    def report(self, ntp: int, rtp: int) -> None:
        """A sender report: 64-bit NTP time and the RTP timestamp of the same moment."""
        self._report = (ntp / (1 << 32), rtp)

    def forget(self) -> None:
        self._report = None

    def captured(self, timestamp: int | None) -> float | None:
        if self._report is None or timestamp is None:
            return None
        ntp, rtp = self._report
        ahead = (timestamp - rtp + (1 << 31)) % (1 << 32) - (1 << 31)  # timestamps wrap
        return ntp + ahead / self.rate


def _smooth(average: float | None, value: float) -> float:
    return value if average is None or abs(value - average) > 1 else average + 0.1 * (value - average)


class LipSync:
    """How far the sound is behind the picture, and when to show each picture for it."""

    BEHIND = 0.035  # the sound after its picture: the panel takes 20 ms more, and later is noticed less
    MAX_HOLD = 0.15  # the most a picture waits: more would be felt in using the phone
    LEAST = 0.01  # less than this is not worth waiting for on the way back to no wait
    SLEW = 0.1  # seconds the wait changes by per second

    def __init__(self) -> None:
        self.ahead = 0.0  # what the phone says: its sound's stamps are so many seconds early
        self.video = SenderClock(90000)
        self.audio = SenderClock(RATE)
        self._picture: float | None = None  # capture to ready to show, on our clock
        self._shown: float | None = None  # capture to taken by the window
        self._sound: float | None = None  # capture to heard, on our clock
        self._delay: float | None = None  # capture to when a picture is to be shown
        self._holding = False
        self._ready = 0.0  # when the last picture was

    def restart(self) -> None:
        """After a time in the background. The phone may have stopped its stamps meanwhile, so what its last
        reports say of them is not true any more; until the next ones no picture waits."""
        self.video.forget()
        self.audio.forget()
        self._picture = self._shown = self._sound = self._delay = None
        self._holding = False

    def picture_ready(self, timestamp: int | None, at: float) -> float:
        """When to show this picture, which was ready ``at``."""
        if (captured := self.video.captured(timestamp)) is None:
            return at
        self._picture = _smooth(self._picture, at - captured)
        wanted = self._picture + self.hold
        if self._delay is None or abs(wanted - self._delay) > 1:  # the phone's clock was set
            self._delay, self._ready = self._picture, at
        step = self.SLEW * (at - self._ready)
        self._ready = at
        self._delay += min(max(wanted - self._delay, -step), step)
        self._holding = self.hold > 0 or (self._holding and self._delay > self._picture + self.LEAST)
        if not self._holding or self._delay <= self._picture:
            self._delay = self._picture
            return at
        return min(max(captured + self._delay, at), at + self.MAX_HOLD)

    def picture_shown(self, timestamp: int | None, at: float) -> None:
        if (captured := self.video.captured(timestamp)) is not None:
            self._shown = _smooth(self._shown, at - captured)

    def sound_heard(self, timestamp: int | None, at: float) -> None:
        if (captured := self.audio.captured(timestamp)) is not None:
            self._sound = _smooth(self._sound, at - captured - self.ahead)

    def sound_ended(self) -> None:
        self._sound = None

    @property
    def lag(self) -> float | None:
        """Seconds the sound would be behind if no picture were held."""
        if (sound := self._sound) is None or self._picture is None:
            return None
        return sound - self._picture

    @property
    def hold(self) -> float:
        """Seconds pictures should wait now."""
        lag = self.lag
        return 0.0 if lag is None else min(max(lag - self.BEHIND, 0.0), self.MAX_HOLD)

    @property
    def offset(self) -> float | None:
        """Seconds the sound left the output after the window took its picture (negative: before).
        Measured, holding and all; the panel shows it about 20 ms later."""
        if (sound := self._sound) is None or self._shown is None:
            return None
        return sound - self._shown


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
