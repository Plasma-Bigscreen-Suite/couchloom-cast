"""What the model talks to: the backend interface and where the receiver's socket is."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from couchloom_cast_tv.uisocket import Backend, SocketBackend, default_socket_path


def test_the_socket_is_in_the_runtime_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert default_socket_path() == tmp_path / "couchloom-cast" / "ui.sock"
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    assert default_socket_path() == Path(f"/run/user/{os.getuid()}") / "couchloom-cast" / "ui.sock"


def test_a_backend_must_say_how_it_starts_sends_and_resyncs(qapp):
    backend = Backend()
    with pytest.raises(NotImplementedError):
        backend.start()
    with pytest.raises(NotImplementedError):
        backend.send({"command": "hello"})
    with pytest.raises(NotImplementedError):
        backend.resync()


def test_the_socket_backend_sends_nothing_before_it_is_connected(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    backend = SocketBackend()
    assert backend.path == tmp_path / "couchloom-cast" / "ui.sock"
    assert backend.state == "connecting"
    assert backend.send({"id": "1", "command": "hello"}) is False
    assert SocketBackend(tmp_path / "other.sock").path == tmp_path / "other.sock"
