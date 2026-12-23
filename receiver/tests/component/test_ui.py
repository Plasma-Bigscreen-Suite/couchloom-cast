"""The local UI socket: owner snapshot, events, every TV command, socket permissions."""

from __future__ import annotations

import json
import logging
import shutil
import stat
import uuid

import pytest
from couchloom_protocol import schemas
from couchloom_protocol.ports import Problem, ServiceStatus

from couchloom_receiver.testing import ui_hooks
from couchloom_receiver.ui import UiServer

from ..conftest import COAST, YT, UiClient, cast, fakes_of, guest, pair, settle, short_socket_dir, trust


@pytest.fixture
async def ui(rx):
    rx.paths.runtime_dir = short_socket_dir()
    server = UiServer(rx, rx.paths.runtime_dir / "ui.sock", ui_hooks(rx, fakes_of(rx)))
    await server.start()
    client = await UiClient.connect(server.path)
    snapshot = await client.read()
    schemas.validate("snapshot", snapshot)
    assert snapshot["you"]["role"] == "owner"
    yield client
    await client.close()
    await server.stop()
    shutil.rmtree(rx.paths.runtime_dir, ignore_errors=True)


async def test_socket_is_private(rx, ui):
    path = rx.paths.runtime_dir / "ui.sock"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


async def test_bad_lines_get_errors(rx, ui):
    ui.writer.write(b"not json\n")
    await ui.writer.drain()
    reply = await ui.read()
    assert reply["ok"] is False and reply["error"]["code"] == "invalid_request"
    for command in ("rm -rf /", "nope.command"):
        reply = await ui.call(command)
        assert reply["ok"] is False
    reply = await ui.call("pairing.decide", pairing_id=3)
    assert reply["error"]["code"] == "invalid_request"


async def test_pairing_and_guest_commands(rx, ui):
    hello = await ui.ok("hello", client="tv")
    assert hello["tv_id"] == rx.identity.tv_id
    offer = await ui.ok("pairing.offer")
    assert offer["qr"].startswith("https://") and "#v=1&tv=" in offer["qr"] and "&o=" in offer["qr"]
    started = rx.pair_start(
        {
            "device_name": "Alex’s Pixel",
            "platform": "android",
            "code": offer["code"],
            "client_nonce": "n" * 20,
        },
        address="10.0.0.2",
        transport="native",
    )
    assert (await ui.ok("pairing.decide", pairing_id=started["pairing_id"], allow=True))[
        "state"
    ] == "approved"
    devices = await ui.ok("devices.list")
    assert devices[0]["name"] == "Alex’s Pixel" and devices[0]["permissions"]["interrupt"] == "ask"
    await ui.ok(
        "devices.set_permission", device_id=devices[0]["device_id"], key="interrupt", value="play_now"
    )
    assert (
        await ui.call(
            "devices.set_permission", device_id=devices[0]["device_id"], key="interrupt", value="always"
        )
    )["ok"] is False
    await ui.ok("pairing.cancel")
    await ui.ok("devices.revoke", device_id=devices[0]["device_id"])
    assert (await ui.call("devices.revoke", device_id=devices[0]["device_id"]))["error"][
        "code"
    ] == "not_found"
    await ui.ok("settings.set", key="browser.origin", value="https://cast.home.example")
    invite = await ui.ok("guest.open")
    assert invite["invite"]["url"].startswith("https://cast.home.example/g#i=")
    await ui.ok("guest.extend")
    assert (await ui.ok("guest.end"))["invite"] is None
    assert (await ui.call("guest.extend"))["error"]["code"] == "not_found"
    kinds = {e.get("event") for e in ui.events}
    assert {"pairing_offer", "pairing_request", "devices", "guest_invite", "settings", "surface"} <= kinds


