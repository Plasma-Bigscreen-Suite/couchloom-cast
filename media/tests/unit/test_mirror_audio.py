"""The arithmetic of mirrored sound: level, stretching, and being in step with the picture."""

from __future__ import annotations

from array import array

import pytest

from couchloom_media import mirror_audio
from couchloom_media.mirror_audio import Level, LipSync, SenderClock, load_pulse, pulse_reachable, stretch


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


def test_the_level_is_steered_back_gently():
    level = Level()
    for _ in range(Level.SETTLE):
        assert level.correction(0.08) == 0  # finding out what is normal here
    assert level.reference == pytest.approx(0.08)
    assert level.correction(0.085) == 0
    assert [level.correction(0.11) for _ in range(40)][-1] == -Level.STEP  # filling up: shorter packets
    assert [level.correction(0.05) for _ in range(60)][-1] == Level.STEP
    assert level.correction(0.5) is None  # after a pause in the network: skip, never play late
    level.restart()
    assert level.correction(0.5) == 0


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
