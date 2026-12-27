"""The player and a sound server by a clock of their own, and what a real phone's sound did."""

from __future__ import annotations

import json
import math
import random
from itertools import accumulate
from pathlib import Path
from statistics import fmean
from typing import NamedTuple

import pytest

from couchloom_media.mirror_audio import FRAME_BYTES, MAX_WAITING, RATE, Level, stretch
from couchloom_media.mirror_splice import Splicer, quiet

DATA = Path(__file__).parents[1] / "data"
PACKET = 960 * FRAME_BYTES
TAKES = 0.135  # seconds the TV's sound server takes of the 0.25 it is asked for (QA's loopback, 2026-12-23)


class Joint(NamedTuple):
    at: int  # in what was played, in samples
    source: int  # the same place in what was sent
    longer: int  # by so many samples
    forced: bool


class Heard(NamedTuple):
    """A packet written: its number, and the time its first sample plays: really, by libpulse, as told on."""

    packet: int
    really: float
    said: float
    told: float


class AnyPlace(Splicer):
    """A sound that matches itself everywhere."""

    def feed(self, pcm, silence, way, most, forced):
        size = way * min(most, 900)
        return bytes(silence * FRAME_BYTES + len(pcm) + size * FRAME_BYTES), size


class Played:
    """The player and a sound server, by a clock of their own: what ``Level`` makes of arrivals."""

    def __init__(
        self,
        arrivals,
        held=(),
        *,
        device=0.0,
        ppm=0.0,
        moved=None,
        stale=(),
        wakes=0.0,
        sound=None,
        slow=(),
        block=1024,
        noise=0.0,
        takes=TAKES,
        astray=0.0,
        stopped=(),
    ):
        """``held``: when the player's thread did not run. ``device``: the output's own latency, and
        ``moved`` (when, new latency) another one's. ``ppm``: how much faster the TV's clock is.
        ``stale``: (packet, seconds) that the process stood still for while it read the latency, which
        ``AudioPlayer`` then does not pass on.
        ``wakes``: how long the output takes to start.
        ``slow``: (start, stop, seconds) while each packet takes the player so long, on a TV without time.
        ``block``: samples the sound server takes at a time, or plays silence for. ``noise``: what the
        latency it says swings by. ``takes``: seconds it takes before a write has to wait.
        ``astray``: what the latency is short by after a gap. libpulse's clock stops in one and starts
        again from a place that is only known to a block.
        ``stopped``: (start, stop) while the whole process stood still, as SIGSTOP does it. What came
        meanwhile is there at once, of which the player keeps the newest. libpulse's clock ran on without
        the server, and never goes back: until as much was really played it says that less is left, or none.
        ``sound``: what is played, over and over; without it a joint is good wherever one is wanted."""
        self.level = level = Level()
        self.gaps: list[tuple[float, float]] = []  # when, how long
        self.silence: list[float] = []  # what the player itself put in, after the start
        self.changes: list[int] = []
        self.levels: list[tuple[float, float]] = []  # when, and what a packet that comes then waits for
        self.left_out = self.skipped = 0
        self.cuts: list[tuple[float, int]] = []  # packets left out: when, and where in what was played
        self.splices: list[tuple[float, int]] = []
        self.joints: list[Joint] = []
        self.heard: list[Heard] = []
        self.written = bytearray()
        self.block = block / RATE
        swings = random.Random(7)
        splicer = Splicer() if sound else AnyPlace()
        kept_from = source = 0
        stale = dict(stale)
        arrivals = [next((stop for start, stop in stopped if start <= at < stop), at) for at in arrivals]
        held = [*held, *stopped]
        total = heard = read = 0.0  # seconds: written, and played when the latency was last read
        said = -math.inf  # and what libpulse says was played
        ahead = False
        now, end, pull, began, held, waiting = 0.0, None, 0.0, 0.0, list(held), 0
        for n, arrival in enumerate(arrivals):
            wait = max(now - arrival, 0.0)  # for the packets before it
            now = max(now, arrival)
            for start, stop in held:
                if start <= now < stop:
                    now = stop
                    ahead = (start, stop) in stopped
            while waiting < len(arrivals) and arrivals[waiting] <= now:
                waiting += 1
            if stopped and waiting - n > MAX_WAITING:
                self.skipped += 1
                continue
            if moved and now >= moved[0]:
                device = moved[1]
            while end is not None and pull <= now:  # a block of sound, or of silence when it is not whole
                if end - pull < self.block:
                    if self.gaps and sum(self.gaps[-1]) == pytest.approx(pull):
                        self.gaps[-1] = (self.gaps[-1][0], self.gaps[-1][1] + self.block)
                    else:
                        self.gaps.append((pull, self.block))
                    end += self.block
                pull += self.block
            latency = device + max((end or now) - max(now, began), 0.0)
            if ahead:
                said, ahead = heard + now - read, False
            heard, read = total - latency, now
            latency = max(total - max(heard, said) + swings.uniform(-noise, noise), 0.0)
            latency -= astray if self.gaps else 0.0
            if n in stale:
                now, latency = now + stale[n], None
            kept = len(splicer.kept) // FRAME_BYTES
            pcm = bytes(PACKET)
            if sound:
                source = n * PACKET % len(sound)
                pcm = sound[source : source + PACKET]
            level.quiet = bool(sound) and level.heaped and quiet(pcm)
            plan = level.plan(latency, (waiting - n - 1) * 0.02, now, 0.02, kept / RATE, wait)
            if plan is None:
                self.left_out += 1
                self.cuts.append((now, len(self.written) // FRAME_BYTES + kept))
                splicer.leave_out(pcm)
                continue
            silence, change = plan
            before, begins = kept, kept_from if kept else source
            pcm = stretch(pcm, change) if sound else bytes((960 + change) * FRAME_BYTES)
            whole = splicer.rejoin(pcm)
            level.rejoined((len(whole) - len(pcm)) // FRAME_BYTES)
            out, joined = splicer.feed(
                whole,
                round(silence * RATE),
                level.splice,
                int(level.most * RATE),
                level.must,
            )
            kept_from = source
            if joined:
                self.splices.append((now, joined))
                at = len(self.written) // FRAME_BYTES + (before if joined > 0 else 0)
                here = (source if joined > 0 else begins) // FRAME_BYTES
                self.joints.append(Joint(at, here, joined, level.must and joined > 0))
                level.spliced(joined)
            if sound:
                self.written += out
            if n:
                self.silence.append(silence)
            if end is None:
                end = pull = began = now + wakes
            end += len(out) / FRAME_BYTES / RATE / (1 + ppm / 1e6)
            total += len(out) / FRAME_BYTES / RATE
            self.changes.append(change)
            self.levels.append((now, end + len(splicer.kept) / FRAME_BYTES / RATE - now + wait))
            if end - began > takes:  # the write blocks while the server is full
                now = max(now, end - takes)
            left = device + max(end - max(now, began), 0.0)
            says = max(total - max(total - left, said), 0.0)
            kept = len(splicer.kept) / FRAME_BYTES / RATE
            after = now + kept - len(whole) / FRAME_BYTES / RATE
            told = level.believed(says, now, kept)
            self.heard.append(Heard(n, after + left, after + says, after + told))
            for start, stop, seconds in slow:
                if start <= now < stop:
                    now += seconds

    def mean(self, start: float, stop: float = 1e9) -> float:
        return fmean(level for at, level in self.levels if start <= at < stop)

    def off_pitch(self, seconds: float = 10) -> float:
        """The most any ``seconds`` of the sound are off their own pitch."""
        count = int(seconds * 50)
        sums = list(accumulate(self.changes, initial=0))
        return max(abs(b - a) for a, b in zip(sums, sums[count:], strict=False)) / (count * 960)


def steady(seconds: float, jitter: float = 0.004) -> list[float]:
    rng = random.Random(1)
    return [n / 50 + rng.random() * jitter for n in range(int(seconds * 50))]


def phone_trace() -> tuple[list[float], list[tuple[float, float]]]:
    trace = json.loads((DATA / "phone-sound-arrivals.json").read_text())
    return [ms / 1000 for ms in trace["arrivals_ms"]], [(a / 1000, b / 1000) for a, b in trace["held_ms"]]


def slowdown(seconds: float, start: int = 0) -> list[float]:
    """Packets of 20 ms as late as a phone's that began to scroll, from its packet ``start`` on."""
    late = json.loads((DATA / "phone-sound-slowdown.json").read_text())["late_ms"]
    packets = range(int(seconds * 50))
    return list(accumulate((n / 50 + late[(start + n) % len(late)] / 1000 for n in packets), max))
