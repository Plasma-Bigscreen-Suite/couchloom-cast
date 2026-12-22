"""The receiver's durable store: one private SQLite file.

Holds paired devices (token hashes only), guest sessions (hashes only), commands (for
deduplication across reconnects and restarts), opt-in history (media refs only) and a few
small documents (the queue, the current item, the guest invite).
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    device_id TEXT PRIMARY KEY,
    data TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS guests (
    guest_id TEXT PRIMARY KEY,
    data TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS commands (
    command_id TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    sender TEXT NOT NULL,
    data TEXT NOT NULL,
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS history (
    history_id TEXT PRIMARY KEY,
    at REAL NOT NULL,
    sender TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

MAX_COMMANDS = 5000


class Store:
    def __init__(self, path: Path):
        self.path = path
        if not path.exists():
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))
        os.chmod(path, 0o600)
        self.db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    # -- kv -----------------------------------------------------------------------------------------

    def get(self, key: str, default: Any = None) -> Any:
        row = self.db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, key: str, value: Any) -> None:
        if value is None:
            self.db.execute("DELETE FROM kv WHERE key=?", (key,))
        else:
            self.db.execute("INSERT OR REPLACE INTO kv(key, value) VALUES (?, ?)", (key, json.dumps(value)))

    # -- devices ------------------------------------------------------------------------------------

    def devices(self) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT data FROM devices ORDER BY rowid").fetchall()
        return [json.loads(r[0]) for r in rows]

    def device_by_hash(self, token_hash: str) -> dict[str, Any] | None:
        row = self.db.execute("SELECT data FROM devices WHERE token_hash=?", (token_hash,)).fetchone()
        return json.loads(row[0]) if row else None

    def device(self, device_id: str) -> dict[str, Any] | None:
        row = self.db.execute("SELECT data FROM devices WHERE device_id=?", (device_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def save_device(self, device: dict[str, Any], token_hash: str | None = None) -> None:
        if token_hash is None:
            self.db.execute(
                "UPDATE devices SET data=? WHERE device_id=?", (json.dumps(device), device["device_id"])
            )
        else:
            self.db.execute(
                "INSERT OR REPLACE INTO devices(device_id, data, token_hash) VALUES (?, ?, ?)",
                (device["device_id"], json.dumps(device), token_hash),
            )

    def delete_device(self, device_id: str) -> bool:
        return self.db.execute("DELETE FROM devices WHERE device_id=?", (device_id,)).rowcount > 0

    # -- guests -------------------------------------------------------------------------------------

    def guests(self) -> list[dict[str, Any]]:
        return [
            json.loads(r[0]) for r in self.db.execute("SELECT data FROM guests ORDER BY rowid").fetchall()
        ]

    def guest_by_hash(self, token_hash: str) -> dict[str, Any] | None:
        row = self.db.execute("SELECT data FROM guests WHERE token_hash=?", (token_hash,)).fetchone()
        return json.loads(row[0]) if row else None

    def save_guest(self, guest: dict[str, Any], token_hash: str | None = None) -> None:
        if token_hash is None:
            self.db.execute(
                "UPDATE guests SET data=? WHERE guest_id=?", (json.dumps(guest), guest["guest_id"])
            )
        else:
            self.db.execute(
                "INSERT OR REPLACE INTO guests(guest_id, data, token_hash) VALUES (?, ?, ?)",
                (guest["guest_id"], json.dumps(guest), token_hash),
            )

    def delete_guest(self, guest_id: str) -> bool:
        return self.db.execute("DELETE FROM guests WHERE guest_id=?", (guest_id,)).rowcount > 0

    # -- commands -----------------------------------------------------------------------------------

    def command(self, command_id: str) -> tuple[str, str, dict[str, Any]] | None:
        row = self.db.execute(
            "SELECT fingerprint, sender, data FROM commands WHERE command_id=?", (command_id,)
        ).fetchone()
        return (row[0], row[1], json.loads(row[2])) if row else None

    def insert_command(
        self, command_id: str, fingerprint: str, sender: str, data: dict[str, Any], now: float
    ) -> bool:
        """False when the id exists already (the first outcome wins)."""
        try:
            self.db.execute(
                "INSERT INTO commands(command_id, fingerprint, sender, data, updated) VALUES (?, ?, ?, ?, ?)",
                (command_id, fingerprint, sender, json.dumps(data), now),
            )
        except sqlite3.IntegrityError:
            return False
        count = self.db.execute("SELECT COUNT(*) FROM commands").fetchone()[0]
        if count > MAX_COMMANDS:
            self.db.execute(
                "DELETE FROM commands WHERE command_id IN "
                "(SELECT command_id FROM commands ORDER BY updated LIMIT ?)",
                (count - MAX_COMMANDS,),
            )
        return True

    def update_command(self, command_id: str, data: dict[str, Any], now: float) -> None:
        self.db.execute(
            "UPDATE commands SET data=?, updated=? WHERE command_id=?", (json.dumps(data), now, command_id)
        )

    def commands_with_status(self, *statuses: str) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT data FROM commands ORDER BY updated").fetchall()
        out = [json.loads(r[0]) for r in rows]
        return [c for c in out if c.get("status") in statuses]

    # -- history ------------------------------------------------------------------------------------

    def add_history(self, history_id: str, at: float, sender: str, data: dict[str, Any]) -> None:
        self.db.execute(
            "INSERT INTO history(history_id, at, sender, data) VALUES (?, ?, ?, ?)",
            (history_id, at, sender, json.dumps(data)),
        )
        self.db.execute(
            "DELETE FROM history WHERE history_id NOT IN "
            "(SELECT history_id FROM history ORDER BY at DESC LIMIT 500)"
        )

    def history(self, sender: str | None = None) -> list[tuple[str, float, str, dict[str, Any]]]:
        if sender is None:
            rows = self.db.execute(
                "SELECT history_id, at, sender, data FROM history ORDER BY at DESC"
            ).fetchall()
        else:
            rows = self.db.execute(
                "SELECT history_id, at, sender, data FROM history WHERE sender=? ORDER BY at DESC", (sender,)
            ).fetchall()
        return [(r[0], r[1], r[2], json.loads(r[3])) for r in rows]

    def history_row(self, history_id: str) -> tuple[str, float, str, dict[str, Any]] | None:
        row = self.db.execute(
            "SELECT history_id, at, sender, data FROM history WHERE history_id=?", (history_id,)
        ).fetchone()
        return (row[0], row[1], row[2], json.loads(row[3])) if row else None

    def delete_history(self, history_id: str | None = None, sender: str | None = None) -> int:
        if history_id is not None:
            return self.db.execute("DELETE FROM history WHERE history_id=?", (history_id,)).rowcount
        if sender is not None:
            return self.db.execute("DELETE FROM history WHERE sender=?", (sender,)).rowcount
        return self.db.execute("DELETE FROM history").rowcount
