"""Joints in mirrored sound, measured on generated programmes as a listener's stand-in: a joint stands
out when the spectrum changes more there than anywhere in the source around it. That happens at some
places without a joint too (about one in ten)."""

from __future__ import annotations

import cmath
import math
import random
from array import array
from collections.abc import Callable
from functools import cache
from itertools import pairwise

import pytest
from mirror_replay import Played, slowdown

from couchloom_media import mirror_splice
from couchloom_media.mirror_audio import FRAME_BYTES, RATE, Level
from couchloom_media.mirror_splice import (
    ATTACK,
    FADE,
    LONGEST,
    PAST,
    SHORTEST,
    Splicer,
    rejoin,
    splice,
)

LENGTH = 8 * RATE
CHORDS = [[130.81, 196, 261.63, 329.63, 493.88], [110, 164.81, 220, 261.63, 392]]


def tone(out: list[float], hertz: float, level: float, start: int, count: int, decay: float = 0.0) -> None:
    """Add a sine, by turning a pointer: ``math.sin`` for each sample would take seconds."""
    turn = cmath.exp(complex(-decay, 2 * math.pi * hertz) / RATE)
    pointer = cmath.rect(level, hertz)
    for i in range(start, min(start + count, len(out))):
        pointer *= turn
        out[i] += pointer.imag


def held() -> list[float]:
    out = [0.0] * LENGTH
    for hertz in (146.83, 185, 220, 277.18, 329.63, 415.3):
        for k in range(1, 6):
            tone(out, hertz * k, 1500 / k**1.5, 0, LENGTH)
    return out


def piano() -> list[float]:
    """Two notes' worth of strings for each note, with overtones a little off, as they are."""
    out = [0.0] * LENGTH
    for turn, chord in enumerate(CHORDS * 2):
        for hertz in chord:
            for k in range(1, 9):
                for apart in (1, 1.0007):
                    pitch = hertz * k * math.sqrt(1 + 4e-4 * k * k) * apart
                    tone(out, pitch, 1500 / k**1.3, turn * 2 * RATE, 3 * RATE, 0.5 + 0.35 * k)
    return out


def strings() -> list[float]:
    out = [0.0] * LENGTH
    for n, hertz in enumerate((196, 293.66, 440)):
        swing = 0.006 * hertz / (5 + 0.3 * n)
        for i in range(LENGTH):
            at = i / RATE
            phase = 2 * math.pi * (hertz * at - swing * math.cos(2 * math.pi * (5 + 0.3 * n) * at) / 6.28)
            out[i] += 1500 * (math.sin(phase) + math.sin(2 * phase) / 2 + math.sin(5 * phase) / 5)
    return out


