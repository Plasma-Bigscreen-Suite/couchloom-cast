"""The arithmetic of mirrored sound: level, stretching, and being in step with the picture."""

from __future__ import annotations

import json
import math
import random
from array import array
from itertools import accumulate, pairwise
from pathlib import Path
from statistics import fmean

import pytest

from couchloom_media import mirror_audio
from couchloom_media.mirror_audio import (
    CAPACITY,
    RATE,
    Level,
    LipSync,
    SenderClock,
    SoundDelay,
    load_pulse,
    pulse_reachable,
    splice,
    stretch,
)


def test_stretching_keeps_the_ends_and_the_channels_apart():
    pcm = array("h", [n for i in range(960) for n in (i, -i)]).tobytes()
    for change in (3, -3):
        out = array("h", stretch(pcm, change))
        assert len(out) == 2 * (960 + change)
        assert out[0] == 0 and out[-2] == 959 and out[-1] == -959
        assert all(left == -right for left, right in zip(out[::2], out[1::2], strict=True))
        steps = [b - a for a, b in zip(out[::2], out[2::2], strict=False)]
        assert min(steps) >= 0 and max(steps) <= 2  # smooth: no jump where samples were added
    assert stretch(pcm, 0) is pcm
    assert stretch(b"\0" * 4, 3) == b"\0" * 4  # one sample: nothing to interpolate


class Played:
    """The player and a sound server, by a clock of their own: what ``Level`` makes of arrivals."""

    BLOCK = 1024 / RATE  # what the TV's sound server takes at a time, or plays silence for

    def __init__(self, arrivals, held=(), *, device=0.0, ppm=0.0, moved=None, stale=(), wakes=0.0):
        """``held``: when the player's thread did not run. ``device``: the output's own latency, and
        ``moved`` (when, new latency) another one's. ``ppm``: how much faster the TV's clock is.
        ``stale``: (packet, seconds) that the process stood still for while it read the latency, which
        ``AudioPlayer`` then does not pass on.
        ``wakes``: how long the output takes to start."""
        self.level = level = Level()
        self.gaps: list[tuple[float, float]] = []  # when, how long
        self.silence: list[float] = []  # what the player itself put in, after the start
        self.changes: list[int] = []
        self.levels: list[tuple[float, float]] = []
        self.left_out = 0
        self.splices: list[tuple[float, int]] = []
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
            plan = level.plan(latency, (waiting - n - 1) * 0.02, now, 0.02)
            if plan is None:
                self.left_out += 1
                continue
            silence, change = plan
            if level.splice:  # a sound that always matches itself, after 9 ms
                self.splices.append((now, level.splice))
                change += level.splice * 432
                level.spliced(level.splice * 432)
            if n:
                self.silence.append(silence)
            if end is None:
                end = pull = began = now + wakes
            end += (silence + 0.02 + change / RATE) / (1 + ppm / 1e6)
            self.changes.append(plan[1])
            self.levels.append((now, end - now))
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


@pytest.mark.parametrize("device", [0.0, 0.04])
def test_a_real_phones_sound_plays_without_a_gap_at_its_own_pitch(device):
    trace = json.loads((Path(__file__).parents[1] / "data" / "phone-sound-arrivals.json").read_text())
    arrivals = [ms / 1000 for ms in trace["arrivals_ms"]]
    played = Played(arrivals, [(a / 1000, b / 1000) for a, b in trace["held_ms"]], device=device)
    assert played.gaps == [] and played.level.gaps == 0 and played.left_out == 0
    assert played.level.floor == pytest.approx(device, abs=0.005)
    assert max(map(abs, played.changes)) == 1  # a sample in 960: 1.8 cents; 5 can be heard
    assert abs(sum(played.changes)) / (len(arrivals) * 960) < 0.0005
    assert sum(map(bool, played.changes)) < len(arrivals) / 2  # not at the limit all the time
    assert played.mean(30) < 0.15


def phone_trace() -> tuple[list[float], list[tuple[float, float]]]:
    trace = json.loads((Path(__file__).parents[1] / "data" / "phone-sound-arrivals.json").read_text())
    return [ms / 1000 for ms in trace["arrivals_ms"]], [(a / 1000, b / 1000) for a, b in trace["held_ms"]]


