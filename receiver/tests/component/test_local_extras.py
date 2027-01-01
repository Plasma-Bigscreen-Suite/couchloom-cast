"""Focus guards around decision surfaces, integration.submit, art.get, history.replay, the launcher."""

from __future__ import annotations

import asyncio
import base64
import shutil
import sys
import uuid

import pytest
from couchloom_protocol import schemas
from couchloom_protocol.schemas import SchemaError

from couchloom_receiver import daemon as daemon_module
from couchloom_receiver.config import ReceiverConfig
from couchloom_receiver.testing import ui_hooks
from couchloom_receiver.ui import UiServer
from couchloom_receiver.util import ApiError

from ..conftest import COAST, YT, UiClient, cast, fakes_of, guest, pair, settle, short_socket_dir, trust


class FakeCoordinator:
    """Records the calls the receiver makes, like integrations' SurfaceCoordinator."""

    def __init__(self, delay: float = 0.0):
        self.delay = delay
        self.calls: list[tuple] = []
        self.counter = 0
        self.front: str | None = None  # what the bridge says is in front; an exception is raised
        self.looks = 0

    async def in_front(self):
        self.looks += 1
        if isinstance(self.front, Exception):
            raise self.front
        return self.front

    async def opening(self, surface):
        await asyncio.sleep(self.delay)
        self.counter += 1
        ticket = {"n": self.counter, "surface": surface}
        self.calls.append(("opening", surface, ticket["n"]))
        return ticket

    async def closed(self, ticket, *, restore_focus=True):
        self.calls.append(("closed", ticket["surface"], ticket["n"], restore_focus))

    async def close_all(self):
        self.calls.append(("close_all",))


@pytest.fixture
def coordinator(rx):
    fake = FakeCoordinator()
    rx.registry.set_surface_coordinator(fake)
    return fake


async def watching(rx):
    alex, _ = await pair(rx)
    trust(rx, alex, interrupt="play_now")
    await cast(rx, alex, YT)
    await settle(rx)
    fake = rx.registry.surface_coordinator
    if isinstance(fake, FakeCoordinator):  # forget the pairing surface used to set up Alex
        fake.calls.clear()
        fake.counter = 0
    return alex


async def ask(rx, url=COAST):
    jules, _ = await guest(rx)
    result = await cast(rx, jules, url)
    await settle(rx)
    return result["request_id"]


async def test_guard_comes_before_the_surface_event_and_focus_returns(rx, coordinator):
    await watching(rx)
    coordinator.delay = 0.05
    sub, _ = rx.subscribe(rx.owner(), "ui")
    request_id = await ask(rx)
    events = [
        m for m in (sub.queue.get_nowait() for _ in range(sub.queue.qsize())) if m["event"] == "surface"
    ]
    assert coordinator.calls[0] == ("opening", "incoming_cast", 1)
    assert events and events[-1]["data"]["opened"]["kind"] == "incoming_cast"
    rx.decide_request(rx.owner(), request_id, "queue")
    await settle(rx)
    assert coordinator.calls[-1] == ("closed", "incoming_cast", 1, True)


async def test_play_now_keeps_the_new_app_in_front(rx, coordinator):
    await watching(rx)
    request_id = await ask(rx)
    rx.decide_request(rx.owner(), request_id, "play_now")
    await settle(rx)
    assert coordinator.calls[-1] == ("closed", "incoming_cast", 1, False)


async def test_a_stack_restores_once_through_the_first_ticket(rx, coordinator):
    await watching(rx)
    first = await ask(rx)
    rx.pairing_offer()
    maya = rx.pair_start(
        {
            "device_name": "Maya",
            "platform": "android",
            "code": rx.pairing.current_offer().code,
            "client_nonce": "n" * 20,
        },
        address="192.0.2.9",
        transport="native",
    )
    await settle(rx)
    assert [c[:2] for c in coordinator.calls] == [
        ("opening", "incoming_cast"),
        ("opening", "pairing_request"),
    ]
    rx.decide_request(rx.owner(), first, "queue")  # the first closes while another is open
    await settle(rx)
    assert len(coordinator.calls) == 2  # deferred: the first ticket knows the app to go back to
    rx.pair_decide(maya["pairing_id"], False)
    await settle(rx)
    assert coordinator.calls[2:] == [
        ("closed", "pairing_request", 2, False),
        ("closed", "incoming_cast", 1, True),
    ]


async def test_tv_app_leaving_releases_guards_and_shutdown_ends_them(rx, coordinator):
    await watching(rx)
    sub, _ = rx.subscribe(rx.owner(), "ui")
    sub.tv_app = True
    await ask(rx)
    rx.unsubscribe(sub)
    await settle(rx)
    assert coordinator.calls[-1] == ("closed", "incoming_cast", 1, True)
    await ask(rx, "https://youtu.be/dQw4w9WgXcQ")
    await rx.stop()
    assert ("close_all",) in coordinator.calls
    await rx.stop()  # the fixture stops it again too: a second stop is harmless


async def test_a_failing_coordinator_never_blocks_a_surface(rx):
    class Broken(FakeCoordinator):
        async def opening(self, surface):
            raise RuntimeError("bus gone")

    rx.registry.set_surface_coordinator(Broken())
    await watching(rx)
    request_id = await ask(rx)
    assert rx.snapshot(rx.owner())["surface"]["kind"] == "incoming_cast"
    rx.decide_request(rx.owner(), request_id, "decline")
    await settle(rx)


# -- integration.submit -------------------------------------------------------------------------------


def submit_body(**extra):
    return {
        "source": "home_assistant",
        "command_id": uuid.uuid4().hex,
        "input": {"kind": "url", "url": YT},
        "action": "play_now",
        **extra,
    }


