"""The bridge link on real sockets: a scripted WebSocket server, and Control on a private bus."""

from __future__ import annotations

import asyncio
import json
import socket

import pytest
from aiohttp import WSMsgType, web

from couchloom_adapters.bridge import CONTROL_NAME, CONTROL_PATH, BridgeError, BridgeLink
from couchloom_adapters.testing.fake_bridge import control_interface

TOKEN = "fixture-bridge-token-0123456789abcdef0123"
STATE = {"type": "state", "apps": [{"id": "vacuumtube", "installed": True}]}


class Scripted:
    """A one-route WebSocket server whose behaviour per connection is a coroutine ``script(ws)``."""

    def __init__(self, script, *, status: int | None = None):
        self.script = script
        self.status = status
        self.received: list[dict] = []
        self.runner: web.AppRunner | None = None

    async def handler(self, request: web.Request):
        if self.status is not None:
            raise web.HTTPInternalServerError()
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await self.script(ws, self)
        return ws

    async def receive(self, ws) -> dict:
        message = await ws.receive()
        data = json.loads(message.data)
        self.received.append(data)
        return data

    async def __aenter__(self):
        app = web.Application()
        app.router.add_get("/ws", self.handler)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/ws"
        return self

    async def __aexit__(self, *exc):
        await self.runner.cleanup()


async def hold(ws, _server):
    await ws.send_json(STATE)
    async for _message in ws:
        pass


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_a_bridge_that_is_not_running_or_refuses():
    link = BridgeLink(url=f"http://127.0.0.1:{free_port()}/ws", token=TOKEN, timeout=2)
    with pytest.raises(BridgeError) as down:
        await link.connect()
    assert (
        down.value.code == "player_unreachable" and link.last_error == "The Bigscreen Bridge is not running"
    )
    async with Scripted(hold, status=500) as server:
        link = BridgeLink(url=server.url, token=TOKEN)
        with pytest.raises(BridgeError):
            await link.connect()
        assert link.last_error == "Bridge error" and not link.connected


async def test_a_server_that_does_not_speak_the_protocol():
    async def nonsense(ws, _server):
        await ws.send_str("hello")

    async with Scripted(nonsense) as server:
        link = BridgeLink(url=server.url, token=TOKEN)
        with pytest.raises(BridgeError):
            await link.connect()
        assert link.last_error == "The Bigscreen Bridge is not running" and link.snapshot is None


async def test_frames_that_are_not_ours_are_skipped_and_state_is_followed():
    async def chatty(ws, server):
        await ws.send_json({"type": "hello"})  # not a state frame: no snapshot yet
        request = await server.receive(ws)
        await ws.send_str("not json")
        await ws.send_json([1, 2, 3])
        await ws.send_json({"type": "result", "id": "someone-else", "ok": True})
        await ws.send_json(STATE)
        await ws.send_json({"type": "result", "id": request["id"], "ok": True, "result": {"delivery": "x"}})
        await ws.send_json({"type": "result", "id": request["id"], "ok": True, "result": "late duplicate"})
        busy = await server.receive(ws)
        await ws.send_json({"type": "result", "id": busy["id"], "ok": False, "error": {"code": "busy"}})
        async for _message in ws:
            pass

    async with Scripted(chatty) as server:
        link = BridgeLink(url=server.url, token=TOKEN)
        seen = []
        link.subscribe(seen.append)
        await link.connect()
        assert link.snapshot is None and link.connected
        await link.connect()  # already connected: nothing new
        assert await link.ws_request("open", rid="r1", app="vacuumtube") == {"delivery": "x"}
        assert seen == [STATE] and link.app("vacuumtube") == STATE["apps"][0]
        with pytest.raises(BridgeError) as busy:
            await link.ws_request("open", app="vacuumtube")
        assert busy.value.code == "busy" and not busy.value.sent and str(busy.value) == "Bridge error"
        assert server.received[0] == {"id": "r1", "command": "open", "app": "vacuumtube"}
        await link.close()
        assert not link.connected


async def test_a_dropped_connection_fails_waiting_requests_as_uncertain():
    async def drops(ws, server):
        await ws.send_json(STATE)
        await server.receive(ws)
        await ws.send_bytes(b"\x00binary")  # not text: the link stops reading

    async with Scripted(drops) as server:
        link = BridgeLink(url=server.url, token=TOKEN)
        with pytest.raises(BridgeError) as dropped:
            await link.ws_request("open", app="vacuumtube")
        assert dropped.value.code == "timeout" and dropped.value.sent
        await link.close()


