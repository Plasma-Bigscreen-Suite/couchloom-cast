"""The fixture backend behind the model, through the event loop as the app uses it."""

from __future__ import annotations

from conftest import pump

from couchloom_cast_tv.fixture import FixtureBackend, load_fixture
from couchloom_cast_tv.model import CastModel


def test_the_fixture_snapshot_arrives_and_commands_get_the_table_answers(qapp):
    backend = FixtureBackend(load_fixture("household-owner"))
    model = CastModel(backend, fixture_mode=True)
    finished = []
    model.commandFinished.connect(lambda *args: finished.append(args))
    model.start()
    assert pump(2, lambda: model.ready and model.connection == "online")
    assert model.snapshot["tv"]["name"] == "Living Room TV"
    hello = backend.sent[0]
    assert hello["command"] == "hello"
    request_id = model.send("connections.list", {})
    assert pump(2, lambda: finished)
    assert finished[0][:3] == (request_id, "connections.list", True)
    assert finished[0][3] == backend.responses["connections.list"]
    request_id = model.send("queue.skip", {})
    assert pump(2, lambda: len(finished) == 2)
    assert finished[1][:4] == (request_id, "queue.skip", True, {})  # nothing in the table: empty


def test_a_resync_sends_the_fixture_again(qapp):
    backend = FixtureBackend(load_fixture("music"))
    snapshots = []
    backend.message.connect(lambda m: snapshots.append(m) if m.get("type") == "snapshot" else None)
    backend.start()
    assert pump(2, lambda: len(snapshots) == 1)
    backend.resync()
    assert pump(2, lambda: len(snapshots) == 2)
    assert snapshots[0] == snapshots[1] and snapshots[0] is not snapshots[1]


def test_the_offline_fixture_never_connects(qapp):
    backend = FixtureBackend(load_fixture("offline"))
    model = CastModel(backend, fixture_mode=True)
    notices = []
    model.notice.connect(lambda *args: notices.append(args))
    model.start()
    assert pump(2, lambda: model.connection == "offline")
    assert not model.ready
    assert model.send("queue.skip", {}) == "" and notices
