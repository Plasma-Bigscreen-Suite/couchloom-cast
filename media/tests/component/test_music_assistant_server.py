"""Music Assistant over its real WebSocket wire, against fakes on loopback."""

from __future__ import annotations

import asyncio
import json
import os

import pytest
from aiohttp import web
from couchloom_adapters.testing import fixtures as fx
from couchloom_adapters.testing.web import start

from couchloom_media.music_assistant import MAClient, MAError, MusicAssistantConnection
from couchloom_media.private import read_private_json, write_private_json


@pytest.fixture
async def scripted():
    """``await scripted(first, reply)``: a WebSocket server that sends ``first`` on connect and
    answers every command with ``reply(message)`` (a dict, or None for no answer)."""
    runners = []

    async def make(first, reply=lambda message: None) -> str:
        async def handler(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            await (ws.send_str(first) if isinstance(first, str) else ws.send_json(first))
            async for message in ws:
                answer = reply(message.json())
                if answer is not None:
                    await ws.send_json(answer)
            return ws

        app = web.Application()
        app.router.add_get("/ws", handler)
        runner, port = await start(app)
        runners.append(runner)
        return f"http://127.0.0.1:{port}"

    yield make
    for runner in runners:
        await runner.cleanup()


INFO = {"server_id": "fixture-ma", "schema_version": 28}


async def test_connect_checks_the_server_and_the_token(scripted):
    for first in ({"hello": "world"}, ["not", "info"]):
        url = await scripted(first)
        with pytest.raises(MAError) as info:
            await MAClient(url, fx.MA_TOKEN).connect()
        assert str(info.value) == "This is not a Music Assistant server"
    with pytest.raises(MAError) as info:
        await MAClient(await scripted("not json"), fx.MA_TOKEN).connect()
    assert str(info.value) == "Music Assistant cannot be reached"
    falsy = await scripted(INFO, lambda m: {"message_id": m["message_id"], "result": None})
    refused = MAClient(falsy, fx.MA_TOKEN)
    with pytest.raises(MAError) as info:
        await refused.connect()
    assert info.value.code == "sign_in_required" and not refused.connected
    silent = MAClient(await scripted(INFO), fx.MA_TOKEN, timeout=0.2)
    with pytest.raises(MAError) as info:
        await silent.connect()
    assert info.value.code == "sign_in_required" and not silent.connected
    dead = MAClient("http://127.0.0.1:9", fx.MA_TOKEN, timeout=2)
    with pytest.raises(MAError) as info:
        await dead.connect()
    assert info.value.code == "provider_unavailable"


async def test_client_against_the_fake_server(ma):
    client = MAClient(ma.url, fx.MA_TOKEN)
    await client.connect()
    await client.connect()  # already connected: nothing new
    assert client.server_info["server_id"] == "fixture-ma"
    assert [p["player_id"] for p in await client.command("players/all")] == [
        fx.ROOM_PLAYER,
        fx.KITCHEN_PLAYER,
    ]
    with pytest.raises(MAError) as info:
        await client.command("does/not/exist")
    assert info.value.sent
    await client.close()
    assert not client.connected
    with pytest.raises(MAError):
        await client.command("players/all")
    await client.close()  # twice is harmless
    ma.schema = 27  # older servers have no auth step
    old = MAClient(f"http://127.0.0.1:{ma.port}", fx.MA_TOKEN)
    await old.connect()
    assert await old.command("players/all")
    assert not any(name == "auth" for name, _args in ma.commands)
    await old.close()


async def test_connection_configure_test_and_secrets(tmp_path, ma):
    conn = MusicAssistantConnection(tmp_path / "c")
    assert (await conn.status()).state == "not_configured" and (await conn.test()).state == "not_configured"
    assert conn.describe()["fields"][0]["value"] is None and conn.players() == {}
    with pytest.raises(MAError):
        await conn.get_client()
    assert (await conn.configure({"url": "ftp://x", "token": fx.MA_TOKEN})).state == "error"
    assert (await conn.configure({"url": ma.url, "token": "short"})).state == "error"
    bad_player = await conn.configure({"url": ma.url, "token": fx.MA_TOKEN, "player_id": "a\nb"})
    assert bad_player.detail == "Choose this room's speaker"
    bad = await conn.configure({"url": ma.url, "token": "y" * 40, "player_id": fx.ROOM_PLAYER})
    assert bad.state == "error" and "refused" in bad.detail and not conn.path.exists()
    ok = await conn.configure({"url": ma.url, "token": fx.MA_TOKEN, "player_id": fx.ROOM_PLAYER})
    assert ok.state == "connected" and ok.detail == "Speaker: Living Room speaker"
    assert await conn.status() == ok
    described = conn.describe()
    assert fx.MA_TOKEN not in json.dumps(described) and conn.path.stat().st_mode & 0o777 == 0o600
    assert described["fields"][2]["value"] == fx.ROOM_PLAYER
    assert conn.players() == {"": fx.ROOM_PLAYER}
    missing = await conn.configure({"url": ma.url, "player_id": "attic"})  # token kept
    assert missing.state == "error" and "not in Music Assistant" in missing.detail
    assert read_private_json(conn.path)["player_id"] == fx.ROOM_PLAYER  # the failed change was rolled back
    anywhere = await conn.configure({"url": ma.url})  # no speaker chosen: any server will do
    assert anywhere.state == "connected" and anywhere.detail is None
    assert conn.players() == {}
    client = await conn.get_client()
    assert await conn.get_client() is client  # same server: same connection
    await conn.close()  # the receiver stops: the socket ends, the settings stay
    assert not client.connected and conn.client is None and conn.settings()
    await conn.close()
    assert (await conn.disconnect()).state == "not_configured" and conn.client is None
    assert (await conn.disconnect()).state == "not_configured"  # nothing left to close


async def test_choosing_the_speaker_changes_nothing_else(tmp_path, ma):
    conn = MusicAssistantConnection(tmp_path / "c")
    assert (await conn.configure({"player_id": fx.ROOM_PLAYER})).state == "error"  # no server yet
    await conn.configure({"url": ma.url, "token": fx.MA_TOKEN})
    choices = conn.describe()["fields"][2]["choices"]
    assert {"id": fx.KITCHEN_PLAYER, "name": "Kitchen"} in choices and len(choices) == 2
    chosen = await conn.configure({"player_id": fx.KITCHEN_PLAYER})
    assert chosen.detail == "Speaker: Kitchen" and conn.players() == {"": fx.KITCHEN_PLAYER}
    assert read_private_json(conn.path)["token"] == fx.MA_TOKEN
    await conn.configure({"token": fx.MA_TOKEN})  # a new token keeps the speaker
    assert conn.players() == {"": fx.KITCHEN_PLAYER}
    await conn.disconnect()


async def test_the_status_is_what_is_true_now(tmp_path, ma):
    conn = MusicAssistantConnection(tmp_path / "c")
    write_private_json(conn.path, {"url": ma.url, "token": fx.MA_TOKEN})
    assert (await conn.status()).state == "connected"  # asked, not assumed
    asked = len(ma.commands)
    assert (await conn.status()).state == "connected" and len(ma.commands) == asked
    await conn.client.close()
    assert (await conn.status()).state == "connected" and len(ma.commands) > asked
    write_private_json(conn.path, {"url": ma.url, "token": "y" * 40})
    await conn.client.close()
    conn.client = None
    refused = await conn.status()
    assert refused.state == "error" and "refused" in refused.detail
    client = conn.client
    assert await conn.status() is refused and conn.client is client  # a refused token is not tried again
    await conn.disconnect()


async def test_rooms_and_a_moved_server(tmp_path, ma):
    conn = MusicAssistantConnection(tmp_path / "c")
    write_private_json(
        conn.path,
        {
            "url": ma.url,
            "token": fx.MA_TOKEN,
            "player_id": fx.ROOM_PLAYER,
            "rooms": {"Kitchen": fx.KITCHEN_PLAYER, "Attic": 7},
        },
    )
    assert conn.players() == {"Kitchen": fx.KITCHEN_PLAYER, "": fx.ROOM_PLAYER}
    first = await conn.get_client()
    moved = f"http://localhost:{ma.port}"
    write_private_json(conn.path, {**read_private_json(conn.path), "url": moved, "rooms": []})
    second = await conn.get_client()
    assert second is not first and not first.connected and second.url == f"ws://localhost:{ma.port}/ws"
    assert conn.players() == {"": fx.ROOM_PLAYER}
    await conn.disconnect()


def test_stored_settings_must_be_private_and_complete(tmp_path):
    conn = MusicAssistantConnection(tmp_path / "c")
    write_private_json(conn.path, {"url": "http://ma.local:8095"})
    assert conn.settings() is None  # no token
    write_private_json(conn.path, {"url": "http://ma.local:8095", "token": fx.MA_TOKEN})
    os.chmod(conn.path, 0o644)
    assert conn.settings() is None and conn.players() == {}
    conn.path.write_text("{oops")
    os.chmod(conn.path, 0o600)
    assert conn.settings() is None


async def test_stopping_while_it_connects_leaves_no_open_session():
    """A receiver stopped during the handshake must not leave a socket (and a traceback) behind."""
    accepted = asyncio.Event()

    async def silent(reader, writer):
        accepted.set()
        await reader.read()
        writer.close()

    async with await asyncio.start_server(silent, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        client = MAClient(f"http://127.0.0.1:{port}", "fixture-token-0123456789")
        task = asyncio.create_task(client.connect())
        await asyncio.wait_for(accepted.wait(), 5)
        session = client._session
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert session.closed and client._session is None
