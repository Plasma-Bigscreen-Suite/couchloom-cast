"""The receiver's side of updates (CONTRACT section 12): reading the updater's state.json and
leaving a request, in a private folder with a clock that moves only when told."""

from __future__ import annotations

import json

import pytest
from couchloom_protocol import schemas

from couchloom_receiver.updates import STALE_SECONDS, START_SECONDS, Updates
from couchloom_receiver.util import iso

from ..conftest import FakeClock

NOW = 1_800_000_000.0


def state(**values):
    base = {"phase": "idle", "phase_at": iso(NOW - 60), "version": "0.3.2", "install": "flatpak"}
    return {**base, **values}


@pytest.fixture
def clock():
    return FakeClock(NOW)


@pytest.fixture
def folder(tmp_path):
    return tmp_path / "update"


def write(folder, value):
    folder.mkdir(parents=True, exist_ok=True)
    text = value if isinstance(value, str) else json.dumps(value)
    (folder / "state.json").write_text(text)


def test_without_an_updater_the_tv_says_so_and_shows_its_own_version(folder, clock):
    updates = Updates(folder, "0.1.0", clock)
    view = updates.view()
    assert view == {
        "available": False,
        "version": "0.1.0",
        "install": None,
        "phase": "idle",
        "phase_at": None,
        "latest": None,
        "checked_at": None,
        "requested_at": None,
        "last": None,
    }
    schemas.validate("update", view)
    assert not updates.available and not updates.running


def test_the_updaters_state_is_shown_and_a_broken_file_keeps_the_last_good_one(folder, clock):
    last = {"outcome": "up_to_date", "from": "0.3.2", "to": None, "trigger": "timer", "at": iso(NOW - 60)}
    write(folder, state(latest="0.3.2", checked_at=iso(NOW - 61), last=last))
    updates = Updates(folder, "0.1.0", clock)
    view = updates.view()
    assert view["available"] and view["version"] == "0.3.2" and view["install"] == "flatpak"
    assert view["last"] == last and view["latest"] == "0.3.2"
    assert updates.refresh() is True and updates.refresh() is False  # nothing changed since
    # half written, then not the updater's shape: the TV keeps showing the last good state
    write(folder, '{"phase": "dow')
    assert updates.refresh() is False and updates.view()["last"] == last
    write(folder, {"phase": "dancing", "phase_at": iso(NOW)})
    assert updates.refresh() is False and updates.view()["version"] == "0.3.2"
    write(folder, state(phase="downloading", phase_at=iso(NOW), latest="0.4.0"))
    assert updates.refresh() is True and updates.view()["phase"] == "downloading" and updates.running
    # the file goes away (uninstalled): no updater any more
    (folder / "state.json").unlink()
    assert updates.refresh() is True and updates.view()["available"] is False


def test_a_run_that_stopped_half_way_is_shown_as_interrupted(folder, clock):
    write(folder, state(phase="installing", phase_at=iso(NOW), latest="0.4.0"))
    updates = Updates(folder, "0.1.0", clock)
    assert updates.view()["phase"] == "installing"
    clock.advance(STALE_SECONDS + 1)
    view = updates.view()
    assert view["phase"] == "idle"
    assert view["last"]["outcome"] == "failed" and view["last"]["reason"] == "interrupted"
    assert view["last"]["from"] == "0.3.2" and view["last"]["to"] == "0.4.0"
    schemas.validate("update", view)


def test_a_request_is_left_for_the_host_and_shows_until_the_updater_starts(folder, clock):
    write(folder, state())
    updates = Updates(folder, "0.1.0", clock)
    updates.request(True)
    assert json.loads((folder / "request").read_text()) == {"force": True, "at": iso(NOW)}
    assert (folder / "request").stat().st_mode & 0o777 == 0o600
    view = updates.view()
    assert view["phase"] == "requested" and view["requested_at"] == iso(NOW) and updates.running
    schemas.validate("update", view)
    # the host's path unit started the updater: from now on its own phases show
    clock.advance(2)
    write(folder, state(phase="checking", phase_at=iso(clock.now), started_at=iso(clock.now)))
    updates.refresh()
    assert updates.view()["phase"] == "checking" and updates.view()["requested_at"] is None


def test_a_request_nobody_takes_is_reported_until_the_updater_runs_again(folder, clock):
    write(folder, state(last={"outcome": "up_to_date", "trigger": "timer", "at": iso(NOW - 600)}))
    updates = Updates(folder, "0.1.0", clock)
    updates.request(False)
    assert json.loads((folder / "request").read_text())["force"] is False
    clock.advance(START_SECONDS + 1)
    view = updates.view()
    assert view["phase"] == "idle" and view["requested_at"] is None
    assert view["last"]["reason"] == "not_started" and view["last"]["trigger"] == "request"
    schemas.validate("update", view)
    # a later run of the updater replaces it
    clock.advance(60)
    later = {"outcome": "up_to_date", "trigger": "timer", "at": iso(clock.now)}
    write(folder, state(last=later, started_at=iso(clock.now - 5)))
    updates.refresh()
    assert updates.view()["last"] == later


def test_an_impossible_instant_counts_as_unknown(folder, clock):
    from couchloom_receiver.updates import _seconds

    assert _seconds(None) is None and _seconds("2026-13-45T00:00:00Z") is None
    assert _seconds("2026-12-22T03:00:00") == _seconds("2026-12-22T03:00:00Z")
    # a phase whose time cannot be read is not trusted to be under way
    write(folder, state(phase="checking", phase_at="2026-13-45T00:00:00Z"))
    assert Updates(folder, "0.1.0", clock).view()["last"]["reason"] == "interrupted"
