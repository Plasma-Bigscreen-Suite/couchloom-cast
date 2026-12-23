"""The arithmetic of mirrored sound: level, stretching, and being in step with the picture."""

from __future__ import annotations

import json
import random
from array import array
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
    load_pulse,
    pulse_reachable,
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

    def __init__(self, arrivals, held=(), *, device=0.0, ppm=0.0, moved=None):
        """``held``: when the player's thread did not run. ``device``: the output's own latency, and
        ``moved`` (when, new latency) another one's. ``ppm``: how much faster the TV's clock is."""
        self.level = level = Level()
        self.gaps: list[tuple[float, float]] = []  # when, how long
        self.changes: list[int] = []
        self.levels: list[tuple[float, float]] = []
        self.left_out = 0
        now, end, held, waiting = 0.0, None, list(held), 0
        for n, arrival in enumerate(arrivals):
            now = max(now, arrival)
            for start, stop in held:
                if start <= now < stop:
                    now = stop
            while waiting < len(arrivals) and arrivals[waiting] <= now:
                waiting += 1
            if moved and now >= moved[0]:
                device = moved[1]
            latency = device + max((end or now) - now, 0.0)
            plan = level.plan(latency, (waiting - n - 1) * 0.02, now, 0.02)
            if plan is None:
                self.left_out += 1
                continue
            silence, change = plan
            if end is not None and now > end:
                self.gaps.append((now, now - end))
            end = max(end or now, now) + (silence + 0.02 + change / RATE) / (1 + ppm / 1e6)
            self.changes.append(change)
            self.levels.append((now, end - now))
            now = max(now, end - CAPACITY)  # the write blocks while the server is full

    def mean(self, start: float, stop: float = 1e9) -> float:
        return fmean(level for at, level in self.levels if start <= at < stop)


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
    assert played.mean(30) < 0.125  # it was 140 ms, with gaps


def test_a_quiet_link_gets_a_short_buffer():
    played = Played(steady(120))
    assert played.gaps == [] and played.mean(0, 5) > 0.1 and played.mean(100) < 0.065
    assert not any(played.changes[-1000:])  # and then it is left alone


@pytest.mark.parametrize("ppm", [300, -300])
def test_clocks_that_drift_apart_are_followed(ppm):
    played = Played(steady(900), ppm=ppm)  # 270 ms in all
    assert played.gaps == [] and played.left_out == 0
    assert 0.03 < played.mean(800) < 0.08


def test_a_pause_of_the_network_is_not_played_late():
    arrivals = [max(at, 22.0) if at >= 20 else at for at in steady(60)]
    played = Played(arrivals)
    assert len(played.gaps) == 1 and played.level.gaps == 1  # the pause itself
    assert 1.5 < played.left_out * 0.02 < 2.0  # one cut, a second later
    assert played.mean(24, 26) < 0.15


def test_a_network_that_gets_worse_gets_more():
    arrivals = [at + (0.13 if at > 30 and n % 100 == 0 else 0) for n, at in enumerate(steady(120))]
    played = Played(sorted(arrivals))
    assert len(played.gaps) <= 2 and all(at < 60 for at, _ in played.gaps)


def test_a_server_that_is_full_is_not_given_longer_packets():
    level = Level()
    level.plan(0.0, 0.0, 0.0, 0.02)
    for n in range(1, 60):
        level.plan(0.12, 0.0, n * 0.02, 0.02)
    assert level.floor is not None
    level.floor = 0.12  # nothing to spare
    assert level.plan(0.14, 0.0, 1.2, 0.02)[1] == 1
    assert level.plan(0.14, 0.04, 1.22, 0.02)[1] == 0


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
    return lip


def test_pictures_wait_for_the_sound_but_not_for_long():
    lip = LipSync()
    lip.picture_ready(1, 1.0)  # no report yet: nothing is known, nothing is held
    lip.sound_heard(1, 1.0)
    assert lip.lag is None and lip.offset is None and lip.hold == 0
    lip = sync(0.05, 0.09)
    assert lip.offset == pytest.approx(0.02) and lip.hold == 0  # close enough
    lip = sync(0.05, 0.13)
    assert lip.lag == pytest.approx(0.06) and lip.hold == pytest.approx(0.02)
    assert lip.offset == pytest.approx(lip.TOLERANCE)
    lip = sync(0.05, 0.60)
    assert lip.hold == pytest.approx(0.03)  # a slow Bluetooth speaker: the picture does not lag for it
    assert lip.offset == pytest.approx(0.50)
    assert sync(0.3, 0.1).offset == pytest.approx(-0.22)
    lip.sound_ended()
    assert lip.hold == 0 and lip.offset is None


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
        assert lip.offset == pytest.approx(0.04, abs=0.001)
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
