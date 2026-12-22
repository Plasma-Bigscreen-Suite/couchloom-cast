"""A fake receiver on a real local socket (newline JSON, CONTRACT §8), for the component tests."""

from __future__ import annotations

import json
from pathlib import Path


class FakeReceiver:
    """A QLocalServer that sends a snapshot on connect and records what the app sends."""

    def __init__(self, path: Path, snapshot: dict | None) -> None:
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
            if self.snapshot is not None:
                self.send(self.snapshot, client)

    def send(self, message: dict, client=None) -> None:
        self.write((json.dumps(message) + "\n").encode(), client)

    def write(self, data: bytes, client=None) -> None:
        for c in [client] if client else self.clients:
            c.write(data)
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
