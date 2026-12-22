"""The shipped fakes keep the real wire rules: the Bigscreen Bridge (WebSocket and Control),
Music Assistant's WebSocket API, Immich REST and the fake public sites."""

from __future__ import annotations

import asyncio
import json
import sys

import aiohttp
import pytest
from couchloom_media.netguard import GuardedFetcher
from couchloom_protocol.ports import Media, OpenRequest

from couchloom_adapters.bridge import BridgeError, BridgeLink
from couchloom_adapters.players.bridged import StremioAdapter, VacuumTubeAdapter
from couchloom_adapters.players.local import _launch
from couchloom_adapters.testing import PlainFetcher
from couchloom_adapters.testing import fixtures as fx
from couchloom_adapters.testing.fake_bridge import FakeBridge
from couchloom_adapters.testing.fake_immich import OUTSIDE, FakeImmich
from couchloom_adapters.testing.fake_ma import FakeMusicAssistant
from couchloom_adapters.testing.network import policy_for
from couchloom_adapters.testing.web import Sites


async def control(bridge: FakeBridge, payload) -> dict:
    return json.loads(await bridge.control(payload if isinstance(payload, str) else json.dumps(payload)))


# -- the fake Bigscreen Bridge -------------------------------------------------------------------
async def test_control_envelope_rules(bridge):
    assert (await control(bridge, "not json"))["error"]["code"] == "invalid_request"
    no_id = await control(bridge, {"command": "get_state"})
    assert no_id == {
        "id": "",
        "ok": False,
        "error": {"code": "invalid_request", "message": "A request ID is required"},
    }
    not_here = await control(bridge, {"id": "c1", "command": "open", "app": "stremio"})
    assert not_here["error"]["code"] == "unsupported"  # open is never on Control
    state = await control(bridge, {"id": "c2", "command": "get_state"})
    assert state["ok"] and state["result"]["type"] == "state" and state["result"]["sendspin"]["player_id"]
    again = await control(bridge, {"id": "c2", "command": "get_state"})
    assert again == state  # the same id and body: the first answer
    reused = await control(bridge, {"id": "c2", "command": "focus", "app": "stremio"})
    assert reused["error"]["code"] == "invalid_request"
    bridge.stremio.installed = False
    renamed = await control(bridge, {"id": "c3", "command": "focus", "app": "stremio"})
    assert renamed["error"]["code"] == "not_found"  # not_installed is not one of Control's codes
    bridge.vacuumtube.hooked = False
    other = await control(bridge, {"id": "c4", "command": "pause", "app": "vacuumtube"})
    assert other["error"]["code"] == "unsupported"


async def test_bridge_without_a_sendspin_player_and_stop_with_clients():
    fake = await FakeBridge().start()
    link = BridgeLink(url=fake.url, token=fake.token)
    await link.connect()
    assert "sendspin" not in link.snapshot
    await fake.stop()  # closes the connected client
    await link.close()
    await FakeBridge().stop()  # never started: nothing to clean up


async def test_websocket_commands_and_app_rules(bridge, link):
    assert (await link.ws_request("get_state"))["name"] == "Living Room TV"
    with pytest.raises(BridgeError) as unknown:
        await link.ws_request("dance")
    assert unknown.value.code == "unsupported"
    bridge.couchside.hooked = False
    with pytest.raises(BridgeError) as unhooked:
        await link.ws_request("open", app="couchside", content_type="now_playing", content_id="")
    assert unhooked.value.code == "unsupported"
    with pytest.raises(BridgeError) as unhooked_player:
        await link.ws_request("pause", app="couchside")
    assert unhooked_player.value.code == "unsupported"
    bridge.stremio.installed = False
    with pytest.raises(BridgeError) as missing:
        await link.ws_request("open", app="stremio", content_type="movie", content_id="tt9000002")
    assert missing.value.code == "not_installed" and not missing.value.sent
    with pytest.raises(BridgeError) as channel:
        await link.ws_request("open", app="vacuumtube", content_type="channel", content_id="UCx")
    assert channel.value.code == "unsupported"
    before = len(bridge.ws_requests)
    with pytest.raises(BridgeError) as volume:  # not a Control command: always the WebSocket
        await link.control("volume_set", app="vacuumtube", volume_level=0.5)
    assert volume.value.code == "not_ready" and bridge.ws_requests[before]["command"] == "volume_set"


