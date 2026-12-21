"""Pure functions: time and unit conversion, scaling, event application, fixture gating."""

from __future__ import annotations

import copy
import json
import math
from datetime import UTC, datetime
from pathlib import Path

import pytest

from couchloom_cast_tv import timefmt
from couchloom_cast_tv.app import design_scale, parse_args, reduced_motion
from couchloom_cast_tv.snapshot import NeedsSnapshot, apply_event

PROTOCOL_FIXTURES = Path(__file__).resolve().parents[2] / "protocol" / "fixtures"
NOW = datetime(2026, 12, 21, 20, 42, tzinfo=UTC)


# -- seconds and milliseconds ---------------------------------------------------------------------


@pytest.mark.parametrize("seconds, ms", [(0, 0), (1, 1000), (754.25, 754250), (7384.5, 7384500)])
def test_seconds_to_ms_and_back(seconds, ms):
    assert timefmt.seconds_to_ms(seconds) == ms
    assert timefmt.ms_to_seconds(ms) == seconds
    assert timefmt.ms_to_seconds(timefmt.seconds_to_ms(seconds)) == seconds


@pytest.mark.parametrize("bad", [None, -1, math.nan, math.inf])
def test_unknown_times_are_zero(bad):
    assert timefmt.seconds_to_ms(bad) == 0
    assert timefmt.ms_to_seconds(bad) == 0


def test_interpolated_position_runs_with_rate_and_stops_at_duration():
    at = "2026-12-21T20:41:00Z"
    assert timefmt.interpolate_position(10, at, 1.0, NOW) == 70
    assert timefmt.interpolate_position(10, at, 0.0, NOW) == 10
    assert timefmt.interpolate_position(10, at, 2.0, NOW, duration=100) == 100
    assert timefmt.interpolate_position(None, at, 1.0, NOW) is None


def test_clock_and_duration_text():
    assert timefmt.clock_text(NOW) == "8:42 PM"
    assert timefmt.clock_text(NOW.replace(hour=0, minute=5)) == "12:05 AM"
    assert timefmt.duration_text(227) == "3:47"
    assert timefmt.duration_text(3723) == "1:02:03"
    assert timefmt.duration_text(None) == ""
    assert timefmt.countdown_text(datetime(2026, 12, 21, 20, 43, 30, tzinfo=UTC), NOW) == "1:30"
    assert timefmt.countdown_text(datetime(2026, 12, 21, 20, 0, tzinfo=UTC), NOW) == "0:00"


# -- 720p, 1080p and 4K ---------------------------------------------------------------------------


@pytest.mark.parametrize("height, factor", [(720, 1.0), (1080, 1.5), (2160, 3.0), (730, 1.0)])
def test_design_scale_gives_the_1280_by_720_plane(height, factor):
    assert design_scale(height) == factor


def test_reduced_motion_from_flag_and_environment(monkeypatch):
    monkeypatch.delenv("COUCHLOOM_CAST_REDUCED_MOTION", raising=False)
    assert not reduced_motion(parse_args([]))
    assert reduced_motion(parse_args(["--reduced-motion"]))
    monkeypatch.setenv("COUCHLOOM_CAST_REDUCED_MOTION", "1")
    assert reduced_motion(parse_args([]))


def test_surface_flag_with_or_without_a_kind():
    assert parse_args(["--surface"]).surface == "any"
    assert parse_args(["--surface", "incoming_cast"]).surface == "incoming_cast"
    assert parse_args([]).surface is None


# -- events on the snapshot (the receiver's real shapes) --------------------------------------------


def owner() -> dict:
    return json.loads((PROTOCOL_FIXTURES / "household-owner.json").read_text(encoding="utf-8"))


def event(snap: dict, name: str, data, step: int = 1) -> dict:
    return {"type": "event", "revision": snap["revision"] + step, "event": name, "data": data}


def test_a_gap_in_revisions_needs_a_snapshot_and_a_repeat_is_ignored():
    snap = owner()
    with pytest.raises(NeedsSnapshot):
        apply_event(snap, event(snap, "queue", snap["queue"], step=2))
    assert apply_event(snap, event(snap, "queue", {}, step=0)) is snap


