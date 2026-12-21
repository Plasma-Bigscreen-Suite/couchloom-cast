"""The model layer against a fake receiver on a real local socket (newline JSON, CONTRACT §8)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import pump

PROTOCOL_FIXTURES = Path(__file__).resolve().parents[2] / "protocol" / "fixtures"


def owner_snapshot() -> dict:
    snap = json.loads((PROTOCOL_FIXTURES / "household-owner.json").read_text(encoding="utf-8"))
    snap.pop("_comment", None)
    return snap


class FakeReceiver:
    """A QLocalServer that sends a snapshot on connect and records what the app sends."""

    def __init__(self, path: Path, snapshot: dict) -> None:
        from PySide6.QtNetwork import QLocalServer

        self.path = path
        self.snapshot = snapshot
        self.server = QLocalServer()
        QLocalServer.removeServer(str(path))
        assert self.server.listen(str(path)), self.server.errorString()
        self.server.newConnection.connect(self._accept)
        self.clients = []
        self.received: list[dict] = []
        self.replies: dict[str, object] = {}
        self.connections = 0

    def _accept(self) -> None:
        while self.server.hasPendingConnections():
            client = self.server.nextPendingConnection()
            self.clients.append(client)
            self.connections += 1
            buffer = bytearray()

            def read(client=client, buffer=buffer) -> None:
                buffer.extend(bytes(client.readAll().data()))
                while b"\n" in buffer:
                    line, _, rest = bytes(buffer).partition(b"\n")
                    buffer[:] = rest
                    message = json.loads(line)
                    self.received.append(message)
                    command = message["command"]
                    if command in self.replies:
                        reply = self.replies[command]
                        body = (
                            reply
                            if isinstance(reply, dict) and "ok" in reply
                            else {"ok": True, "result": reply}
                        )
                    else:
                        body = {"ok": True, "result": {}}
                    self.send({"id": message["id"], **body}, client)

            client.readyRead.connect(read)
            self.send(self.snapshot, client)

    def send(self, message: dict, client=None) -> None:
        for c in [client] if client else self.clients:
            c.write((json.dumps(message) + "\n").encode())
            c.flush()

    def event(self, name: str, data, step: int = 1) -> None:
        self.snapshot = dict(self.snapshot, revision=self.snapshot["revision"] + step)
        self.send({"type": "event", "revision": self.snapshot["revision"], "event": name, "data": data})

    def drop(self) -> None:
        for c in self.clients:
            c.disconnectFromServer()
        self.clients = []

    def close(self) -> None:
        self.drop()
        self.server.close()

    def commands(self, name: str) -> list[dict]:
        return [m for m in self.received if m["command"] == name]


@pytest.fixture
def receiver(qapp, tmp_path):
    fake = FakeReceiver(tmp_path / "ui.sock", owner_snapshot())
    yield fake
    fake.close()


@pytest.fixture
def model(qapp, receiver):
    from couchloom_cast_tv.model import CastModel
    from couchloom_cast_tv.uisocket import SocketBackend

    m = CastModel(SocketBackend(receiver.path))
    m.start()
    assert pump(3, lambda: m.ready and m.connection == "online")
    yield m
    m._backend._socket.abort()


def test_snapshot_arrives_and_the_app_says_hello(model, receiver):
    assert model.snapshot["tv"]["name"] == receiver.snapshot["tv"]["name"]
    assert pump(2, lambda: receiver.commands("hello"))
    assert receiver.commands("hello")[0]["client"] == "tv"


def test_events_apply_without_a_new_snapshot(model, receiver):
    top = {"kind": "incoming_cast", "id": "r-9"}
    request = {"request_id": "r-9", "title": "Sample", "sender": {"name": "Guest", "role": "guest"}}
    receiver.event("request", {"request_id": "r-9", "state": "pending", "request": request})
    receiver.event("surface", {"surface": top, "opened": top})
    assert pump(2, lambda: model.surface == top)
    assert model.snapshot["requests"][-1]["request_id"] == "r-9"
    assert receiver.connections == 1


def test_a_command_round_trip_reports_its_result(model, receiver):
    finished = []
    model.commandFinished.connect(lambda *args: finished.append(args))
    receiver.replies["request.decide"] = {"status": "queued"}
    request_id = model.send("request.decide", {"request_id": "r-9", "decision": "queue"})
    assert request_id
    assert pump(2, lambda: finished)
    assert finished[0][:3] == (request_id, "request.decide", True)
    sent = receiver.commands("request.decide")[0]
    assert sent == {"id": request_id, "command": "request.decide", "request_id": "r-9", "decision": "queue"}


def test_a_refused_command_reports_the_error(model, receiver):
    finished = []
    model.commandFinished.connect(lambda *args: finished.append(args))
    receiver.replies["pairing.decide"] = {
        "ok": False,
        "error": {"code": "conflict", "message": "Already done"},
    }
    model.send("pairing.decide", {"pairing_id": "p-1", "allow": True})
    assert pump(2, lambda: finished)
    assert finished[0][2] is False and finished[0][4]["code"] == "conflict"


def test_unknown_commands_never_reach_the_socket(model, receiver):
    assert model.send("rm.everything", {}) == ""
    pump(0.2)
    assert not receiver.commands("rm.everything")


def test_seek_sends_seconds_and_positions_are_milliseconds(model, receiver):
    now_playing = {
        "item_id": "i-1",
        "status": "paused",
        "rate": 0,
        "position": 754.25,
        "duration": 3600,
        "position_at": "2026-12-21T20:42:00Z",
        "capabilities": ["play", "pause", "seek"],
        "media": {"type": "movie", "title": "Sample"},
        "player": {"id": "direct", "name": "Video player"},
    }
    receiver.event("now_playing", now_playing)
    assert pump(2, lambda: model.durationMs == 3_600_000)
    assert model.positionMs == 754_250
    assert model.seekable
    model.seekMs(1_234_500)
    assert pump(2, lambda: receiver.commands("control.seek"))
    sent = receiver.commands("control.seek")[0]
    assert sent["value"] == 1234.5 and sent["item_id"] == "i-1" and sent["command_id"]
    model.seekMs(9_999_999)  # past the end: clamped to the duration
    assert pump(2, lambda: len(receiver.commands("control.seek")) == 2)
    assert receiver.commands("control.seek")[1]["value"] == 3600


def test_live_items_do_not_seek(model, receiver):
    receiver.event(
        "now_playing",
        {
            "item_id": "i-2",
            "status": "playing",
            "rate": 1,
            "position": 5,
            "capabilities": ["pause", "seek"],
            "media": {"type": "stream", "live": True},
            "player": {"id": "direct", "name": "Video player"},
        },
    )
    assert pump(2, lambda: model.live)
    assert model.seekMs(1000) == ""
    assert model.durationMs == 0


def test_history_event_fetches_the_list(model, receiver):
    rows = [{"history_id": "h-1", "at": "2026-12-21T20:00:00Z", "title": "Sample"}]
    receiver.replies["history.list"] = {"enabled": True, "items": rows}
    receiver.event("history", {"changed": True})
    assert pump(2, lambda: model.snapshot.get("history") == rows)


def test_a_revision_gap_takes_a_new_snapshot(model, receiver):
    receiver.event("queue", receiver.snapshot["queue"], step=3)
    assert pump(4, lambda: receiver.connections == 2 and model.connection == "online")


def test_reconnects_after_the_receiver_goes_away(model, receiver):
    notices = []
    model.notice.connect(lambda text, icon: notices.append(text))
    assert pump(2, lambda: len(receiver.commands("hello")) == 1)
    receiver.drop()
    assert pump(3, lambda: model.connection == "offline")
    assert model.send("queue.skip", {}) == ""
    assert notices  # a refused send says the receiver isn't reachable
    assert pump(6, lambda: model.connection == "online" and receiver.connections == 2)
    assert pump(2, lambda: len(receiver.commands("hello")) == 2)  # hello again on the new connection


def test_no_art_command_falls_back_to_placeholders(model, receiver):
    receiver.replies["art.get"] = {"ok": False, "error": {"code": "not_found", "message": "Unknown command"}}
    assert model.art("/api/v1/art/abc") == ""
    assert pump(2, lambda: model._art_unsupported)
    count = len(receiver.commands("art.get"))
    assert model.art("/api/v1/art/def") == ""
    pump(0.2)
    assert len(receiver.commands("art.get")) == count


def test_art_arrives_over_the_socket_and_becomes_an_image(model, receiver):
    import base64

    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QColor, QImage

    image = QImage(4, 4, QImage.Format.Format_RGB32)
    image.fill(QColor("#2f8f83"))
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    data = bytes(buffer.data())
    encoded = base64.b64encode(data).decode()
    receiver.replies["art.get"] = {"mime": "image/png", "size": len(data), "data": encoded}
    changed = []
    model.artChanged.connect(lambda: changed.append(1))
    assert model.art("/api/v1/art/abc") == ""  # asked for; not here yet
    assert pump(2, lambda: changed)
    assert receiver.commands("art.get")[0]["path"] == "/api/v1/art/abc"
    assert model.art("/api/v1/art/abc").startswith("image://art/")
    assert len(receiver.commands("art.get")) == 1  # kept, not asked again


def test_history_replay_goes_to_the_receiver(model, receiver):
    request_id = model.send("history.replay", {"history_id": "h1", "action": "queue"})
    assert request_id
    assert pump(2, lambda: receiver.commands("history.replay"))
    sent = receiver.commands("history.replay")[0]
    assert (sent["history_id"], sent["action"]) == ("h1", "queue")