async def test_tv_decisions_queue_control_and_settings(rx, ui):
    alex, _ = await pair(rx)
    trust(rx, alex, interrupt="play_now")
    await cast(rx, alex, YT)
    await settle(rx)
    jules, _ = await guest(rx)
    asked = await cast(rx, jules, COAST)
    await ui.ok("request.decide", request_id=asked["request_id"], decision="queue")
    assert (await ui.call("request.decide", request_id=asked["request_id"], decision="queue"))["error"][
        "code"
    ] == "conflict"
    queue = await ui.ok("queue.list")
    item = queue["items"][0]["item_id"]
    await ui.ok("queue.move", item_id=item, before=None, base_revision=queue["revision"])
    current = rx.now["item_id"]
    await ui.ok("control.pause", command_id=uuid.uuid4().hex, item_id=current)
    await ui.ok("control", command_id=uuid.uuid4().hex, action="play", item_id=current)
    await ui.ok("queue.retry", item_id=item)
    await ui.ok("queue.skip")
    await settle(rx)
    assert rx.now["media"]["title"] == "Coast by Rail"
    extra = await cast(rx, alex, YT, action="queue")
    await ui.ok("queue.remove", item_id=extra["item_id"])
    await ui.ok("queue.clear")
    settings = await ui.ok("settings.get")
    assert settings["history.enabled"] is False and settings["players.default"] == {}
    await ui.ok("tv.rename", name="Den")
    assert (await ui.ok("info"))["name"] == "Den"
    assert (await ui.call("settings.set", key="history.enabled", value="maybe"))["ok"] is False
    players = await ui.ok("players.list", type="movie")
    assert [p["id"] for p in players["players"]] == ["stremio"]
    await ui.ok("players.set_default", type="movie", player="stremio")
    assert (await ui.ok("players.reset")) == {"defaults": {}}
    connections = await ui.ok("connections.list")
    assert len(connections) == 4
    assert (await ui.ok("connections.test", connection="immich"))["state"] == "connected"
    assert (
        await ui.ok("connections.configure", connection="home_assistant", values={"url": "http://ha.local"})
    )["state"] == "connected"
    assert (await ui.ok("connections.disconnect", connection="home_assistant"))["state"] == "off"
    assert (await ui.ok("history.list"))["enabled"] is False
    assert (await ui.ok("history.clear"))["deleted"] == 0
    assert (await ui.call("history.delete", history_id="h-x"))["error"]["code"] == "not_found"
    renewed = await ui.ok("identity.renew")
    assert renewed["pin"] == rx.identity.pin
    snapshot = await ui.ok("state")
    schemas.validate("snapshot", snapshot)


async def test_match_recovery_photos_and_mirror(rx, ui):
    alex, _ = await pair(rx)
    trust(rx, alex, interrupt="play_now", private_albums=True)
    preview = await ui.ok("resolve", input={"kind": "url", "url": "https://films.example/the-crossing"})
    result = await ui.ok(
        "commands.submit",
        command_id=uuid.uuid4().hex,
        tv_id=rx.identity.tv_id,
        preview_id=preview["preview_id"],
        candidate=None,
        action="play_now",
    )
    assert result["status"] == "awaiting_approval"
    assert (await ui.ok("commands.get", command_id=result["command_id"]))["status"] == "awaiting_approval"
    await ui.ok("match.choose", command_id=result["command_id"], candidate=1)
    preview = await ui.ok("resolve", input={"kind": "url", "url": "https://films.example/the-crossing"})
    second = await ui.ok(
        "commands.submit",
        command_id=uuid.uuid4().hex,
        tv_id=rx.identity.tv_id,
        preview_id=preview["preview_id"],
        candidate=None,
        action="play_now",
    )
    await ui.ok("match.cancel", command_id=second["command_id"])
    third = await ui.ok(
        "commands.submit",
        command_id=uuid.uuid4().hex,
        tv_id=rx.identity.tv_id,
        preview_id=preview["preview_id"],
        candidate=None,
        action="play_now",
    )
    assert (await ui.ok("commands.cancel", command_id=third["command_id"]))["status"] == "canceled"
    await settle(rx)
    await ui.ok(
        "test.player",
        player_id="direct",
        action="fail_next",
        code="drm",
        message="Protected",
        alternatives=["mirror"],
    )
    await cast(rx, alex, "https://media.example/protected.mp4")
    await settle(rx)
    recovery = rx.snapshot(rx.owner())["recovery"]
    assert recovery["problem"]["code"] == "drm"
    await ui.ok("recovery.choose", recovery_id=recovery["recovery_id"], choice="mirror")
    preview = await rx.resolve(
        alex,
        {"input": {"kind": "immich", "album_id": "al-italian-summer", "asset_ids": [], "start_index": 3}},
    )
    await rx.submit(
        alex,
        {
            "command_id": uuid.uuid4().hex,
            "tv_id": rx.identity.tv_id,
            "preview_id": preview["preview_id"],
            "action": "play_now",
        },
    )
    await settle(rx)
    assert (await ui.ok("photos.next"))["index"] == 4
    assert (await ui.ok("photos.goto", index=0))["index"] == 0
    assert (await ui.ok("photos.control", action="pause"))["playing"] is False
    await ui.ok("test.photos_add", asset_id="a-italian-11")
    started = await rx.mirror_start(alex, {"command_id": uuid.uuid4().hex})
    await ui.ok("test.mirror_live", mirror_id=started["mirror_id"])
    assert rx.mirror["state"] == "live"
    stats = await ui.ok("mirror.stats", mirror_id=started["mirror_id"])
    schemas.validate("mirror_stats", stats)
    rx.airplay._show_pin("0420")
    await ui.ok("airplay.close_pin", pin_id=rx.airplay.pin["pin_id"])
    assert rx.airplay.pin is None
    await ui.ok("mirror.stop")
    assert (await ui.call("mirror.stop"))["error"]["code"] == "not_found"


