"""The arithmetic of mirrored sound: level, stretching, and being in step with the picture."""

from __future__ import annotations

import math
import random
from array import array
from itertools import accumulate, product
from statistics import fmean

import pytest
from mirror_replay import TAKES, Played, phone_trace, slowdown, steady

from couchloom_media import mirror_audio
from couchloom_media.mirror_audio import (
    RATE,
    Level,
    LipSync,
    SenderClock,
    SoundDelay,
    load_pulse,
    pulse_reachable,
    stretch,
)
from couchloom_media.mirror_video import PictureQueue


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


@pytest.mark.parametrize("device", [0.0, 0.04])
def test_a_real_phones_sound_plays_without_a_gap_at_its_own_pitch(device):
    arrivals, held = phone_trace()
    played = Played(arrivals, held, device=device)
    assert played.gaps == [] and played.level.gaps == 0 and played.left_out == 0
    assert played.level.floor == pytest.approx(device, abs=0.005)
    assert max(map(abs, played.changes)) == 1  # a sample in 960: 1.8 cents; 5 can be heard
    assert abs(sum(played.changes)) / (len(arrivals) * 960) < 0.0005
    assert sum(map(bool, played.changes)) < len(arrivals) / 2  # not at the limit all the time
    assert played.mean(30) < 0.17  # its latest packets are 85 ms late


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


def test_more_than_half_a_second_too_much_is_left_out_at_once():
    arrivals = [at if n < 1500 else at - 0.6 if n > 1530 else 30.0 for n, at in enumerate(steady(60))]
    played = Played(arrivals)
    assert played.gaps == [] and played.level.gaps == 0 and played.left_out > 20
    assert max(at for at, _ in played.cuts) < 32.5 and played.mean(33) < 0.15


def test_another_output_right_after_a_gap_is_known_as_one():
    arrivals = [at + (0.2 if 1500 <= n < 1510 else 0) for n, at in enumerate(steady(60))]
    played = Played(sorted(arrivals), moved=(30.7, 0.08))
    assert played.level.floor == pytest.approx(0.08, abs=0.01) and played.level.gaps == 1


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


@pytest.mark.parametrize("noise", [0.0, 0.003])
def test_a_gap_of_one_block_is_counted(noise):
    """5 ms of silence, and the statistics said 0 (loopback on the TV, 2026-12-23)."""
    blocks = set()
    for late in range(30, 90, 4):  # ms, one packet
        arrivals = accumulate((n / 50 + (late / 1000 if n == 1000 else 0) for n in range(1500)), max)
        played = Played(list(arrivals), block=256, noise=noise)
        silent = sum(length for _, length in played.gaps)
        assert played.level.gaps == len(played.gaps) <= 1
        assert played.level.silent == pytest.approx(silent, abs=0.001 + noise)
        blocks.add(round(silent * RATE / 256))
    assert {0, 1, 2} <= blocks and max(blocks) > 5


def test_what_a_clock_that_is_known_to_a_block_shows_of_a_gap():
    """A Pixel's session: 5 ms of silence were not counted, 11 ms were (2026-12-25). Two blocks always are,
    one may be missed, and the silence is said too short by a block for each gap at most."""
    counted = {0: [], 1: [], 2: []}
    for late, part in product(range(30, 70, 2), (-1, -0.5, 0, 0.5, 1)):  # ms; of a block
        arrivals = accumulate((n / 50 + (late / 1000 if n == 1000 else 0) for n in range(1100)), max)
        played = Played(list(arrivals), block=256, noise=0.001, astray=part * 256 / RATE)
        silent = sum(length for _, length in played.gaps)
        counted[min(round(silent * RATE / 256), 2)].append(played.level.gaps)
        assert played.level.silent == pytest.approx(silent, abs=played.block + 0.002)
    assert set(counted[0]) == {0} and set(counted[2]) == {1}
    assert set(counted[1]) == {0, 1}  # what is missed is the clock's: not a limit to tune


@pytest.mark.parametrize("noise", [0.003, 0.007])
def test_a_latency_that_swings_is_not_a_gap(noise):
    played = Played(slowdown(300), noise=noise, block=256)
    assert played.gaps == [] and played.level.gaps == 0 and played.level.silent == 0


def test_a_latency_that_could_not_be_read_during_a_gap_does_not_hide_it():
    """The next one that could be is far off: that is the gap, not another output."""
    arrivals = list(accumulate((n / 50 + (0.09 if n == 2000 else 0) for n in range(3000)), max))
    played = Played(arrivals, block=256, stale=[(n, 0.006) for n in range(2000, 2003)])
    assert len(played.gaps) == 1 and played.level.gaps == 1
    assert played.level.floor == pytest.approx(0, abs=0.005)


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
    assert played.mean(2, 3) > 0.17 and played.mean(9) < 0.08
    assert all(joined < 0 for _, joined in played.splices)