def test_a_latency_that_could_not_be_read_changes_nothing():
    arrivals, held = phone_trace()
    stale = [(n, 0.058) for n in range(200, len(arrivals), 650)]
    played = Played(arrivals, held, stale=stale)
    assert played.gaps == [] and played.level.gaps == 0 and not any(played.silence)
    assert played.level.floor == pytest.approx(0, abs=0.005)


def test_an_eleven_minute_tone_keeps_its_pitch():
    """The phone's own arrivals, nine times over, on a TV whose clock is as far off as the phone's was."""
    arrivals, held = phone_trace()
    length = len(arrivals) * 0.02
    played = Played(
        [at + turn * length for turn in range(9) for at in arrivals],
        [(a + turn * length, b + turn * length) for turn in range(9) for a, b in held],
        ppm=160,
        stale=[(n, 0.058) for n in range(200, 9 * len(arrivals), 2000)],
    )
    assert played.gaps == [] and played.level.gaps == 0 and played.left_out == 0
    assert not any(played.silence) and played.off_pitch() < 0.0005


def test_a_quiet_link_gets_a_short_buffer():
    played = Played(steady(240))
    assert played.gaps == [] and played.mean(0, 3) > 0.1 and played.mean(8) < 0.075  # there within seconds
    assert played.gaps == [] and sum(map(abs, played.changes[-1000:])) < 100  # then it is nearly left alone


@pytest.mark.parametrize("ppm", [300, -300])
def test_clocks_that_drift_apart_are_followed(ppm):
    played = Played(steady(900), ppm=ppm)  # 270 ms in all
    assert played.gaps == [] and played.left_out == 0
    assert 0.04 < played.mean(800) < 0.09 and played.off_pitch() < 0.0005


def test_a_pause_of_the_network_is_not_played_late():
    arrivals = [max(at, 22.0) if at >= 20 else at for at in steady(60)]
    played = Played(arrivals)
    assert len(played.gaps) == 1 and played.level.gaps == 1  # the pause itself
    assert 1.5 < played.left_out * 0.02 < 2.1  # one cut, a second later
    assert played.mean(31) < 0.1  # and back to normal ten seconds later


def test_a_network_that_gets_worse_gets_more():
    arrivals = [at + (0.13 if at > 30 and n % 100 == 0 else 0) for n, at in enumerate(steady(120))]
    played = Played(sorted(arrivals))
    assert len(played.gaps) <= 2 and all(at < 60 for at, _ in played.gaps)


def test_a_server_that_is_full_is_not_given_longer_packets():
    for waiting, longer in ((0.0, True), (0.04, False)):
        level = Level()
        changes = [level.plan(0.115, waiting, n * 0.02, 0.02)[1] for n in range(60)]
        level.floor = 0.1  # nothing to spare
        for n in range(60, 1000):
            now = n * 0.02
            changes.append(level.plan(level._offset + level._written - now, waiting, now, 0.02)[1])
        assert any(change > 0 for change in changes) is longer
        assert min(changes) == 0


def test_a_sound_that_ran_out_gets_a_little_more_and_is_counted_once():
    arrivals = [at + (0.2 if 1500 <= n < 1510 else 0) for n, at in enumerate(steady(60))]
    played = Played(sorted(arrivals))
    assert len(played.gaps) == 1 and played.level.gaps == 1
    assert [silence for silence in played.silence if silence] == [Level.REFILL]


def test_a_slow_start_is_filled_by_the_clock():
    """The second packet comes after the head start has been played."""
    played = Played([0.0, *(0.3 + n / 50 for n in range(500))])
    assert played.silence[0] == Level.REFILL and played.level.gaps == 0
    assert played.level.floor == pytest.approx(0, abs=0.04) and len(played.gaps) == 1


@pytest.mark.parametrize("device", [0.0, 0.04])
def test_the_time_an_output_takes_to_start_is_not_its_latency(device):
    """Taken for latency it would stay in the buffer for the whole session."""
    played = Played(steady(60), wakes=0.13, device=device)
    assert played.gaps == [] and played.level.gaps == 0 and not any(played.silence)
    assert device - 0.001 <= played.level.floor < device + 0.035