def test_revision_only_events_move_the_revision():
    snap = owner()
    after = apply_event(snap, event(snap, "revision", {}))
    assert after["revision"] == snap["revision"] + 1
    assert after["queue"] == snap["queue"]


def test_request_events_add_and_remove_requests():
    snap = owner()
    snap["requests"] = []
    request = {"request_id": "r-1", "title": "Sample", "sender": {"name": "Guest", "role": "guest"}}
    after = apply_event(
        snap, event(snap, "request", {"request_id": "r-1", "state": "pending", "request": request})
    )
    assert after["requests"] == [request]
    done = apply_event(
        after, event(after, "request", {"request_id": "r-1", "state": "opening", "request": None})
    )
    assert done["requests"] == []


def test_pairing_request_events_keep_the_offer():
    snap = owner()
    snap["pairing"] = {"offer": {"code": "X"}, "requests": []}
    request = {"pairing_id": "p-1", "device_name": "Phone", "confirm_code": "AAAA-BBBB"}
    after = apply_event(
        snap, event(snap, "pairing_request", {"pairing_id": "p-1", "state": "pending", "request": request})
    )
    assert after["pairing"] == {"offer": {"code": "X"}, "requests": [request]}
    after = apply_event(after, event(after, "pairing_offer", {"offer": None}))
    assert after["pairing"]["offer"] is None and after["pairing"]["requests"] == [request]
    after = apply_event(
        after, event(after, "pairing_request", {"pairing_id": "p-1", "state": "approved", "request": None})
    )
    assert after["pairing"]["requests"] == []


def test_surface_events_carry_the_top_surface():
    snap = owner()
    top = {"kind": "incoming_cast", "id": "r-1"}
    after = apply_event(snap, event(snap, "surface", {"surface": top, "opened": top}))
    assert after["surface"] == top
    after = apply_event(after, event(after, "surface", {"surface": None, "closed": top}))
    assert after["surface"] is None


@pytest.mark.parametrize("name", ["match", "recovery", "devices"])
def test_wrapped_events_replace_their_key(name):
    snap = owner()
    value = [] if name == "devices" else None
    after = apply_event(snap, event(snap, name, {name: value}))
    assert after[name] == value


def test_settings_and_receiver_merge_and_rename_the_tv():
    snap = owner()
    after = apply_event(snap, event(snap, "settings", {"tv.name": "Den TV", "history.enabled": True}))
    assert after["settings"]["tv.name"] == "Den TV" and after["tv"]["name"] == "Den TV"
    assert after["settings"]["history.enabled"] is True
    before = copy.deepcopy(snap["receiver"])
    after = apply_event(snap, event(snap, "receiver", {"room": None}))
    assert after["receiver"] == {**before, "room": None}


def test_text_input_and_history_events_need_no_snapshot():
    snap = owner()
    after = apply_event(snap, event(snap, "text_input", {"focused": True, "authorized": True, "label": None}))
    assert after["text_input"]["focused"] is True
    after = apply_event(after, event(after, "history", {"changed": True}))
    assert after["history"] == snap.get("history")


def test_an_unknown_event_needs_a_snapshot():
    snap = owner()
    with pytest.raises(NeedsSnapshot):
        apply_event(snap, event(snap, "something_new", {"x": 1}))


# -- fixtures are for tests only --------------------------------------------------------------------


def test_fixtures_are_refused_without_the_test_switch(monkeypatch):
    from couchloom_cast_tv.fixture import FixtureRefused, load_fixture

    monkeypatch.delenv("COUCHLOOM_CAST_TEST", raising=False)
    with pytest.raises(FixtureRefused):
        load_fixture("household-owner")


def test_tv_fixtures_extend_protocol_fixtures():
    from couchloom_cast_tv.fixture import load_fixture

    snap = load_fixture("mirror-frame")
    assert snap["_mirror_frame"] and snap["mirror"]["mirror_id"]
    assert "extends" not in snap