def test_a_phone_that_slows_down_is_followed_before_the_sound_runs_out():
    """A Pixel 10 while it scrolls: each packet 60 ms later than before within five seconds, and jitter."""
    rng = random.Random(4)
    quiet = 4500  # packets: nothing is left of what the start had to spare
    lateness = [
        0.06 * min(max((n - quiet) / 250, 0), 1) + rng.random() * (0.03 if n > quiet else 0.004)
        for n in range(quiet + 3000)
    ]
    played = Played([n / 50 + late for n, late in enumerate(lateness)])
    assert played.gaps == [] and played.level.gaps == 0 and not any(played.silence)
    assert played.mean(80, 90) < 0.07
    assert 3 <= sum(joined > 0 and 90 <= at < 97 for at, joined in played.splices) <= 8


@pytest.mark.parametrize(("takes", "forced"), [(0.25, 5), (TAKES, 9)])
def test_sound_is_left_out_only_when_there_was_too_much_for_a_minute(takes, forced):
    """What the network took once it takes again: with 15 s this was a joint every four seconds."""
    played = Played(slowdown(660), takes=takes)
    splices = played.level.splices
    assert played.gaps == [] and played.level.gaps == 0 and played.left_out == 0
    assert splices["removed"] == sum(joined < 0 for _, joined in played.splices)
    assert splices["repeated"] == sum(joined > 0 for _, joined in played.splices)
    assert splices["removed"] + splices["repeated"] < 40 and splices["forced"] <= forced
    assert played.off_pitch() < 0.0005 and played.mean(20) < 0.2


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
    assert lip.lag == pytest.approx(0.04) and lip.hold == pytest.approx(0.005)
    lip = sync(0.05, 0.08)
    assert lip.offset == pytest.approx(0.03) and lip.hold == 0  # close enough
    lip = sync(0.05, 0.13)
    assert lip.lag == pytest.approx(0.08) and lip.hold == pytest.approx(0.045)
    assert lip.offset == pytest.approx(lip.BEHIND)
    lip = sync(0.05, 0.60)
    assert lip.hold == lip.MAX_HOLD  # a slow Bluetooth speaker: the picture does not lag for it
    assert lip.offset == pytest.approx(0.40)
    assert sync(0.3, 0.1).offset == pytest.approx(-0.2)
    lip.sound_ended()
    assert lip.hold == 0 and lip.offset is None


def test_the_offset_is_measured_where_the_window_took_the_picture():
    """What the pictures were meant to be held for does not count, only when they were taken."""
    lip = sync(0.05, 0.13)
    for n in range(200):
        lip.picture_shown(90000 * n, n + 0.12)  # the window was slow
    assert lip.hold == pytest.approx(0.045) and lip.offset == pytest.approx(0.01, abs=0.001)


def test_the_time_in_the_receiver_is_followed_within_a_second():
    """The figure is the buffer's: when that comes down after the start, so does it."""
    delay = SoundDelay()
    for n in range(100):
        delay.arrived(960 * n, n / 50)
        delay.heard(960 * n, n / 50 + (0.22 if n < 50 else 0.07))
    assert delay.seconds == pytest.approx(0.07, abs=0.002)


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


@pytest.mark.parametrize("fps", [60, 30, 15])
def test_no_more_pictures_wait_than_the_queue_holds(fps):
    lip, due = sync(0.05, 0.60), []
    for n in range(1, 10 * fps):
        due.append(lip.picture_ready(90000 * n // fps, 0.05 + n / fps) - 0.05 - n / fps)
    assert due[-1] == pytest.approx(lip.MAX_HOLD) and due == pytest.approx(sorted(due))
    assert lip.MAX_HOLD * fps < PictureQueue.LONGEST


def test_a_still_screen_does_not_move_the_sound():
    """One picture a second while the sound flows, then motion: the same step, and no picture lost."""
    lip = sync(0.05, 0.13)
    for second in range(60):
        lip.picture_ready(90000 * second, second + 0.05)
        for packet in range(50):
            at = second + packet / 50
            lip.sound_heard(int(at * 48000), at + 0.13)
        assert lip.lag - lip.hold == pytest.approx(lip.BEHIND, abs=0.001)
    for n in range(30):
        at = 60 + n / 30 + 0.05
        assert lip.picture_ready(90000 * 60 + 3000 * n, at) - at == pytest.approx(0.045, abs=0.001)


def test_measured_delays_are_smoothed_and_follow_a_jump():
    lip = sync(0.05, 0.13)
    lip.sound_heard(0, 0.25)
    assert lip.lag == pytest.approx(0.092)
    lip.sound_heard(0, 5.0)  # the phone's clock was set: start again
    assert lip.lag == pytest.approx(5 - 0.05)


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
