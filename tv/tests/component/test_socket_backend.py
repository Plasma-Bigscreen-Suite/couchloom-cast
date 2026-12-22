"""The receiver's UI socket on a real local socket: framing, broken peers, reconnecting."""

from __future__ import annotations

import json
import logging

import pytest
from conftest import owner_snapshot, pump
from fake_receiver import FakeReceiver

from couchloom_cast_tv import uisocket
from couchloom_cast_tv.uisocket import SocketBackend


class Recorder:
    def __init__(self, backend: SocketBackend) -> None:
        self.messages: list[dict] = []
        self.states: list[str] = []
        backend.message.connect(self.messages.append)
        backend.stateChanged.connect(self.states.append)


@pytest.fixture
def socket_path(tmp_path):
    return tmp_path / "ui.sock"


@pytest.fixture
def backend(qapp, socket_path):
    b = SocketBackend(socket_path)
    yield b
    b._retry.stop()
    b._socket.abort()


@pytest.fixture
def silent(qapp, socket_path):
    """A receiver that sends nothing by itself: the test writes the bytes."""
    fake = FakeReceiver(socket_path, None)
    yield fake
    fake.close()


def connected(backend, receiver) -> Recorder:
    recorder = Recorder(backend)
    backend.start()
    assert pump(3, lambda: receiver.clients)
    return recorder


def test_lines_are_framed_and_only_objects_are_messages(backend, silent, caplog):
    recorder = connected(backend, silent)
    snap = owner_snapshot()
    data = (json.dumps(snap) + "\n").encode()
    silent.write(b'{"type": "event", "event": "queue"')  # not online before a snapshot
    silent.write(b', "revision": 1}\n\n   \nnot json\n[1, 2]\n"text"\n' + data[:100])
    assert pump(2, lambda: len(recorder.messages) == 1)
    assert recorder.messages[0]["event"] == "queue" and backend.state == "connecting"
    silent.write(data[100:])
    assert pump(2, lambda: len(recorder.messages) == 2)
    assert recorder.messages[1] == snap
    assert recorder.states == ["online"]
    assert caplog.text.count("Ignoring a line that is not JSON") == 1


def test_a_second_start_while_connected_does_nothing(backend, silent):
    connected(backend, silent)
    backend.start()
    pump(0.2)
    assert silent.connections == 1


def test_commands_are_written_as_one_line_each(backend, silent):
    connected(backend, silent)
    assert backend.send({"id": "a1", "command": "hello", "client": "tv"}) is True
    assert pump(2, lambda: silent.received)
    assert silent.received == [{"id": "a1", "command": "hello", "client": "tv"}]


def test_an_over_long_line_reconnects(backend, silent, monkeypatch, caplog):
    monkeypatch.setattr(uisocket, "MAX_LINE", 64)
    silent.snapshot = {"type": "snapshot", "revision": 1}  # shorter than the limit
    backend.start()
    assert pump(3, lambda: backend.state == "online")
    silent.write(b"x" * 100)  # no end of line in sight
    assert pump(3, lambda: silent.connections == 2 and backend.state == "online")
    assert "over-long line" in caplog.text


def test_no_receiver_yet_goes_offline_and_retries_until_one_is_there(backend, socket_path, caplog):
    caplog.set_level(logging.INFO, "couchloom_cast_tv.uisocket")
    recorder = Recorder(backend)
    backend.start()
    assert pump(2, lambda: backend.state == "offline")
    assert "Receiver socket:" in caplog.text  # not found is worth a line in the log
    assert backend._retry.isActive()
    fake = FakeReceiver(socket_path, owner_snapshot())
    try:
        assert pump(6, lambda: backend.state == "online")
        assert recorder.states[0] == "offline" and recorder.states[-1] == "online"
        assert backend._delay == 500  # connected: the next wait starts short again
    finally:
        fake.close()


def test_the_wait_between_retries_grows_to_five_seconds(backend):
    backend.start()
    assert pump(2, lambda: backend.state == "offline")
    delays = []
    for _ in range(6):
        backend._retry.stop()
        backend._schedule()
        delays.append(backend._retry.interval())
    assert delays == [1000, 2000, 4000, 5000, 5000, 5000]


def test_retry_now_connects_at_once(backend, socket_path):
    recorder = Recorder(backend)
    backend.start()
    assert pump(2, lambda: backend.state == "offline")
    backend._retry.stop()
    fake = FakeReceiver(socket_path, owner_snapshot())
    try:
        backend.retry_now()
        assert backend.state == "connecting" and backend._delay == 500
        assert pump(2, lambda: backend.state == "online")
        assert recorder.states == ["offline", "connecting", "online"]
    finally:
        fake.close()


def test_the_receiver_going_away_is_not_an_error(backend, socket_path, caplog):
    caplog.set_level(logging.INFO, "couchloom_cast_tv.uisocket")
    fake = FakeReceiver(socket_path, owner_snapshot())
    backend.start()
    assert pump(3, lambda: backend.state == "online")
    caplog.clear()
    fake.close()
    assert pump(3, lambda: backend.state == "offline")
    assert "Receiver socket:" not in caplog.text  # a closed peer is normal: no error line
    assert backend.send({"id": "1", "command": "hello"}) is False
