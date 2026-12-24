"""Longer or shorter sound at its own pitch: a piece of it said twice, or left out, joined where it matches
itself so well that the joint does not stand out from the sound around it.

A joint fades over 20 ms from one place to another 10 to 30 ms away. Two things decide whether it is heard.
How alike the two places are, as they are (``ALIKE``) and with the treble raised (``TREBLE``: strings match
in the bass long before they match in the treble). And whether something starts there, a drum or a
consonant, which would come twice or not at all: no joint is made over an *attack*. Speech and drums have
good places several times a second, a piano several in a second or none while the notes beat, a held chord
of six notes may have none at all. Then nothing is done, or, where the sound would run out, the best there is.

``ALIKE`` and ``TREBLE`` come from a measurement (``test_mirror_splice``): joints in generated speech,
strings and drums have a stronger onset than all of the sound within 0.2 s as seldom as places without a
joint, and those in a piano's steady sound twice as often, but by less than a quarter.
"""

from __future__ import annotations

import math
from array import array
from itertools import accumulate
from operator import add, mul, sub

CHANNELS = 2
FADE = 960  # samples
SHORTEST, LONGEST = 480, 1440  # samples between the two places
PAST = LONGEST + 480  # how much of what was played is needed to say something twice, and to see attacks
ALIKE, TREBLE = 0.9, 0.95  # 1: the same
QUIET = 60.0  # of 65536, both channels together: below this any two places are alike
STEP = 8  # samples between the places looked at first, on the sound without its treble
PEAKS = 3  # the best of them are looked at closely
BLOCK = 48  # an attack: a millisecond ``ATTACK`` times as strong as each of the ``BEFORE`` before it
ATTACK, BEFORE = 4.0, 10


