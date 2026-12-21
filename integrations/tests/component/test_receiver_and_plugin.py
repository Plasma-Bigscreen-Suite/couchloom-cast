"""The UI-socket client against a stand-in receiver, and the plugin's registration."""

import asyncio
import json
import os
from pathlib import Path

import pytest
from couchloom_protocol.ports import Connection, RoomControl, StatePublisher

from couchloom_integrations import plugin
from couchloom_integrations.receiver_client import ReceiverError, UiSocketReceiver, socket_path


async def serve(path: Path, answer):
    received = []

    async def handle(reader, writer):
        writer.write(b'{"type":"snapshot","revision":1}\n')
        writer.write(b'{"type":"event","revision":2,"event":"queue","data":{}}\n')
        await writer.drain()
        line = await reader.readline()
        request = json.loads(line)
        received.append(request)
        writer.write((json.dumps({"id": "someone-else", "ok": True, "result": {}}) + "\n").encode())
        writer.write((json.dumps(answer(request)) + "\n").encode())
        await writer.drain()
        writer.close()

    server = await asyncio.start_unix_server(handle, path=str(path))
    return server, received


@pytest.fixture
def sock_path():
    folder = Path(os.environ["XDG_RUNTIME_DIR"]) / "couchloom-cast"
    folder.mkdir(mode=0o700)
    return folder / "ui.sock"


async def test_submit_skips_events_and_returns_the_reply(sock_path):
    assert socket_path() == sock_path
    server, received = await serve(
        sock_path, lambda r: {"id": r["id"], "ok": True, "result": {"status": "queued", "command_id": "x"}}
    )
    result = await UiSocketReceiver().submit(
        command_id="x", url="https://youtu.be/abc", action="queue", start_time=None
    )
    assert result == {"status": "queued", "command_id": "x"}
    assert received[0]["command"] == "integration.submit"
    assert received[0]["source"] == "home_assistant"
    assert received[0]["input"] == {"kind": "url", "url": "https://youtu.be/abc"}
    server.close()


def ok(request, result):
    return {"id": request["id"], "ok": True, "result": result}


def unknown(request):
    return {"id": request["id"], "ok": False, "error": {"code": "not_found", "message": "Unknown command"}}


OWNER_STATE = {"tv": {"id": "tv-1"}, "now_playing": {"item_id": "i-alpine", "status": "playing"}}


async def test_without_integration_submit_it_resolves_and_submits_as_a_queue_entry(sock_path):
    def answer(request):
        return {
            "integration.submit": lambda: unknown(request),
            "state": lambda: ok(request, OWNER_STATE),
            "resolve": lambda: ok(request, {"preview_id": "p-1"}),
            "commands.submit": lambda: ok(request, {"status": "queued", "command_id": request["command_id"]}),
        }[request["command"]]()

    server, received = await serve(sock_path, answer)
    result = await UiSocketReceiver().submit(
        command_id="c-1", url="https://youtu.be/abc", action="ask", start_time=734.0
    )
    assert result == {"status": "queued", "command_id": "c-1"}
    assert [r["command"] for r in received] == ["integration.submit", "state", "resolve", "commands.submit"]
    assert received[2]["input"] == {"kind": "url", "url": "https://youtu.be/abc"}
    submitted = {k: v for k, v in received[3].items() if k != "id"}
    assert submitted == {
        "command": "commands.submit",
        "command_id": "c-1",
        "tv_id": "tv-1",
        "preview_id": "p-1",
        "candidate": 0,
        "action": "queue",  # the owner's socket cannot ask: never interrupt for Home Assistant
        "start_time": 734.0,
    }
    received.clear()
    await UiSocketReceiver().submit(
        command_id="c-2", url="https://youtu.be/abc", action="play_now", start_time=None
    )
    assert received[3]["action"] == "play_now" and "start_time" not in received[3]
    server.close()


async def test_a_link_that_resolves_to_nothing_is_unavailable(sock_path):
    def answer(request):
        if request["command"] == "integration.submit":
            return unknown(request)
        return ok(request, {"tv": {"id": "tv-1"}} if request["command"] == "state" else {})

    server, _ = await serve(sock_path, answer)
    with pytest.raises(ReceiverError) as failed:
        await UiSocketReceiver().submit(
            command_id="c", url="https://a.example/", action="queue", start_time=None
        )
    assert failed.value.code == "unavailable"
    server.close()


async def test_control_targets_what_plays_now(sock_path):
    states = [OWNER_STATE, {"tv": {"id": "tv-1"}, "now_playing": None}]

    def answer(request):
        if request["command"] == "state":
            return ok(request, states[0])
        return ok(request, {"ok": True})

    server, received = await serve(sock_path, answer)
    await UiSocketReceiver().control("pause")
    assert received[1]["command"] == "control.pause" and received[1]["item_id"] == "i-alpine"
    assert len(received[1]["command_id"]) == 36
    states.pop(0)
    with pytest.raises(ReceiverError) as idle:
        await UiSocketReceiver().control("stop")
    assert idle.value.code == "not_found" and received[-1]["command"] == "state"
    server.close()


async def test_errors_and_absence(sock_path):
    with pytest.raises(ReceiverError) as missing:
        await UiSocketReceiver().control("stop")
    assert missing.value.code == "unavailable"
    server, received = await serve(
        sock_path, lambda r: {"id": r["id"], "ok": False, "error": {"code": "forbidden", "message": "no"}}
    )
    with pytest.raises(ReceiverError) as refused:
        await UiSocketReceiver().submit(
            command_id="c", url="https://a.example/", action="queue", start_time=None
        )
    assert refused.value.code == "forbidden" and [r["command"] for r in received] == ["integration.submit"]
    server.close()


class Registry:
    def __init__(self, config_dir):
        self.config_dir = config_dir
        self.room = None
        self.publishers = []
        self.connections = []
        self.surfaces = None

    def set_room_control(self, room):
        self.room = room

    def add_publisher(self, publisher):
        self.publishers.append(publisher)

    def add_connection(self, connection):
        self.connections.append(connection)

    def set_surface_coordinator(self, surfaces):
        self.surfaces = surfaces


async def test_register_provides_the_ports(tmp_path):
    registry = Registry(tmp_path)
    plugin.register(registry)
    assert isinstance(registry.room, RoomControl)
    assert all(isinstance(p, StatePublisher) for p in registry.publishers) and len(registry.publishers) == 2
    assert isinstance(registry.connections[0], Connection) and registry.connections[0].id == "home_assistant"
    assert registry.surfaces is registry.couchloom_integrations.surfaces
    # No session bus in tests: publishing and reading state still work and change nothing.
    await registry.publishers[0].publish({"receiver": {"state": "ready"}})
    await registry.publishers[1].publish({"queue": {"items": []}})
    assert (await registry.room.state()).volume.mode == "none"
    assert (await registry.connections[0].status()).state == "off"
