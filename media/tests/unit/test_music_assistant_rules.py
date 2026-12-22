"""Music Assistant: addresses and the message handling of one connection, against an in-memory socket."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import aiohttp
import pytest
from couchloom_adapters.testing import fixtures as fx

from couchloom_media.music_assistant import MAClient, MAError, ws_url


@pytest.mark.parametrize(
    ("url", "ws"),
    [
        ("http://ma.local:8095", "ws://ma.local:8095/ws"),
        ("https://m.example/ws", "wss://m.example/ws"),
        ("https://m.example/ma/", "wss://m.example/ma/ws"),
        ("ws://ma.local:8095/ws", "ws://ma.local:8095/ws"),
    ],
)
def test_ws_url(url, ws):
    assert ws_url(url) == ws


@pytest.mark.parametrize("url", ["ftp://x", "http://", "http://user@ma.local:8095", "ma.local"])
def test_ws_url_refusals(url):
    with pytest.raises(ValueError):
        ws_url(url)


def text(data) -> SimpleNamespace:
    raw = data if isinstance(data, str) else json.dumps(data)
    return SimpleNamespace(type=aiohttp.WSMsgType.TEXT, json=lambda: json.loads(raw))


class FakeSocket:
    """The server side of one connection: ``incoming`` is what the server sends, in order."""

    def __init__(self, *, send_error: Exception | None = None) -> None:
        self.closed = False
        self.sent: list[dict] = []
        self.incoming: asyncio.Queue = asyncio.Queue()
        self.outgoing: asyncio.Queue = asyncio.Queue()
        self.send_error = send_error

    async def send_json(self, data: dict) -> None:
        if self.send_error is not None:
            raise self.send_error
        self.sent.append(data)
        self.outgoing.put_nowait(data)

    def __aiter__(self):
        return self

    async def __anext__(self):
        message = await self.incoming.get()
        if message is None:
            raise StopAsyncIteration
        return message


def client(sock: FakeSocket, timeout: float = 1.0) -> MAClient:
    ma = MAClient("http://ma.local:8095", fx.MA_TOKEN, timeout=timeout)
    ma._ws = sock
    return ma


async def test_replies_partials_errors_and_events():
    sock = FakeSocket()
    ma = client(sock)
    events = []
    ma.listeners.append(events.append)
    reader = asyncio.create_task(ma._read())

    async def serve() -> None:
        first = (await sock.outgoing.get())["message_id"]
        for message in [
            text("not json"),
            text([1, 2]),
            text({"message_id": "someone-else", "result": 1}),
            text({"event": "player_updated", "object_id": fx.ROOM_PLAYER, "data": {}}),
            text({"message_id": first, "partial": True, "result": [{"n": 1}]}),
            text({"message_id": first, "partial": True, "result": None}),
            text({"message_id": first, "result": [{"n": 2}]}),
        ]:
            await sock.incoming.put(message)

    server = asyncio.create_task(serve())
    assert await ma.command("players/all") == [{"n": 1}, {"n": 2}]
    await server
    assert events == [{"event": "player_updated", "object_id": fx.ROOM_PLAYER, "data": {}}]
    assert sock.sent[0]["command"] == "players/all" and sock.sent[0]["args"] == {}

    async def refuse() -> None:
        request = await sock.outgoing.get()
        await sock.incoming.put(text({"message_id": request["message_id"], "error_code": 999}))

    server = asyncio.create_task(refuse())
    with pytest.raises(MAError) as info:
        await ma.command("music/item_by_uri", uri="apple_music://track/1")
    await server
    assert info.value.sent and str(info.value) == "Error"
    assert sock.sent[1]["args"] == {"uri": "apple_music://track/1"}

    async def answer_empty() -> None:
        request = await sock.outgoing.get()
        await sock.incoming.put(text({"message_id": request["message_id"], "result": None}))

    server = asyncio.create_task(answer_empty())
    assert await ma.command("players/cmd/play", player_id=fx.ROOM_PLAYER) is None
    await server
    await sock.incoming.put(None)
    await reader


async def test_a_dropped_connection_fails_the_waiting_command():
    sock = FakeSocket()
    ma = client(sock)
    reader = asyncio.create_task(ma._read())
    gave_up = asyncio.get_running_loop().create_future()
    gave_up.cancel()
    ma._pending["earlier"] = gave_up  # a command that already gave up is left alone
    pending = asyncio.create_task(ma.command("players/all"))
    await sock.outgoing.get()
    await sock.incoming.put(SimpleNamespace(type=aiohttp.WSMsgType.CLOSE))
    with pytest.raises(MAError) as info:
        await pending
    assert str(info.value) == "Music Assistant disconnected" and info.value.sent
    await reader
    assert list(ma._pending) == ["earlier"]


async def test_command_send_failure_and_timeout():
    with pytest.raises(MAError) as info:
        await MAClient("http://ma.local:8095", fx.MA_TOKEN).command("players/all")
    assert str(info.value) == "Music Assistant is not connected"
    broken = client(FakeSocket(send_error=ConnectionResetError("reset")))
    with pytest.raises(MAError) as info:
        await broken.command("players/all")
    assert not info.value.sent and broken._pending == {}
    silent = client(FakeSocket(), timeout=0.05)
    with pytest.raises(MAError) as info:
        await silent.command("players/all")
    assert info.value.code == "timeout" and info.value.sent and silent._pending == {}