class _Sound:
    """The sound to look at, both channels together, from ``at`` on compared with places ``way`` of it."""

    def __init__(self, mono: list[int], at: int, way: int) -> None:
        self.at, self.way, self.mono = at, way, mono
        self.raised = [0, *map(sub, mono[1:], mono)]
        self.energy = list(accumulate(map(mul, mono, mono), initial=0))
        self.treble = list(accumulate(map(mul, self.raised, self.raised), initial=0))

    def reach(self) -> int:
        """The samples that can be repeated, or left out, without an attack among them."""
        marks = self.treble[(self.at % BLOCK) :: BLOCK]
        blocks = list(map(sub, marks[1:], marks))
        first = self.at // BLOCK  # the block that starts at ``at``
        floor = QUIET * QUIET * BLOCK
        hits = [
            n
            for n in range(BEFORE, len(blocks))
            if blocks[n] > floor and blocks[n] > ATTACK * max(blocks[n - BEFORE : n])
        ]
        if any(first <= n < first + FADE // BLOCK for n in hits):
            return 0
        if self.way < 0:
            return min((first - n - 1 for n in hits if n < first), default=len(blocks)) * BLOCK
        return min((n - first for n in hits if n > first), default=len(blocks)) * BLOCK - FADE

    def _alike(self, sound: list[int], energy: list[int], lag: int, quiet: float) -> float:
        there = self.at + self.way * lag
        both = math.sumprod(sound[self.at : self.at + FADE], sound[there : there + FADE])
        least = quiet * quiet * FADE
        total = energy[self.at + FADE] - energy[self.at] + energy[there + FADE] - energy[there]
        return (2 * both + least) / (total + least)

    def alike(self, lag: int) -> tuple[float, float]:
        return (
            self._alike(self.mono, self.energy, lag, QUIET),
            self._alike(self.raised, self.treble, lag, QUIET / 6),
        )

    def candidates(self, last: int, least: float) -> list[int]:
        """Lags worth a closer look: the peaks of the match without the treble, from ``least`` on."""
        sums = list(accumulate(self.mono, initial=0))[self.at % STEP :: STEP]
        dull = list(map(sub, sums[1:], sums))
        here, size = self.at // STEP, FADE // STEP
        one = dull[here : here + size]
        lags = range(SHORTEST // STEP, last // STEP + 1)
        places = [here + self.way * lag for lag in lags]
        marks = list(accumulate(map(mul, dull, dull), initial=0))
        match = [
            (2 * math.sumprod(one, dull[p : p + size]) + 1)
            / (marks[p + size] - marks[p] + marks[here + size] - marks[here] + 1)
            for p in places
        ]
        ends = [-math.inf, *match, -math.inf]
        peaks = [n for n, now in enumerate(match) if ends[n] <= now >= ends[n + 2] and now >= least]
        return [lags[n] * STEP for n in sorted(peaks, key=match.__getitem__)[-PEAKS:]]

    def best(self, most: int, least: float) -> tuple[int, float, float] | None:
        """The lag, up to ``most``, at which the joint is least heard, and how alike the places are."""
        last = min(most, LONGEST, self.reach())
        if last < SHORTEST:
            return None
        if self.energy[-1] < QUIET * QUIET * len(self.mono):
            return last, 1.0, 1.0
        near = {
            lag
            for peak in self.candidates(last, least)
            for lag in range(max(peak - STEP, SHORTEST), min(peak + STEP, last) + 1)
        }
        if not near:
            return None
        found = {lag: self.alike(lag) for lag in near}
        lag = max(found, key=lambda lag: sum(found[lag]))
        return lag, *found[lag]


def splice(past: bytes, pcm: bytes, longer: bool, most: int, forced: bool = False) -> bytes:
    """``pcm``, which follows ``past``, with up to ``most`` samples said twice, or left out. Unchanged when no
    joint is good enough; ``forced`` takes the best there is, but not over an attack either.
    To leave out, ``pcm`` must be longer than ``FADE`` by as much."""
    sound = array("h", past + pcm)
    at = len(past) // (2 * CHANNELS)
    if at < PAST or len(sound) // CHANNELS - at < FADE:
        return pcm
    most = min(most, len(sound) // CHANNELS - at - FADE) if not longer else most
    found = _Sound(list(map(add, sound[::2], sound[1::2])), at, -1 if longer else 1).best(
        most, -1.0 if forced else ALIKE - 0.1
    )
    if found is None or not (forced or (found[1] >= ALIKE and found[2] >= TREBLE)):
        return pcm
    return _joined(sound, at, at - found[0] if longer else at + found[0])


def _joined(sound: array, at: int, there: int) -> bytes:
    """What follows ``at``: a fade to what is ``there``, and on from there."""
    out = array("h", bytes(FADE * CHANNELS * 2))
    for channel in range(CHANNELS):
        one = sound[at * CHANNELS + channel : (at + FADE) * CHANNELS : CHANNELS]
        two = sound[there * CHANNELS + channel : (there + FADE) * CHANNELS : CHANNELS]
        out[channel::CHANNELS] = array(
            "h", [round(a + (b - a) * f) for a, b, f in zip(one, two, _FADING, strict=True)]
        )
    return (out + sound[(there + FADE) * CHANNELS :]).tobytes()


def quiet(pcm: bytes) -> bool:
    sound = array("h", pcm)
    mono = list(map(add, sound[::2], sound[1::2]))
    return math.sumprod(mono, mono) < QUIET * QUIET * len(mono)


def rejoin(first: bytes, rest: bytes) -> bytes:
    """``rest``, which comes some time after ``first``, begun with a fade from ``first`` where it is most
    like it, of the places not too late for a whole fade. ``rest`` as it is where there is none."""
    sound = array("h", first + rest)
    begin, last = len(first) // (2 * CHANNELS), len(sound) // CHANNELS - FADE
    if begin < FADE or last < begin:
        return rest
    look = _Sound(list(map(add, sound[::2], sound[1::2])), 0, 1)

    def alike(lag: int) -> float:
        return sum(look.alike(lag))

    near = max(range(begin, last + 1, STEP), key=alike)
    return _joined(sound, 0, max(range(max(near - STEP, begin), min(near + STEP, last) + 1), key=alike))


_FADING = [0.5 - math.cos(math.pi * (n + 0.5) / FADE) / 2 for n in range(FADE)]


class Splicer:
    """What goes to the sound server, packet by packet. While sound is to be left out one packet is kept
    back, because the two places may be 20 ms apart: there is too much in the server then anyway."""

    def __init__(self) -> None:
        self.kept = b""
        self._past = b""
        self._first = self._last = b""  # of the packets being left out

    def leave_out(self, pcm: bytes) -> None:
        self._last = pcm if self._first else b""
        self._first = self._first or pcm

    def rejoin(self, pcm: bytes) -> bytes:
        """``pcm``, or if packets before it were left out, what leads over to it from where the sound was,
        with some of the last of them if that makes the joint better."""
        if self._first:
            pcm = rejoin(self._first, self._last + pcm)
            self._first = self._last = b""
        return pcm

    def feed(self, pcm: bytes, silence: int, way: int, most: int, forced: bool) -> tuple[bytes, int]:
        """What to write now for the packet ``pcm``, after ``silence`` samples of nothing, and the samples
        it became longer or shorter by. ``way``: 1 longer, -1 shorter, 0 as it is; ``most`` samples."""
        kept, self.kept = self.kept, b""
        if silence:
            kept += bytes(silence * CHANNELS * 2)
        changed = 0
        if way > 0:
            joined = splice(self._recent(kept), pcm, True, most, forced)
            changed, pcm = len(joined) - len(pcm), joined
        elif way < 0 and not silence:
            joined = splice(self._recent(b""), kept + pcm, False, most) if kept else pcm
            changed = len(joined) - len(kept + pcm) if kept else 0
            if changed:
                kept, pcm = b"", joined
            else:
                self.kept, pcm = pcm, b""
        out = kept + pcm
        self._past = self._recent(out)
        return out, changed // (CHANNELS * 2)

    def _recent(self, more: bytes) -> bytes:
        return (self._past + more)[-PAST * CHANNELS * 2 :]