async def test_stremio_never_resumes_and_its_player_follows_commands(bridge, link):
    with pytest.raises(BridgeError) as resume:
        await link.ws_request(
            "open", app="stremio", content_type="movie", content_id="tt9000002", resume=True
        )
    assert resume.value.code == "resume_unavailable" and not resume.value.sent
    stremio = StremioAdapter(link)
    await stremio.open(OpenRequest("cmd-detail", Media("movie", {"imdb_id": "tt9000002"})))
    with pytest.raises(BridgeError) as no_player:
        await link.control("pause", app="stremio")
    assert no_player.value.code == "unsupported"  # details only: nothing to pause
    bridge.stremio.caps = ["play", "pause", "stop", "seek"]
    bridge.stremio.media = {"state": "paused", "content_id": "tt9000002", "duration": 5400.0}
    await link.control("seek", app="stremio", position=60.0)
    await link.control("play", app="stremio")
    assert bridge.stremio.media["position"] == 60.0 and bridge.stremio.media["state"] == "playing"
    assert "pause" in bridge.stremio.caps and "play" not in bridge.stremio.caps
    await link.control("stop", app="stremio")
    assert bridge.stremio.media == {"state": "idle"}
    await stremio.close()


async def test_vacuumtube_reopens_and_refuses_seeking_past_the_end(bridge, link):
    vt = VacuumTubeAdapter(link, poll=0.02)
    bridge.vacuumtube.step = 0.5
    await vt.open(OpenRequest("cmd-1", Media("youtube_video", {"video_id": fx.ALPINE_ID})))
    first = bridge.vacuumtube._task
    await vt.open(OpenRequest("cmd-2", Media("youtube_video", {"video_id": fx.LIVE_ID})))
    await asyncio.sleep(0)
    assert first.cancelled() or first.done()  # the second open replaced the first load
    bridge.vacuumtube.step = 0.01
    bridge.vacuumtube.media = {"state": "playing", "video_id": fx.LIVE_ID, "duration": 100.0}
    bridge.vacuumtube.caps = ["pause", "seek"]
    with pytest.raises(BridgeError) as past:
        await link.control("seek", app="vacuumtube", position=500.0)
    assert past.value.code == "invalid_request" and not past.value.sent
    bridge.vacuumtube.running = False
    with pytest.raises(BridgeError) as not_ready:
        await link.control("pause", app="vacuumtube")
    assert not_ready.value.code == "not_ready"
    bridge.vacuumtube._task.cancel()
    await vt.close()


async def test_an_answer_for_a_client_that_left_is_dropped(bridge):
    bridge.vacuumtube.ready_after = 0.2
    headers = {"Authorization": f"Bearer {bridge.token}"}
    async with aiohttp.ClientSession() as session, session.ws_connect(bridge.url, headers=headers) as ws:
        await ws.receive_json()
        await ws.send_json({"id": "o1", "command": "open", "app": "vacuumtube", "content_type": "playlist"})
    await asyncio.wait(list(bridge.tasks))  # the answer was computed after the client left
    assert bridge.calls[-1]["id"] == "o1" and not bridge.clients


# -- the fake Music Assistant --------------------------------------------------------------------
async def ma_session(ma: FakeMusicAssistant):
    session = aiohttp.ClientSession()
    ws = await session.ws_connect(ma.url + "/ws")
    info = await ws.receive_json()
    return session, ws, info


async def ask(ws, mid, command, **args):
    await ws.send_json({"message_id": mid, "command": command, "args": args})
    return await ws.receive_json()


