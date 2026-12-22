"""The local UI socket's refusals: another user, an endless line, a client that resets."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket

import pytest

import couchloom_receiver.ui as ui_module
from couchloom_receiver.ui import MAX_LINE, UiServer

from ..conftest import short_socket_dir


@pytest.fixture
async def server(rx):
    rx.paths.runtime_dir = short_socket_dir()
    ui = UiServer(rx, rx.paths.runtime_dir / "ui.sock")
    await ui.start()
    yield ui
    await ui.stop()
    shutil.rmtree(rx.paths.runtime_dir, ignore_errors=True)


async def until(condition) -> None:
    for _ in range(2000):
        if condition():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition never held")


async def test_another_users_client_is_refused(rx, server, monkeypatch, caplog):
    monkeypatch.setattr(ui_module, "_peer_uid", lambda writer: os.getuid() + 1)
    reader, writer = await asyncio.open_unix_connection(str(server.path))
    assert await asyncio.wait_for(reader.read(), 5) == b""  # closed before any snapshot
    writer.close()
    assert "Refused a local UI client of another user" in caplog.text
    assert rx.subscribers == set()


async def test_a_line_that_never_ends_is_refused(rx, server):
    reader, writer = await asyncio.open_unix_connection(str(server.path), limit=2**22)
    snapshot = json.loads(await asyncio.wait_for(reader.readline(), 5))
    assert snapshot["type"] == "snapshot"
    writer.write(b"x" * (MAX_LINE + 1024))
    await writer.drain()
    reply = json.loads(await asyncio.wait_for(reader.readline(), 5))
    assert reply == {"id": None, "ok": False, "error": {"code": "too_large", "message": "Line too long"}}
    assert await asyncio.wait_for(reader.read(), 5) == b""  # and the connection ends
    writer.close()
    await until(lambda: not rx.subscribers)


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="a reset on close is Linux behaviour")
async def test_a_client_that_resets_is_cleaned_up(rx, server):
    loop = asyncio.get_running_loop()
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.setblocking(False)
    await loop.sock_connect(client, str(server.path))
    readable = loop.create_future()
    loop.add_reader(client.fileno(), lambda: readable.done() or readable.set_result(None))
    await asyncio.wait_for(readable, 5)  # the snapshot is waiting, unread
    loop.remove_reader(client.fileno())
    await until(lambda: len(rx.subscribers) == 1)
    client.close()  # closing with unread data resets the connection
    await until(lambda: not rx.subscribers)
