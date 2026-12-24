"""The player and a sound server by a clock of their own, and what a real phone's sound did."""

from __future__ import annotations

import json
import random
from itertools import accumulate
from pathlib import Path
from statistics import fmean
from typing import NamedTuple

import pytest

from couchloom_media.mirror_audio import CAPACITY, FRAME_BYTES, RATE, Level, stretch
from couchloom_media.mirror_splice import Splicer

DATA = Path(__file__).parents[1] / "data"
PACKET = 960 * FRAME_BYTES


class Joint(NamedTuple):
    at: int  # in what was played, in samples
    source: int  # the same place in what was sent
    longer: int  # by so many samples
    forced: bool


class AnyPlace(Splicer):
    """A sound that matches itself everywhere."""

    def feed(self, pcm, silence, way, most, forced):
        size = way * min(most, 900)
        return bytes(silence * FRAME_BYTES + len(pcm) + size * FRAME_BYTES), size


class Played:
    """The player and a sound server, by a clock of their own: what ``Level`` makes of arrivals."""

    BLOCK = 1024 / RATE  # what the TV's sound server takes at a time, or plays silence for

    def __init__(
        self, arrivals, held=(), *, device=0.0, ppm=0.0, moved=None, stale=(), wakes=0.0, sound=None
    ):
        """``held``: when the player's thread did not run. ``device``: the output's own latency, and
        ``moved`` (when, new latency) another one's. ``ppm``: how much faster the TV's clock is.
        ``stale``: (packet, seconds) that the process stood still for while it read the latency, which
        ``AudioPlayer`` then does not pass on.
        ``wakes``: how long the output takes to start.
        ``sound``: what is played, over and over; without it a joint is good wherever one is wanted."""
        self.level = level = Level()
        self.gaps: list[tuple[float, float]] = []  # when, how long
        self.silence: list[float] = []  # what the player itself put in, after the start
        self.changes: list[int] = []
        self.levels: list[tuple[float, float]] = []
        self.left_out = 0
        self.splices: list[tuple[float, int]] = []
        self.joints: list[Joint] = []
        self.written = bytearray()
        splicer = Splicer() if sound else AnyPlace()
        kept_from = source = 0
        stale = dict(stale)
        now, end, pull, began, held, waiting = 0.0, None, 0.0, 0.0, list(held), 0
        for n, arrival in enumerate(arrivals):
            now = max(now, arrival)
            for start, stop in held:
                if start <= now < stop:
                    now = stop
            while waiting < len(arrivals) and arrivals[waiting] <= now:
                waiting += 1
            if moved and now >= moved[0]:
                device = moved[1]
            while end is not None and pull <= now:  # a block of sound, or of silence when it is not whole
                if end - pull < self.BLOCK:
                    if self.gaps and sum(self.gaps[-1]) == pytest.approx(pull):
                        self.gaps[-1] = (self.gaps[-1][0], self.gaps[-1][1] + self.BLOCK)
                    else:
                        self.gaps.append((pull, self.BLOCK))
                    end += self.BLOCK
                pull += self.BLOCK
            latency = device + max((end or now) - max(now, began), 0.0)
            if n in stale:
                now, latency = now + stale[n], None
            kept = len(splicer.kept) // FRAME_BYTES
            plan = level.plan(latency, (waiting - n - 1) * 0.02, now, 0.02, kept / RATE)
            if plan is None:
                self.left_out += 1
                continue
            silence, change = plan
            pcm = bytes(PACKET)
            if sound:
                source = n * PACKET % len(sound)
                pcm = sound[source : source + PACKET]
            before, begins = kept, kept_from if kept else source
            out, joined = splicer.feed(
                stretch(pcm, change) if sound else bytes((960 + change) * FRAME_BYTES),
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
            self.changes.append(change)
            self.levels.append((now, end + len(splicer.kept) / FRAME_BYTES / RATE - now))
            now = max(now, end - CAPACITY)  # the write blocks while the server is full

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