async def test_ui_hooks(rx, ui):
    alex, _ = await pair(rx)
    await cast(rx, alex, YT)
    await settle(rx)
    opens = await ui.ok("test.opens", player_id="vacuumtube")
    assert len(opens["opens"]) == 1 and opens["opens"][0]["start_time"] == 734.0
    await ui.ok("test.player", player_id="vacuumtube", action="emit", state={"status": "paused", "rate": 0.0})
    await ui.ok("test.idle")
    assert rx.now["status"] == "paused"
    await ui.ok("test.player", player_id="vacuumtube", action="set", reachable=False, open_delay=0)
    await ui.ok("test.player", player_id="vacuumtube", action="uncertain_next", acted=False)
    await ui.ok("test.player", player_id="vacuumtube", action="end")
    room = await ui.ok("test.room", tv_power="standby", text_active=True)
    assert room["wakes"] == 0
    await ui.ok("test.sweep")
    assert (await ui.call("test.player", player_id="nope", action="end"))["error"]["code"] == "not_found"
    assert (await ui.call("test.player", player_id="vacuumtube", action="explode"))["ok"] is False


async def test_identity_rotate_over_ui_revokes_native_phones(rx, ui):
    _alex, token = await pair(rx)
    old = rx.identity.pin
    result = await ui.ok("identity.rotate")
    assert result["pin"] != old and rx.authenticate(token, "native") is None


async def test_internal_error_and_timeout_replies(rx, ui, monkeypatch):
    def boom():
        raise RuntimeError("detail")

    monkeypatch.setattr(rx, "info", boom)
    reply = await ui.call("info")
    assert reply["error"]["code"] == "internal" and "detail" not in json.dumps(reply)

    async def slow():
        raise TimeoutError

    monkeypatch.setattr(rx, "connections_list", slow)
    assert (await ui.call("connections.list"))["error"]["code"] == "unavailable"


async def test_browser_access_commands(rx, ui):
    assert (await ui.ok("browser.status"))["state"] == "off"
    assert (await ui.call("browser.test"))["error"]["code"] == "conflict"
    await ui.ok("settings.set", key="browser.origin", value="https://cast.home.example")

    async def nowhere(host, port):
        raise OSError("NXDOMAIN")

    rx.browser.resolve = nowhere
    started = await ui.ok("browser.test")  # answers at once; the result is an event
    schemas.validate("browser", started)
    assert started["checking"] is True and started["last"] is None
    await settle(rx)
    done = await ui.ok("browser.status")
    assert (done["state"], done["reason"], done["checking"]) == ("problem", "dns", False)
    assert [e["data"]["checking"] for e in ui.events if e.get("event") == "browser"][-1] is False
    assert "reverse_proxy" in (await ui.ok("browser.config", proxy="caddy"))["text"]
    assert (await ui.call("browser.config"))["error"]["code"] == "invalid_request"
    assert (await ui.ok("browser.off"))["state"] == "off"


async def test_the_sign_in_of_another_app_connects_a_service(rx, ui, caplog):
    music = fakes_of(rx).connections["music_assistant"]
    music.state = "not_configured"
    ask = {"connection": "music_assistant", "source": "couchside"}
    with caplog.at_level(logging.INFO, logger="couchloom_receiver.core"):
        done = await ui.ok("connections.import", **ask)
        schemas.validate("connection_status", done)
        assert done == {
            "id": "music_assistant",
            "name": "Music Assistant",
            "state": "connected",
            "detail": None,
        }
        assert rx.connection_states["music_assistant"] == "connected"
        music.sign_in = ServiceStatus(music.id, music.name, "error", "Music Assistant cannot be reached")
        assert (await ui.ok("connections.import", **ask))["detail"] == "Music Assistant cannot be reached"
        assert rx.connection_states["music_assistant"] == "connected"  # what was in use before still is
        music.sign_in = Problem("unavailable", "Couchside is not signed in to Music Assistant.")
        reply = await ui.call("connections.import", **ask)
    assert reply["ok"] is False and reply["error"]["code"] == "unavailable"
    assert reply["error"]["message"] == "Couchside is not signed in to Music Assistant."
    assert "Connection music_assistant: tried the sign-in of couchside, connected" in caplog.text
    assert "Connection music_assistant: no sign-in to use (unavailable)" in caplog.text


async def test_only_a_known_sign_in_can_be_used(rx, ui):
    fakes_of(rx).connections["airplay"].import_from = None  # a connection that has no such thing
    for connection, source, code in (
        ("music_assistant", "kodi", "invalid_request"),
        ("music_assistant", None, "invalid_request"),
        ("music_assistant", {"path": "x"}, "invalid_request"),
        ("immich", "couchside", "invalid_request"),
        ("airplay", "couchside", "invalid_request"),
        ("kodi", "couchside", "not_found"),
    ):
        reply = await ui.call("connections.import", connection=connection, source=source)
        assert reply["error"]["code"] == code, (connection, source)