HITS = range(RATE // 4, LENGTH, RATE // 4)


def drums() -> list[float]:
    """A click on every beat, a bass drum and a snare on every other one in turn."""
    rng, out = random.Random(4), [0.0] * LENGTH
    for n, hit in enumerate(HITS):
        for i in range(9600):
            if hit + i < LENGTH:
                at = i / RATE
                out[hit + i] += rng.gauss(0, 4000) * math.exp(-at * 150)
                if n % 4 == 0:
                    out[hit + i] += 15000 * math.sin(2 * math.pi * 55 * at) * math.exp(-at * 18)
                elif n % 4 == 2:
                    out[hit + i] += rng.gauss(0, 9000) * math.exp(-at * 30)
    return out


def speech() -> list[float]:
    """Vowels from pulses through two resonances, a hiss before each, a pause after."""
    rng, out = random.Random(5), [0.0] * LENGTH
    for word, begin in enumerate(range(0, LENGTH, RATE // 2)):
        ring = [(500 + 60 * (word % 4), 70), (1500 + 150 * (word % 5), 110), (2600, 160)]
        for i in range(3000):
            out[begin + i] += rng.gauss(0, 900) * math.sin(math.pi * i / 3000)
        pulse = begin + 3400
        while pulse < begin + 17000:
            loud = math.sin(math.pi * (pulse - begin - 3000) / 14500)
            for hertz, wide in ring:
                tone(out, hertz, 5000 * loud, pulse, 700, 3.14 * wide)
            pulse += round(RATE / (120 + 15 * math.sin(pulse / 9000)))
    return out


PROGRAMMES: dict[str, Callable[[], list[float]]] = {
    "held chord": held,
    "piano": piano,
    "strings": strings,
    "drums": drums,
    "speech": speech,
}


@cache
def programme(name: str) -> bytes:
    rng = random.Random(6)  # a noise of about a step, as a decoder leaves
    mono = [max(-32768, min(32767, round(v + rng.gauss(0, 0.7)))) for v in PROGRAMMES[name]()]
    return array("h", [v for v in mono for _ in "lr"]).tobytes()


SIZE, HOP = 512, 240
WINDOW = [0.5 - 0.5 * math.cos(2 * math.pi * n / SIZE) for n in range(SIZE)]
TURNS = [cmath.exp(-2j * math.pi * n / SIZE) for n in range(SIZE // 2)]


def spectrum(values: list[complex]) -> list[complex]:
    count = len(values)
    if count == 1:
        return values
    even, odd = spectrum(values[::2]), spectrum(values[1::2])
    odd = [o * TURNS[n * (SIZE // count)] for n, o in enumerate(odd)]
    return [e + o for e, o in zip(even, odd, strict=True)] + [e - o for e, o in zip(even, odd, strict=True)]


def onset(mono: array) -> float:
    """The most the spectrum rises from one 5 ms to the next, over all pitches."""
    before, most = None, 0.0
    for start in range(0, len(mono) - SIZE + 1, HOP):
        bins = spectrum([complex(v * w) for v, w in zip(mono[start : start + SIZE], WINDOW, strict=True)])
        now = [math.log10(abs(v) + 100) for v in bins[: SIZE // 2]]  # 100: a sine of one step of 16 bits
        if before is not None:
            most = max(most, sum(max(b - a, 0) for a, b in zip(before, now, strict=True)))
        before = now
    return most


def left(pcm: bytes) -> array:
    return array("h", pcm)[::2]


def part(pcm: bytes, start: int, stop: int) -> bytes:
    return pcm[start * FRAME_BYTES : stop * FRAME_BYTES]


def joints(pcm: bytes, longer: bool, forced: bool = False, every: int = 5113):
    """(where, the packet or packets there, what became of them) all through a programme."""
    size = FADE if longer else 2 * FADE
    for at in range(PAST + 9600, len(pcm) // FRAME_BYTES - 9600, every):
        here = part(pcm, at, at + size)
        yield at, here, splice(part(pcm, at - PAST, at), here, longer, LONGEST, forced)


@pytest.mark.parametrize("name", PROGRAMMES)
def test_joints_do_not_stand_out(name):
    pcm = programme(name)
    tried, joined, plain = 0, [], []  # the onset there, 1 being the strongest within 0.2 s
    for longer in (True, False):
        for at, here, there in joints(pcm, longer, every=1201 if name == "piano" else 5113):
            tried += 1
            if there is here:
                continue
            around = onset(left(part(pcm, at - 9600, at + 9600)))
            after = part(pcm, at + len(here) // FRAME_BYTES, at + 4800)
            whole = part(pcm, at - 960, at) + there + after
            joined.append(onset(left(part(whole, 0, 2880))) / around)
            plain.append(onset(left(part(pcm, at - 960 + 97, at + 1920 + 97))) / around)
    if name == "held chord":
        assert joined == []  # six notes that never match all at once: nothing is done
        return

    def over(onsets: list[float], limit: float) -> int:
        return sum(one > limit for one in onsets)

    assert len(joined) >= tried / 30  # several places a second
    # any match at all, over 7 ms, as it was until 2026-12-23: 60 % and 40 % of a piano, 80 % of strings
    assert over(joined, 1.25) <= max(over(plain, 1.25), len(joined) / 20)
    # a piano's sound is so steady that a third of its joints are its strongest onset, if only just
    assert over(joined, 1) <= max(over(plain, 1), len(joined) / (3 if name == "piano" else 8))


@pytest.mark.parametrize(("longer", "forced"), [(True, True), (True, False), (False, True), (False, False)])
def test_a_drum_is_never_heard_twice_or_lost(longer, forced):
    """Each hit at every place of a packet, as the most that is ever asked for would have it."""
    pcm = programme("drums")

    def hits(sound: bytes) -> int:
        """Milliseconds much stronger than those before, a few in a row being one hit."""
        mono, found = left(sound), []
        steps = [(b - a) ** 2 for a, b in pairwise(mono)]
        power = [sum(steps[n : n + 48]) for n in range(0, len(steps) - 47, 48)]
        for n in range(8, len(power)):
            strong = power[n] > 48 * 200**2 and power[n] > 6 * max(power[n - 8 : n - 1])
            if strong and not (found and n - found[-1] < 5):
                found.append(n)
        return len(found)

    size, joined = FADE if longer else 2 * FADE, 0
    for hit in HITS[4:12]:
        for place in range(-LONGEST - 480, size + 480, 96):
            at = hit - place
            here = part(pcm, at, at + size)
            there = splice(part(pcm, at - PAST, at), here, longer, LONGEST, forced)
            before, after = part(pcm, at - 2880, at), part(pcm, at + size, at + size + 960)
            joined += there is not here
            assert hits(before + there + after) == hits(before + here + after)
    assert joined > 20


def test_a_whole_programme_at_a_phones_own_timing():
    """Every kind of sound, while the phone slows down by 60 ms and recovers: no gap, few joints, and
    each of them good, but for those that a gap was the alternative to."""
    pcm = b"".join(programme(name) for name in PROGRAMMES)
    played = Played(slowdown(150), sound=pcm)
    splices = played.level.splices
    assert played.gaps == [] and played.level.gaps == 0 and played.left_out == 0
    assert played.off_pitch() < 0.0005
    assert 4 <= len(played.joints) <= 20 and splices["forced"] <= 4
    assert sum(joint.forced for joint in played.joints) == splices["forced"]
    times = [at for at, _ in played.splices]
    assert max(sum(0 <= b - a < 5 for b in times) for a in times) <= 7  # spread, not in a bunch
    assert min(b - a for a, b in pairwise(times)) > 0.15
    # and what is played is all of it, but for the joints and the clock
    moved = sum(joint.longer for joint in played.joints) + sum(played.changes)
    assert len(played.written) // FRAME_BYTES == round(Level.START * RATE) + 150 * RATE + moved


@pytest.fixture(scope="module")
def calm():
    return Played(slowdown(75), block=256)


@pytest.mark.parametrize(("name", "cut"), [("speech", 0), ("piano", 1), ("held chord", 1), ("drums", 0)])
def test_a_second_without_time_is_made_good_within_ten(name, cut, calm):
    """The TV's own work took the player's time (loopback, 2026-12-23): a dozen gaps and more, and the
    sound 0.2 to 0.3 s late, of which most was still there seven minutes later."""
    busy = (30.0, 31.0, 0.0325)
    played = Played(slowdown(75), slow=[busy], block=256, sound=programme(name))

    def late(at: float) -> float:
        """Against the same time without the disturbance."""
        return played.mean(at, at + 1) - calm.mean(at, at + 1)

    assert len(played.gaps) > 10 and played.level.gaps > 10
    assert played.level.silent == pytest.approx(sum(length for _, length in played.gaps), abs=0.01)
    assert not any(played.silence)  # none from the player: the sound was there
    assert late(32) > 0.2
    assert max(late(at) for at in range(41, 74)) < 0.1
    after = [joint for (at, _), joint in zip(played.splices, played.joints, strict=True) if at > 31]
    assert not any(joint.forced for joint in after if joint.longer < 0 or joint.at < 45 * RATE)
    assert len({place for _, place in played.cuts}) == cut  # in one piece, where there are no good places
    assert played.level.heaped is False


@pytest.mark.parametrize("busy", [False, True])
@pytest.mark.parametrize("stop", [0.5, 1.0, 2.0, 3.0])
def test_after_a_stop_the_sound_is_soon_as_early_as_before(stop, busy):
    """The receiver stood still for 1 and 2 s: 0.1 to 0.5 s later for the whole minute after, and 89 and 254
    forced joints (Pixel, 2026-12-26). libpulse's clock had run on, and the server seemed nearly empty."""
    rng = random.Random(5)
    freezes = [(at + rng.random(), rng.uniform(0.02, 0.09)) for at in range(20, 70)] if busy else []
    load = {
        "block": 256,
        "device": 0.04,
        "noise": 0.002,
        "sound": programme("speech"),
        "held": [(at, at + seconds) for at, seconds in freezes],
        "slow": [(20, 70, 0.008)] if busy else [],
    }
    usual, played = (Played(slowdown(70), stopped=s, **load) for s in ([], [(30.0, 30.0 + stop)]))
    after = 30 + int(stop) + 1
    late = [played.mean(at, at + 1) - usual.mean(at, at + 1) for at in range(after, 69)]
    assert max(late[5:]) < 0.1 and max(late) < 0.2
    forced = [at for (at, _), joint in zip(played.splices, played.joints, strict=True) if joint.forced]
    assert sum(at > 30 for at in forced) <= 4
    assert played.level.floor == pytest.approx(0.04, abs=0.005)  # it is the same output
    assert 1 <= played.level.gaps <= len(played.gaps) + 1
    assert played.level.silent == pytest.approx(sum(length for _, length in played.gaps), abs=0.015)


def test_a_stop_hardly_longer_than_the_buffer_is_a_gap_and_not_another_output():
    for stop in (0.14, 0.144, 0.148, 0.155, 0.17):
        played = Played(slowdown(45), block=256, device=0.04, noise=0.002, stopped=[(30.0, 30.0 + stop)])
        assert len(played.gaps) >= played.level.gaps and played.level.floor == pytest.approx(0.04, abs=0.005)
        assert played.level.silent <= sum(length for _, length in played.gaps) + 0.01


def test_what_piled_up_during_a_stop_is_left_out_in_one_piece():
    played = Played(slowdown(60), block=256, device=0.04, sound=programme("drums"), stopped=[(30.0, 32.0)])
    assert played.skipped > 70  # what the player has no room for
    assert len({place for _, place in played.cuts}) == 1 and played.cuts[-1][0] < 32.2


def test_silence_is_where_sound_is_left_out_first():
    pcm = programme("held chord")[: 2 * RATE * FRAME_BYTES] + bytes(6 * RATE * FRAME_BYTES)
    played = Played(slowdown(60), slow=[(26.0, 27.0, 0.0325)], block=256, sound=pcm)
    joints = [at for at, joined in played.splices if joined < 0 and 27 < at < 40]
    assert len(joints) >= 8 and joints[-1] - joints[0] < 1.5 and played.left_out == 0


@pytest.mark.parametrize("name", PROGRAMMES)
def test_a_long_cut_does_not_stand_out_either(name):
    """0.28 s left out at once: without the fade each such cut in a chord is a click."""
    pcm, gone = programme(name), 14 * FADE
    clear = plain = tried = 0
    for at in range(PAST + 9600, len(pcm) // FRAME_BYTES - gone - 9600, 10007):
        before, after = part(pcm, at - FADE, at), part(pcm, at + gone + FADE, at + gone + 2 * FADE)
        rest = part(pcm, at + gone, at + gone + FADE)
        there = rejoin(part(pcm, at, at + FADE), part(pcm, at + gone - FADE, at + gone) + rest)
        around = max(onset(left(part(pcm, one, one + 9600))) for one in (at - 9600, at + gone))
        tried += 1
        clear += onset(left(before + there + after)) > 1.25 * around
        plain += onset(left(before + rest + after)) > 1.25 * around
    assert clear <= tried / (4 if name == "drums" else 6)  # which may resume within a hit
    if name in ("held chord", "piano", "strings"):
        assert plain > tried / 2


def sound(wave, count: int = PAST + 2 * FADE) -> bytes:
    return array("h", [round(wave(i)) for i in range(count) for _ in "lr"]).tobytes()


@pytest.mark.parametrize("hertz", [110, 440, 3000])
@pytest.mark.parametrize("longer", [True, False])
def test_a_tone_is_joined_without_a_seam(hertz, longer):
    pcm = sound(lambda i: 8000 * math.sin(2 * math.pi * hertz * i / RATE))
    here = part(pcm, PAST, PAST + 2 * FADE)
    there = splice(part(pcm, 0, PAST), here, longer, LONGEST)
    samples = len(there) // FRAME_BYTES - 2 * FADE
    assert SHORTEST <= (samples if longer else -samples) <= (LONGEST if longer else FADE)
    assert abs(samples * hertz / RATE - round(samples * hertz / RATE)) < 0.07  # whole periods
    out = left(part(pcm, 0, PAST) + there)
    steepest = 8000 * 2 * math.pi * hertz / RATE
    assert max(abs(b - a) for a, b in pairwise(out)) < steepest * 1.05 + 2
    assert out[-1] == left(pcm)[-1]


@pytest.mark.parametrize("packets", [1, 2, 9])
def test_packets_left_out_of_a_tone_leave_no_seam(packets):
    pcm = sound(lambda i: 8000 * math.sin(2 * math.pi * 440 * i / RATE), 14 * FADE)
    splicer, at = Splicer(), 3 * FADE
    assert splicer.rejoin(part(pcm, 0, at)) == part(pcm, 0, at)  # nothing is missing
    for n in range(packets):
        splicer.leave_out(part(pcm, at + n * FADE, at + (n + 1) * FADE))
    gone = at + packets * FADE
    there = splicer.rejoin(part(pcm, gone, gone + FADE))
    assert FADE <= len(there) // FRAME_BYTES <= 2 * FADE
    out = left(part(pcm, 0, at) + there + part(pcm, gone + FADE, 14 * FADE))
    limit = 8000 * 2 * math.pi * 440 / RATE * (1.05 if packets > 1 else 2) + 2  # one: no choice of place
    assert max(abs(b - a) for a, b in pairwise(out)) < limit
    assert splicer.rejoin(part(pcm, 0, FADE)) == part(pcm, 0, FADE)  # once


def test_what_is_too_short_for_a_fade_goes_on_without_one():
    pcm = sound(lambda i: i % 100)
    assert rejoin(part(pcm, 0, FADE - 1), part(pcm, 0, FADE)) == part(pcm, 0, FADE)
    assert rejoin(part(pcm, 0, FADE), part(pcm, 0, FADE - 1)) == part(pcm, 0, FADE - 1)


def test_where_no_place_is_like_another_nothing_is_done_unless_it_must_be():
    rng = random.Random(2)
    noise = sound(lambda i: rng.gauss(0, 3000))
    past, here = part(noise, 0, PAST), part(noise, PAST, PAST + FADE)
    assert splice(past, here, True, LONGEST) is here
    assert len(splice(past, here, True, LONGEST, forced=True)) > len(here)
    assert splice(past[4:], here, True, LONGEST, forced=True) is here  # not enough was played yet
    assert splice(past, here[4:], True, LONGEST, forced=True) == here[4:]  # nor in a shorter packet
    assert splice(past, here, True, SHORTEST - 1, forced=True) is here


def test_in_silence_as_much_as_is_wanted_goes():
    silent = bytes((PAST + 2 * FADE) * FRAME_BYTES)
    past, here = part(silent, 0, PAST), part(silent, PAST, PAST + 2 * FADE)
    assert len(splice(past, here, True, 1000)) - len(here) == 1000 * FRAME_BYTES
    assert len(here) - len(splice(past, here, False, LONGEST)) == FADE * FRAME_BYTES


def test_an_attack_is_not_a_voice():
    assert mirror_splice.ATTACK == ATTACK > 1  # in power: twice as loud within a millisecond
    pcm = programme("speech")
    assert sum(there is not here for _, here, there in joints(pcm, True)) > 10


def test_a_packet_is_kept_back_only_while_sound_is_to_be_left_out():
    rng = random.Random(3)
    packets = [part(sound(lambda i: rng.gauss(0, 3000), FADE), 0, FADE) for _ in range(6)]
    splicer = Splicer()
    assert splicer.feed(packets[0], 0, 0, 0, False) == (packets[0], 0)
    assert splicer.feed(packets[1], 0, -1, LONGEST, False) == (b"", 0)
    assert splicer.feed(packets[2], 0, -1, LONGEST, False) == (packets[1], 0)  # no good place
    assert splicer.feed(packets[3], 0, 1, LONGEST, False) == (packets[2] + packets[3], 0)
    assert splicer.kept == b""
    splicer.feed(packets[4], 0, -1, LONGEST, False)
    assert splicer.feed(packets[5], 3, -1, LONGEST, False) == (packets[4] + bytes(12) + packets[5], 0)