async def test_integration_submit_plays_and_dedups(rx):
    body = submit_body(start_time=None)
    result = await rx.integration_submit(body)
    await settle(rx)
    assert rx.now["sender"]["name"] == "Home Assistant" and rx.now["sender"]["role"] == "integration"
    again = await rx.integration_submit(body)
    assert again["command_id"] == result["command_id"] and len(fakes_of(rx).players["vacuumtube"].opens) == 1
    alex, _ = await pair(rx)
    with pytest.raises(ApiError) as error:
        await cast(rx, alex, YT, command_id=body["command_id"])
    assert error.value.code == "conflict"
    schemas.validate("snapshot", rx.snapshot(alex))
    assert rx.snapshot(alex)["now_playing"]["sender"]["name"] == "Home Assistant"


async def test_integration_ask_becomes_a_tv_request(rx):
    await watching(rx)
    result = await rx.integration_submit(submit_body(action="ask", input={"kind": "url", "url": COAST}))
    await settle(rx)
    assert result["status"] == "awaiting_approval" and result["request_id"] in rx.requests
    assert rx.snapshot(rx.owner())["requests"][0]["sender"]["role"] == "integration"
    queued = await rx.integration_submit(submit_body(action="queue", input={"kind": "url", "url": COAST}))
    assert queued["status"] == "queued"


async def test_integration_submit_refusals(rx):
    for bad in (
        submit_body(source="someone"),
        submit_body(action="wake"),
        submit_body(input={"kind": "history", "history_id": "h"}),
        {**submit_body(), "extra": 1},
    ):
        with pytest.raises((SchemaError, ApiError)):
            await rx.integration_submit(bad)
    with pytest.raises(ApiError) as error:
        await rx.integration_submit(submit_body(input={"kind": "url", "url": "https://nothing.invalid/x"}))
    assert error.value.code == "unavailable"


# -- over the socket ----------------------------------------------------------------------------------


@pytest.fixture
async def ui(rx):
    rx.paths.runtime_dir = short_socket_dir()
    server = UiServer(rx, rx.paths.runtime_dir / "ui.sock", ui_hooks(rx, fakes_of(rx)))
    await server.start()
    client = await UiClient.connect(server.path)
    await client.read()
    yield client
    await client.close()
    await server.stop()
    shutil.rmtree(rx.paths.runtime_dir, ignore_errors=True)


async def test_socket_art_get_integration_submit_and_history_replay(rx, ui):
    alex, _ = await pair(rx)
    trust(rx, alex, interrupt="play_now", history=True)
    await rx.settings_set("history.enabled", True)
    await cast(rx, alex, YT)
    await settle(rx)
    art = rx.snapshot(rx.owner())["now_playing"]["media"]["artwork"]
    assert art.startswith("/api/v1/art/")
    picture = await ui.ok("art.get", path=art)
    assert picture["mime"] == "image/jpeg" and base64.b64decode(picture["data"])[:2] == b"\xff\xd8"
    for bad in ("/api/v1/art/nope", "/etc/passwd", "../x", 5):
        reply = await ui.call("art.get", path=bad)
        assert reply["ok"] is False
    reply = await ui.call(
        "integration.submit", **submit_body(action="queue", input={"kind": "url", "url": COAST})
    )
    assert reply["ok"] and reply["result"]["status"] == "queued"
    rows = rx.history_list(rx.owner())["items"]
    assert rows
    replay = await ui.ok("history.replay", history_id=rows[0]["history_id"], action="queue")
    assert replay["status"] == "queued"
    for bad in ({"history_id": "h-missing"}, {"history_id": rows[0]["history_id"], "action": "ask"}):
        assert (await ui.call("history.replay", **bad))["ok"] is False


async def test_art_get_size_limit_and_privacy(rx, monkeypatch):
    import couchloom_receiver.core as core

    alex, _ = await pair(rx)
    await cast(rx, alex, YT)
    await settle(rx)
    art = rx.snapshot(rx.owner())["now_playing"]["media"]["artwork"]
    monkeypatch.setattr(core, "MAX_SOCKET_ART", 10)
    with pytest.raises(ApiError) as error:
        await rx.art_get(rx.owner(), art)
    assert error.value.code == "too_large"
    jules, _ = await guest(rx)
    rx.art.register("immich", "a-italian-01", "photos")
    photo = rx.art.register("immich", "a-italian-01", "photos")
    with pytest.raises(ApiError):
        await rx.art_get(jules, "/api/v1/art/" + photo.rsplit("/", 1)[1])


async def test_launcher_passes_the_surface_kind(tmp_path):
    out = tmp_path / "argv.txt"
    script = f"import sys; open({str(out)!r}, 'w').write(' '.join(sys.argv[1:]))"
    launch = daemon_module._launcher(ReceiverConfig(tv_app_command=[sys.executable, "-c", script]))
    await launch("pairing_request")
    for _ in range(100):
        if out.exists() and out.read_text():
            break
        await asyncio.sleep(0.05)
    assert out.read_text() == "--surface pairing_request"


async def test_home_ends_a_mirror_without_bringing_the_app_back(rx, ui, coordinator):
    alex = await watching(rx)
    for extra, restored in (({}, True), ({"restore_focus": True}, True), ({"restore_focus": False}, False)):
        await rx.mirror_start(alex, {"command_id": uuid.uuid4().hex})
        await settle(rx)
        assert (await ui.call("mirror.stop", restore_focus="no"))["ok"] is False and rx.mirror
        await ui.ok("mirror.stop", **extra)
        await settle(rx)
        assert coordinator.calls[-1][:2] == ("closed", "mirror") and coordinator.calls[-1][3] is restored
