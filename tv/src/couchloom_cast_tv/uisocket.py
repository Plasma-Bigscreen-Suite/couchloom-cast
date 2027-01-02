"""The receiver's local UI socket: newline-delimited JSON over a Unix socket (CONTRACT §8).

`SocketBackend` connects, reads the owner snapshot and the events after it, sends commands and
reconnects with a growing delay when the receiver goes away. It never keeps state of its own.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtNetwork import QLocalSocket

from .sandbox import runtime_dir

log = logging.getLogger(__name__)

MAX_LINE = 4 * 1024 * 1024  # a snapshot is far smaller; a longer line is a broken peer


def default_socket_path() -> Path:
    """``$XDG_RUNTIME_DIR/couchloom-cast/ui.sock``; inside the Flatpak, in the app's shared part."""
    return runtime_dir() / "ui.sock"


class Backend(QObject):
    """What the model talks to: the real socket, or a fixture in tests and screenshots."""

    message = Signal(dict)  # snapshot, event or response, as received
    stateChanged = Signal(str)  # connecting | online | offline

    def start(self) -> None:
        raise NotImplementedError

    def send(self, payload: dict) -> bool:
        raise NotImplementedError

    def resync(self) -> None:
        """Get a fresh snapshot (the contract's way is a reconnect)."""
        raise NotImplementedError


class SocketBackend(Backend):
    def __init__(self, path: Path | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.path = Path(path) if path else default_socket_path()
        self.state = "connecting"
        self._buffer = b""
        self._delay = 500
        self._socket = QLocalSocket(self)
        self._socket.connected.connect(self._on_connected)
        self._socket.disconnected.connect(self._on_disconnected)
        self._socket.errorOccurred.connect(self._on_error)
        self._socket.readyRead.connect(self._on_ready_read)
        self._retry = QTimer(self)
        self._retry.setSingleShot(True)
        self._retry.timeout.connect(self._connect)

    def start(self) -> None:
        self._connect()

    def _set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self.stateChanged.emit(state)

    def _connect(self) -> None:
        if self._socket.state() != QLocalSocket.LocalSocketState.UnconnectedState:
            return
        self._buffer = b""
        self._socket.connectToServer(str(self.path))

    def _on_connected(self) -> None:
        self._delay = 500
        log.info("Connected to the receiver")
        # "online" is set when the snapshot arrives: a socket without one is not usable yet.

    def _on_disconnected(self) -> None:
        self._schedule()

    def _on_error(self, error) -> None:
        if error != QLocalSocket.LocalSocketError.PeerClosedError:
            log.info("Receiver socket: %s", self._socket.errorString())
        # A failed connect (no receiver yet) is reported while the socket is still connecting, and
        # no `disconnected` follows it: retry from here, or the app would wait forever.
        if self._socket.state() != QLocalSocket.LocalSocketState.ConnectedState:
            self._schedule()

    def _schedule(self) -> None:
        self._set_state("offline")
        if not self._retry.isActive():
            self._retry.start(self._delay)
            self._delay = min(self._delay * 2, 5000)

    def retry_now(self) -> None:
        self._delay = 500
        self._retry.stop()
        self._set_state("connecting")
        self._connect()

    def resync(self) -> None:
        self._set_state("connecting")
        self._socket.abort()
        self._delay = 100
        self._schedule()
        self._set_state("connecting")

    def _on_ready_read(self) -> None:
        self._buffer += bytes(self._socket.readAll().data())
        while b"\n" in self._buffer:
            line, self._buffer = self._buffer.split(b"\n", 1)
            if not line.strip():
                continue
            try:
                message = json.loads(line)
            except ValueError:
                log.warning("Ignoring a line that is not JSON from the receiver")
                continue
            if not isinstance(message, dict):
                continue
            if message.get("type") == "snapshot":
                self._set_state("online")
            self.message.emit(message)
        if len(self._buffer) > MAX_LINE:
            log.warning("Receiver sent an over-long line; reconnecting")
            self.resync()

    def send(self, payload: dict) -> bool:
        if self._socket.state() != QLocalSocket.LocalSocketState.ConnectedState:
            return False
        data = (json.dumps(payload, separators=(",", ":")) + "\n").encode()
        written = self._socket.write(data) == len(data)
        self._socket.flush()  # now: what comes next may keep this thread busy for a while
        return written