def test_a_phone_whose_first_packets_are_late_is_there_within_seconds():
    """The 0.04 % alone needed five minutes for this."""
    arrivals = [max(0.1 * (1 - n / 200), 0) + at for n, at in enumerate(steady(60))]
    played = Played(arrivals)
    assert played.gaps == [] and played.left_out == 0 and played.off_pitch() < 0.0005
    assert played.mean(2, 4) > 0.17 and played.mean(9) < 0.08
    assert {way for _, way in played.splices} == {-1}


def test_a_phone_that_slows_down_is_followed_before_the_sound_runs_out():
    """A Pixel 10 while it scrolls: each packet 60 ms later than before within five seconds, and jitter."""
    rng = random.Random(4)
    lateness = [0.06 * min(max((n - 1000) / 250, 0), 1) + rng.random() * 0.03 for n in range(4000)]
    played = Played([n / 50 + late for n, late in enumerate(lateness)])
    assert played.gaps == [] and played.level.gaps == 0 and not any(played.silence)
    assert any(way == 1 and 18 < at < 27 for at, way in played.splices)


def sound(wave) -> bytes:
    return array("h", [round(wave(i)) for i in range(960) for _ in "lr"]).tobytes()


@pytest.mark.parametrize("hertz", [110, 440, 3000])
@pytest.mark.parametrize("longer", [True, False])
def test_periods_are_taken_out_and_repeated_without_a_seam(hertz, longer):
    def wave(i):
        return 8000 * math.sin(2 * math.pi * hertz * i / RATE)

    pcm = sound(wave)
    out = array("h", splice(pcm, longer, 0.85))[::2]
    samples = len(out) - 960
    assert 100 < (samples if longer else -samples) <= 480
    assert abs(samples * hertz / RATE - round(samples * hertz / RATE)) < 0.05  # whole periods
    assert out[0] == 0 and out[-1] == array("h", pcm)[-1]
    steepest = 8000 * 2 * math.pi * hertz / RATE
    assert max(abs(b - a) for a, b in pairwise(out)) < steepest * 1.05 + 2


def test_a_sound_that_does_not_match_itself_is_left_alone_unless_it_must_be():
    rng = random.Random(2)
    noise = sound(lambda i: rng.gauss(0, 3000))
    assert splice(noise, False, 0.85) is noise
    assert len(splice(noise, True, -1.0)) > len(noise)
    assert len(splice(bytes(len(noise)), False, 0.85)) == len(noise) - 480 * 4  # silence: as much as goes
    late = sound(lambda i: 3000 if i > 900 else 0)  # nothing to compare where it is looked for
    assert splice(late, False, 0.85) is late
    assert splice(noise[:400], True, -1.0) == noise[:400]  # not a whole packet


def test_treble_is_kept_where_a_sample_is_added():
    tone = [round(10000 * math.sin(2 * math.pi * 10000 * i / RATE)) for i in range(960)]
    out = array("h", stretch(array("h", [v for v in tone for _ in "lr"]).tobytes(), 1))[::2]
    middle = [v * v for v in out[440:520]]  # where every sample falls between two
    assert math.sqrt(fmean(middle)) > 0.9 * 10000 / math.sqrt(2)  # straight lines leave 0.79


def test_an_output_with_another_latency_is_not_taken_for_sound():
    played = Played(steady(60), moved=(20, 0.2))  # a Bluetooth speaker was connected
    assert played.level.floor == pytest.approx(0.2, abs=0.01)
    assert played.gaps == [] and played.left_out == 0


def test_a_senders_clock_follows_its_reports():
    clock = SenderClock(90000)
    assert clock.captured(5) is None
    clock.report(1000 << 32, 4_294_967_290)
    assert clock.captured(None) is None
    assert clock.captured(4_294_967_290 - 90000) == pytest.approx(999)
    assert clock.captured(89994) == pytest.approx(1001)  # past the wrap


def sync(picture: float, sound: float) -> LipSync:
    """``picture`` and ``sound``: seconds from capture to ready and to heard."""
    lip = LipSync()
    lip.video.report(1000 << 32, 0)
    lip.audio.report(1000 << 32, 0)
    lip.picture_ready(0, picture)
    lip.sound_heard(0, sound)
    lip.picture_shown(0, picture + lip.hold)
    return lip


