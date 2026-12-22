"""Fixture mode is for tests and pictures only; fixtures are found by name and can extend others."""

from __future__ import annotations

import json

import pytest
from conftest import PROTOCOL_FIXTURES, TV

from couchloom_cast_tv import fixture
from couchloom_cast_tv.fixture import (
    FixtureBackend,
    FixtureRefused,
    artwork_dir,
    load_fixture,
    resolve_fixture,
)


def test_fixtures_are_refused_without_the_test_switch(monkeypatch):
    monkeypatch.delenv("COUCHLOOM_CAST_TEST", raising=False)
    with pytest.raises(FixtureRefused, match="COUCHLOOM_CAST_TEST=1"):
        load_fixture("household-owner")
    with pytest.raises(FixtureRefused):
        FixtureBackend({"type": "snapshot"})
    monkeypatch.setenv("COUCHLOOM_CAST_TEST", "yes")  # only exactly 1
    assert not fixture.fixture_allowed()


def test_fixtures_are_found_by_name_tv_first_then_protocol(tmp_path):
    assert resolve_fixture("offline") == TV / "tests" / "fixtures" / "offline.json"
    assert resolve_fixture("household-owner.json") == PROTOCOL_FIXTURES / "household-owner.json"
    own = tmp_path / "own.json"
    own.write_text("{}", encoding="utf-8")
    assert resolve_fixture(str(own)) == own
    with pytest.raises(FileNotFoundError):
        resolve_fixture("no-such-fixture")


def test_tv_fixtures_extend_protocol_fixtures():
    snap = load_fixture("mirror-frame")
    assert snap["_mirror_frame"] and snap["mirror"]["mirror_id"]
    assert "extends" not in snap


def test_extends_chains_override_key_by_key(tmp_path):
    base = tmp_path / "base.json"
    base.write_text(json.dumps({"type": "snapshot", "tv": {"name": "Living Room TV"}, "revision": 1}))
    child = tmp_path / "child.json"
    child.write_text(json.dumps({"extends": str(base), "revision": 2}))
    grandchild = tmp_path / "grandchild.json"
    grandchild.write_text(json.dumps({"extends": str(child), "_offline": True}))
    assert load_fixture(str(grandchild)) == {
        "type": "snapshot",
        "tv": {"name": "Living Room TV"},
        "revision": 2,
        "_offline": True,
    }


def test_artwork_comes_from_the_environment_or_the_checkout(monkeypatch, tmp_path):
    monkeypatch.setenv("COUCHLOOM_CAST_ARTWORK", str(tmp_path))
    assert artwork_dir() == tmp_path
    monkeypatch.delenv("COUCHLOOM_CAST_ARTWORK")
    checkout = TV.parent / "design" / "Artwork"
    assert artwork_dir() == (checkout if checkout.is_dir() else None)


def test_the_fixture_backend_records_commands_and_refuses_them_offline(qapp):
    online = FixtureBackend(load_fixture("household-owner"))
    assert (online.state, online.offline) == ("online", False)
    assert "connections.list" in online.responses  # tests/fixtures/responses.json
    offline = FixtureBackend(load_fixture("offline"))
    assert offline.offline
    assert offline.send({"id": "1", "command": "queue.skip"}) is False
    assert offline.sent == [{"id": "1", "command": "queue.skip"}]
    offline.start()
    assert offline.state == "offline"  # at once; the signal follows from the event loop


def test_without_a_responses_table_every_command_answers_empty(qapp, monkeypatch, tmp_path):
    monkeypatch.setattr(fixture, "TV_FIXTURES", tmp_path)
    backend = FixtureBackend({"type": "snapshot"})
    assert backend.responses == {}
