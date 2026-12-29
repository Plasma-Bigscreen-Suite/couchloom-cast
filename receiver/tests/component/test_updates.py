"""Updates through the receiver (CONTRACT section 12): the owner snapshot's `update` block, the
`update` event when the updater's state.json changes, `update.request` refused while something
plays unless forced, and `update.status` for the host's updater, over the real UI socket."""

from __future__ import annotations

import asyncio
import json
import shutil

import pytest
from couchloom_protocol import schemas

from couchloom_receiver.ui import UiServer
from couchloom_receiver.updates import STARTUP_SECONDS, Updates
from couchloom_receiver.util import iso

from ..conftest import FakeClock, UiClient, cast, make_receiver, pair, settle, short_socket_dir, trust


@pytest.fixture
async def rx(paths):
    receiver, _ = make_receiver(paths)
    receiver.update_poll = 0.02
    await receiver.start()
    yield receiver
    await receiver.stop()


@pytest.fixture
async def ui(rx):
    rx.paths.runtime_dir = short_socket_dir()
    server = UiServer(rx, rx.paths.runtime_dir / "ui.sock")
    await server.start()
    client = await UiClient.connect(server.path)
    client.snapshot = await client.read()
    yield client
    await client.close()
    await server.stop()
    shutil.rmtree(rx.paths.runtime_dir, ignore_errors=True)


def write_state(rx, **values):
    folder = rx.paths.state_dir / "update"
    folder.mkdir(parents=True, exist_ok=True)
    body = {
        "phase": "idle",
        "phase_at": iso(rx.clock.time()),
        "version": "0.3.2",
        "install": "user",
        **values,
    }
    (folder / "state.json").write_text(json.dumps(body))


async def next_update_event(client: UiClient) -> dict:
    while True:
        message = await client.read()
        if message.get("event") == "update":
            schemas.validate("event", message)
            return message["data"]


async def test_the_owner_snapshot_carries_the_update_block_and_the_setting(rx, ui):
    schemas.validate("snapshot", ui.snapshot)
    assert ui.snapshot["update"]["available"] is False and ui.snapshot["update"]["phase"] == "idle"
    assert ui.snapshot["settings"]["update.auto"] is True
    refused = await ui.call("update.request")
    assert refused["ok"] is False and refused["error"]["code"] == "unavailable"
    assert not (rx.paths.state_dir / "update" / "request").exists()
    # phones never see it
    phone, _ = await pair(rx)
    assert "update" not in rx.snapshot(phone)


async def test_state_changes_reach_the_tv_as_update_events(rx, ui):
    write_state(rx, phase="downloading", latest="0.4.0")
    data = await asyncio.wait_for(next_update_event(ui), 5)
    assert data["available"] and data["phase"] == "downloading" and data["latest"] == "0.4.0"
    write_state(
        rx,
        version="0.4.0",
        last={
            "outcome": "updated",
            "from": "0.3.2",
            "to": "0.4.0",
            "trigger": "timer",
            "at": iso(rx.clock.time()),
        },
    )
    data = await asyncio.wait_for(next_update_event(ui), 5)
    assert data["phase"] == "idle" and data["version"] == "0.4.0" and data["last"]["outcome"] == "updated"
    # the automatic-updates switch is an ordinary setting
    await ui.ok("settings.set", key="update.auto", value=False)
    assert json.loads((rx.paths.config_dir / "settings.json").read_text())["update.auto"] is False
    refused = await ui.call("settings.set", key="update.auto", value="no")
    assert refused["error"]["code"] == "invalid_request"


async def test_update_now_leaves_a_request_for_the_host(rx, ui):
    write_state(rx)
    await settle(rx)
    status = await ui.ok("update.status")
    schemas.validate("update_status", status)
    assert status["busy"] is None
    view = await ui.ok("update.request")
    assert view["phase"] == "requested"
    request = json.loads((rx.paths.state_dir / "update" / "request").read_text())
    schemas.validate("update_request", request)
    assert request["force"] is False
    # pressing again while it is under way changes nothing
    (rx.paths.state_dir / "update" / "request").unlink()
    again = await ui.ok("update.request", force=False)
    assert again["phase"] == "requested" and not (rx.paths.state_dir / "update" / "request").exists()
    bad = await ui.call("update.request", force="yes")
    assert bad["error"]["code"] == "invalid_request"


async def test_while_something_plays_update_now_must_be_forced(rx, ui):
    write_state(rx)
    phone, _ = await pair(rx)
    trust(rx, phone, interrupt="play_now")
    await cast(rx, phone)
    await settle(rx)
    assert rx.busy_reason() == "playing"
    assert (await ui.ok("update.status"))["busy"] == "playing"
    refused = await ui.call("update.request")
    assert refused["ok"] is False and refused["error"]["code"] == "conflict"
    assert not (rx.paths.state_dir / "update" / "request").exists()
    await ui.ok("update.request", force=True)
    assert json.loads((rx.paths.state_dir / "update" / "request").read_text())["force"] is True


async def test_while_a_phone_uses_the_assistant_update_now_must_be_forced(rx, ui):
    write_state(rx)
    await settle(rx)
    rx.voice.running = object()
    status = await ui.ok("update.status")
    schemas.validate("update_status", status)
    assert status["busy"] == "assistant"
    refused = await ui.call("update.request")
    assert refused["error"] == {
        "code": "conflict",
        "message": "An update now would stop a request to the assistant",
    }
    await ui.ok("update.request", force=True)
    rx.voice.running = None
    assert (await ui.ok("update.status"))["busy"] is None


async def test_mirroring_photos_and_transfers_count_as_busy(rx):
    assert rx.busy_reason() is None
    rx.transfers["t-1"] = {"owner": "x", "info": {"state": "receiving"}}
    assert rx.busy_reason() == "transfer"
    rx.transfers["t-1"]["info"]["state"] = "ready"
    assert rx.busy_reason() is None
    rx.photos = {"playing": True}
    assert rx.busy_reason() == "playing"
    rx.photos = {"playing": False}
    assert rx.busy_reason() is None
    rx.mirror = {"mirror_id": "m-1"}
    assert rx.busy_reason() == "mirroring"
    rx.mirror = None
    assert rx.busy_reason() is None


async def test_after_waking_the_receiver_asks_for_the_update_that_failed(rx, ui):
    failed = {"outcome": "failed", "reason": "offline", "trigger": "timer", "at": iso(rx.clock.time())}
    write_state(rx, last=failed)
    clock = FakeClock(rx.clock.time())
    rx.updates = Updates(rx.paths.state_dir / "update", "0.3.2", clock)
    request = rx.paths.state_dir / "update" / "request"
    assert (await asyncio.wait_for(next_update_event(ui), 5))["last"]["outcome"] == "failed"

    async def wake():
        clock.now += 8 * 3600  # asleep: only the wall clock went on
        await asyncio.sleep(5 * rx.update_poll)
        clock.advance(STARTUP_SECONDS)
        await asyncio.sleep(5 * rx.update_poll)

    # automatic updates are off: nothing happens by itself
    await ui.ok("settings.set", key="update.auto", value=False)
    await wake()
    assert not request.exists()
    await ui.ok("settings.set", key="update.auto", value=True)
    await wake()
    body = json.loads(request.read_text())
    schemas.validate("update_request", body)
    assert body["auto"] is True and body["force"] is False