def test_pictures_wait_for_the_sound_but_not_for_long():
    lip = LipSync()
    lip.picture_ready(1, 1.0)  # no report yet: nothing is known, nothing is held
    lip.picture_shown(1, 1.0)
    lip.sound_heard(1, 1.0)
    assert lip.lag is None and lip.offset is None and lip.hold == 0
    lip = sync(0.05, 0.09)
    assert lip.offset == pytest.approx(0.04) and lip.hold == 0  # close enough
    lip = sync(0.05, 0.13)
    assert lip.lag == pytest.approx(0.06) and lip.hold == pytest.approx(0.02)
    assert lip.offset == pytest.approx(lip.TOLERANCE + lip.DISPLAY)
    lip = sync(0.05, 0.60)
    assert lip.hold == pytest.approx(0.03)  # a slow Bluetooth speaker: the picture does not lag for it
    assert lip.offset == pytest.approx(0.52)
    assert sync(0.3, 0.1).offset == pytest.approx(-0.2)
    lip.sound_ended()
    assert lip.hold == 0 and lip.offset is None


def test_the_offset_is_measured_where_the_window_took_the_picture():
    """What the pictures were meant to be held for does not count, only when they were taken."""
    lip = sync(0.05, 0.13)
    for n in range(200):
        lip.picture_shown(90000 * n, n + 0.12)  # the window was slow
    assert lip.hold == pytest.approx(0.02) and lip.offset == pytest.approx(0.01, abs=0.001)


def test_how_long_sound_is_in_the_receiver():
    delay = SoundDelay()
    delay.heard(None, 1.0)
    delay.heard(960, 1.0)  # its arrival was not seen
    assert delay.seconds is None
    for n in range(500):
        delay.arrived(960 * n, n / 50)
        delay.arrived(960 * n, n / 50 + 0.01)  # sent again: the first one counts
        if n >= 5:
            delay.heard(960 * (n - 5), (n - 5) / 50 + 0.11)
    assert delay.seconds == pytest.approx(0.11) and len(delay._arrived) == 5
    for n in range(1000, 2000):  # nothing is played: nothing piles up
        delay.arrived(960 * n, n / 50)
    assert len(delay._arrived) == SoundDelay.KEEP
    delay.ended()
    assert delay.seconds is None


@pytest.mark.parametrize(("fps", "longest"), [(60, 0.015), (30, 0.03), (15, 0.06)])
def test_holding_a_picture_never_drops_the_next(fps, longest):
    lip = sync(0.05, 0.60)
    for n in range(1, 100):
        lip.picture_ready(90000 * n // fps, 0.05 + n / fps)
    assert lip.hold == pytest.approx(longest, rel=0.01)


def test_a_still_screen_does_not_move_the_sound():
    """One picture a second while the sound flows, then motion: the same step, and no picture lost."""
    lip = sync(0.05, 0.13)
    for second in range(60):
        lip.picture_ready(90000 * second, second + 0.05)
        for packet in range(50):
            at = second + packet / 50
            lip.sound_heard(int(at * 48000), at + 0.13)
        assert lip.lag - lip.hold == pytest.approx(0.04, abs=0.001)
    for n in range(30):
        lip.picture_ready(90000 * 60 + 3000 * n, 60 + n / 30 + 0.05)
        assert lip.hold < 1 / 30


def test_measured_delays_are_smoothed_and_follow_a_jump():
    lip = sync(0.05, 0.13)
    lip.sound_heard(0, 0.25)
    assert lip.lag == pytest.approx(0.072)
    lip.sound_heard(0, 5.0)  # the phone's clock was set: start again
    assert lip.lag == pytest.approx(5 - 0.05 - lip.DISPLAY)


def test_whether_there_is_a_sound_server(tmp_path, monkeypatch):
    monkeypatch.delenv("PULSE_SERVER", raising=False)
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    assert not pulse_reachable()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert not pulse_reachable()
    (tmp_path / "pulse").mkdir()
    (tmp_path / "pulse" / "native").touch()
    assert pulse_reachable()
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    monkeypatch.setenv("PULSE_SERVER", "unix:/run/flatpak/pulse/native")
    assert pulse_reachable()


def test_a_tv_without_the_sound_library(monkeypatch):
    def missing(name):
        raise OSError(name)

    monkeypatch.setattr(mirror_audio.ctypes, "CDLL", missing)
    assert load_pulse() is None