async def test_an_unanswered_request_times_out_as_uncertain():
    async with Scripted(hold) as server:
        link = BridgeLink(url=server.url, token=TOKEN)
        with pytest.raises(BridgeError) as late:
            await link.ws_request("open", timeout=0.1, app="vacuumtube")
        assert late.value.code == "timeout" and late.value.sent and not link._pending
        await link.close()


async def test_a_send_that_fails_was_never_sent():
    async with Scripted(hold) as server:
        link = BridgeLink(url=server.url, token=TOKEN)
        await link.connect()

        async def broken(_data):
            raise ConnectionResetError("Cannot write to closing transport")

        link._ws.send_json = broken
        with pytest.raises(BridgeError) as failed:
            await link.ws_request("open", app="vacuumtube")
        assert failed.value.code == "player_unreachable" and not failed.value.sent and not link._pending
        await link.close()


async def test_transport_goes_over_the_private_bus_control_interface(private_bus, bridge):
    from dbus_next.aio import MessageBus

    service = await MessageBus(bus_address=private_bus.address).connect()
    service.export(CONTROL_PATH, control_interface(bridge))
    await service.request_name(CONTROL_NAME)
    link = BridgeLink(url=bridge.url, token=bridge.token, timeout=5)  # no injected control: D-Bus
    try:
        await link.connect()
        before = len(bridge.ws_requests)
        assert (await link.control("focus", app="stremio")) == {"app": "stremio"}
        with pytest.raises(BridgeError) as missing:  # the bridge's closed error codes on Control
            await link.control("pause", app="couchside")
        assert missing.value.code == "not_ready" and not missing.value.sent
        assert len(bridge.ws_requests) == before  # nothing went over the WebSocket
        bus = link._bus
        assert bus is not None and bus.connected
        await link.control("focus", app="stremio")
        assert link._bus is bus  # one connection, reused
    finally:
        await link.close()
        service.disconnect()
    assert link._bus is None


async def test_without_a_control_service_transport_uses_the_websocket(private_bus, bridge):
    link = BridgeLink(url=bridge.url, token=bridge.token, timeout=5)
    try:
        assert await link.control("focus", app="stremio") == {"app": "stremio"}
        assert bridge.ws_requests[-1]["command"] == "focus"  # Control was not there: WebSocket
    finally:
        await link.close()


async def test_an_unreachable_bus_falls_back_to_the_websocket(tmp_path, monkeypatch, bridge):
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", f"unix:path={tmp_path}/no-bus")
    link = BridgeLink(url=bridge.url, token=bridge.token, timeout=5)
    try:
        assert await link._control_call(json.dumps({"id": "x", "command": "get_state"})) is None
        assert await link.control("focus", app="stremio") == {"app": "stremio"}
    finally:
        await link.close()


async def test_websocket_messages_the_fake_bridge_does_not_understand(bridge):
    import aiohttp

    async with aiohttp.ClientSession() as session:
        async with session.get(bridge.url, headers={"Origin": "https://evil.example"}) as refused:
            assert refused.status == 401
        headers = {"Authorization": f"Bearer {bridge.token}"}
        async with session.ws_connect(bridge.url, headers=headers) as ws:
            assert (await ws.receive_json())["type"] == "state"
            await ws.send_str("not json")
            reply = await ws.receive_json()
            assert (
                reply["ok"] is False and reply["error"]["code"] == "invalid_request" and reply["id"] is None
            )
            await ws.send_bytes(b"\x00")
            closing = await ws.receive()
            assert closing.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.CLOSING)


async def test_stopping_while_it_connects_leaves_no_open_session():
    """A receiver stopped during the handshake must not leave a socket (and a traceback) behind."""
    accepted = asyncio.Event()

    async def silent(reader, writer):
        accepted.set()
        await reader.read()
        writer.close()

    async with await asyncio.start_server(silent, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        client = BridgeLink(url=f"http://127.0.0.1:{port}/ws", token=TOKEN)
        task = asyncio.create_task(client.connect())
        await asyncio.wait_for(accepted.wait(), 5)
        session = client._session
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert session.closed and client._session is None
