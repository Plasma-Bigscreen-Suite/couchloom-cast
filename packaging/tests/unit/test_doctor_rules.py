"""The doctor's rules without the machine: what each answer of systemd and each date means."""

import datetime as dt
import os
from pathlib import Path

import couchloom_cast_doctor as doctor
import pytest


def test_a_finding_prints_its_advice_on_the_next_line():
    assert doctor.Finding("ok", "mpv is installed").line() == "ok    mpv is installed"
    assert doctor.Finding("fail", "Nothing listens", "Restart it").line() == (
        "fail  Nothing listens\n      → Restart it"
    )


def test_places_follow_the_xdg_folders():
    places = doctor.Places.from_env(
        {
            "HOME": "/srv/tv",
            "XDG_CONFIG_HOME": "/srv/tv/conf",
            "XDG_DATA_HOME": "/srv/tv/data",
            "XDG_RUNTIME_DIR": "/srv/run",
        }
    )
    assert places == doctor.Places(
        Path("/srv/tv/conf/couchloom-cast"),
        Path("/srv/tv/data/couchloom-cast"),
        Path("/srv/run/couchloom-cast"),
    )
    defaults = doctor.Places.from_env({"HOME": "/srv/tv"})
    assert defaults.config == Path("/srv/tv/.config/couchloom-cast")
    assert defaults.data == Path("/srv/tv/.local/share/couchloom-cast")
    assert defaults.runtime == Path(f"/run/user/{os.getuid()}/couchloom-cast")


def test_days_left_counts_whole_days():
    now = dt.datetime(2026, 12, 21, 12, tzinfo=dt.UTC)
    assert doctor.days_left(now + dt.timedelta(days=3, hours=23), now) == 3
    assert doctor.days_left(now - dt.timedelta(hours=1), now) == -1


@pytest.mark.parametrize(
    ("active", "enabled", "expected"),
    [
        ("active", "enabled", [("ok", "The receiver (couchloom-castd) is running")]),
        ("active", "static", [("ok", "The receiver (couchloom-castd) is running")]),
        (
            "active",
            "disabled",
            [
                ("ok", "The receiver (couchloom-castd) is running"),
                ("warn", "The receiver does not start with the session"),
            ],
        ),
        ("failed", "enabled", [("fail", "The receiver is not running (failed)")]),
        ("unavailable", "unavailable", [("warn", "systemd --user is not available here")]),
    ],
)
def test_service_states(monkeypatch, active, enabled, expected):
    answers = {"is-active": active, "is-enabled": enabled}
    monkeypatch.setattr(doctor, "systemctl", lambda command, unit: answers[command])
    assert [(f.level, f.what) for f in doctor.check_service()] == expected
