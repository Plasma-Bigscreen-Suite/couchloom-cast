"""Time on the TV: wire seconds and QML milliseconds, instants, clock and duration text."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta, timezone

import pytest

from couchloom_cast_tv import timefmt

NOW = datetime(2026, 12, 21, 20, 42, tzinfo=UTC)


@pytest.mark.parametrize("seconds, ms", [(0, 0), (1, 1000), (754.25, 754250), (7384.5, 7384500)])
def test_seconds_to_ms_and_back(seconds, ms):
    assert timefmt.seconds_to_ms(seconds) == ms
    assert timefmt.ms_to_seconds(ms) == seconds
    assert timefmt.ms_to_seconds(timefmt.seconds_to_ms(seconds)) == seconds


@pytest.mark.parametrize("bad", [None, -1, math.nan, math.inf])
def test_unknown_times_are_zero(bad):
    assert timefmt.seconds_to_ms(bad) == 0
    assert timefmt.ms_to_seconds(bad) == 0


def test_instants_with_and_without_an_offset():
    assert timefmt.parse_instant("2026-12-21T20:42:00Z") == NOW
    assert timefmt.parse_instant("2026-12-21T20:42:00") == NOW  # no offset: UTC
    cet = timefmt.parse_instant("2026-12-21T21:42:00+01:00")
    assert cet == NOW and cet.utcoffset() == timedelta(hours=1)
    assert cet.tzinfo == timezone(timedelta(hours=1))


@pytest.mark.parametrize("bad", [None, "", "yesterday", "2026-13-40T99:00:00Z"])
def test_an_instant_that_is_not_one_is_none(bad):
    assert timefmt.parse_instant(bad) is None


def test_interpolated_position_runs_with_rate_and_stops_at_duration():
    at = "2026-12-21T20:41:00Z"
    assert timefmt.interpolate_position(10, at, 1.0, NOW) == 70
    assert timefmt.interpolate_position(10, at, 0.0, NOW) == 10
    assert timefmt.interpolate_position(10, at, 2.0, NOW, duration=100) == 100
    assert timefmt.interpolate_position(10, at, 1.0, NOW, duration=0) == 70  # unknown duration
    assert timefmt.interpolate_position(None, at, 1.0, NOW) is None
    assert timefmt.interpolate_position(10, None, 1.0, NOW) == 10  # no time stamp: as reported
    assert timefmt.interpolate_position(10, "2026-12-21T20:43:00Z", 1.0, NOW) == 10  # stamp ahead
    assert timefmt.interpolate_position(-5, at, 0.0, NOW) == 0


def test_clock_and_duration_text():
    assert timefmt.clock_text(NOW) == "8:42 PM"
    assert timefmt.clock_text(NOW.replace(hour=0, minute=5)) == "12:05 AM"
    assert timefmt.clock_text(NOW.replace(hour=12, minute=0)) == "12:00 PM"
    assert timefmt.duration_text(227) == "3:47"
    assert timefmt.duration_text(2707.4) == "45:07"
    assert timefmt.duration_text(3723) == "1:02:03"
    assert timefmt.duration_text(-3) == "0:00"
    assert timefmt.duration_text(None) == ""


def test_countdown_text():
    assert timefmt.countdown_text(datetime(2026, 12, 21, 20, 43, 30, tzinfo=UTC), NOW) == "1:30"
    assert timefmt.countdown_text(datetime(2026, 12, 21, 20, 0, tzinfo=UTC), NOW) == "0:00"
    assert timefmt.countdown_text(None, NOW) == ""