async def test_music_assistant_auth_and_errors(ma):
    session, ws, info = await ma_session(ma)
    try:
        assert info["schema_version"] == 28
        assert (await ask(ws, "1", "players/all"))["details"] == "Authentication required"
        assert (await ask(ws, "2", "auth", token="wrong"))["details"] == "Invalid token"
        assert (await ask(ws, "3", "auth", token=fx.MA_TOKEN))["result"] == {"authenticated": True}
        players = (await ask(ws, "4", "players/all"))["result"]
        assert {p["player_id"] for p in players} == {fx.ROOM_PLAYER, fx.KITCHEN_PLAYER}
        assert (await ask(ws, "5", "music/item_by_uri", uri="tidal://track/1"))["error_code"] == 999
        missing = await ask(
            ws, "6", "player_queues/play_media", queue_id=fx.ROOM_PLAYER, media="tidal://track/1"
        )
        assert missing["details"] == "Item not found"
        assert (
            await ask(ws, "7", "players/cmd/volume_set", player_id=fx.KITCHEN_PLAYER, volume_level=12)
        ) == {
            "event": "player_updated",
            "object_id": fx.KITCHEN_PLAYER,
            "data": {**ma.players[fx.KITCHEN_PLAYER]},
        }
        assert (await ws.receive_json())["message_id"] == "7"
        assert ma.players[fx.KITCHEN_PLAYER]["volume_level"] == 12
        assert (await ask(ws, "8", "config/players/save"))["details"] == "'config/players/save'"
        await ws.send_bytes(b"\x00")
        assert (await ws.receive()).type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)
    finally:
        await ws.close()
        await session.close()


async def test_music_assistant_before_schema_28_needs_no_auth_and_stop_closes_clients():
    old = await FakeMusicAssistant(schema=27).start()
    session, ws, info = await ma_session(old)
    try:
        assert info["schema_version"] == 27
        assert (await ask(ws, "1", "providers"))["result"][0]["domain"] == "apple_music"
        await old.stop()
        assert (await ws.receive()).type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)
    finally:
        await ws.close()
        await session.close()
    await FakeMusicAssistant().stop()  # never started


# -- the fake Immich and the public sites --------------------------------------------------------
async def test_immich_refuses_bad_keys_and_records_writes(immich):
    async with aiohttp.ClientSession() as session:
        async with session.get(f"{immich.url}/api/albums") as no_key:
            assert no_key.status == 401
        key = {"x-api-key": fx.IMMICH_KEY}
        for path in (
            "/api/albums/4a3c1f0e-1111-4000-8000-000000000001",
            "/api/assets/4a3c1f0e-1111-4000-8000-000000000001/thumbnail",
            "/api/assets/4a3c1f0e-1111-4000-8000-000000000001/original",
        ):
            async with session.get(immich.url + path, headers=key) as unknown:
                assert unknown.status == 400, path
        async with session.get(f"{immich.url}/api/assets/{OUTSIDE}", headers=key) as outside:
            assert (await outside.json())["id"] == OUTSIDE
        async with session.delete(f"{immich.url}/api/assets", headers=key) as delete:
            assert delete.status == 200
    assert immich.writes() == [("DELETE", "/api/assets")]
    await FakeImmich().stop()  # never started


async def test_sites_serve_a_real_media_folder(network, tmp_path):
    folder = tmp_path / "media"
    folder.mkdir()
    (folder / "clip.mp4").write_bytes(b"\x00\x00\x00\x20ftypisom")
    fetcher = PlainFetcher(GuardedFetcher(policy_for(network), timeout=5))
    async with Sites(network, real_dir=folder) as sites:
        result = await fetcher.fetch(sites.url("/real/clip.mp4"))
        assert result.ok and result.status == 200 and result.body.startswith(b"\x00\x00\x00\x20ftyp")
        assert sites.media.paths() == ["/real/clip.mp4"]


# -- the browser launcher ------------------------------------------------------------------------
async def test_the_browser_launcher_runs_a_detached_process_and_returns_its_code():
    assert await _launch([sys.executable, "-c", "import sys; sys.exit(0)"]) == 0
    assert (
        await _launch(
            [sys.executable, "-c", "import os, sys; sys.exit(3 if os.getsid(0) == os.getpid() else 4)"]
        )
        == 3
    )
