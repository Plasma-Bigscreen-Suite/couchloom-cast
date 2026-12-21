"""Acceptance 1 (YouTube) at adapter level, against the fake bridge and VacuumTube hook."""

from __future__ import annotations

import asyncio
import os

import pytest
from couchloom_protocol.ports import OpenRequest

from couchloom_adapters.bridge import BridgeLink
from couchloom_adapters.players.bridged import VacuumTubeAdapter
from couchloom_adapters.resolvers.youtube import YouTubeResolver
from couchloom_adapters.testing import fixtures as fx


def adapter(link: BridgeLink, **kw) -> VacuumTubeAdapter:
    return VacuumTubeAdapter(
        link, settle_timeout=kw.pop("settle", 5.0), live_sample=kw.pop("sample", 0.3), poll=0.05, **kw
    )


async def resolve_alpine(sites, fetcher):
    resolution = await YouTubeResolver(fetcher).resolve(fx.ALPINE_LINK, room=None)
    assert resolution.problem is None
    [candidate] = resolution.candidates
    return candidate


async def settle(vt: VacuumTubeAdapter, timeout: float = 5.0) -> None:
    async with asyncio.timeout(timeout):
        while not (vt.expect and vt.expect.done):
            await asyncio.sleep(0.02)


async def test_link_at_734_opens_once_and_seeks_after_the_right_video_is_ready(bridge, link, sites, fetcher):
    candidate = await resolve_alpine(sites, fetcher)
    assert candidate.media.title == fx.ALPINE_TITLE  # public oEmbed through the guarded fetcher
    assert candidate.start_time == fx.ALPINE_START and candidate.start_time_source == "link"
    assert candidate.player_ids == ("vacuumtube",)
    vt = adapter(link)
    seen = []
    vt.subscribe(lambda pid, state: seen.append(state))
    request = OpenRequest("cmd-alpine", candidate.media, start_time=candidate.start_time)
    first, again = await asyncio.gather(vt.open(request), vt.open(request))
    assert first == again and first.ok and first.status == "opening" and first.item_key == fx.ALPINE_ID
    await settle(vt)
    opens = [c for c in bridge.calls if c["command"] == "open"]
    seeks = [c for c in bridge.calls if c["command"] == "seek"]
    assert len(opens) == 1 and opens[0]["content_type"] == "video" and opens[0]["content_id"] == fx.ALPINE_ID
    assert seeks == [{"id": seeks[0]["id"], "command": "seek", "app": "vacuumtube", "position": 734.0}]
    # The seek was only sent after the hook showed this video playing with seek advertised.
    # The seek reply can arrive before the next state frame (Control over D-Bus): wait for it.
    async with asyncio.timeout(3):
        while not [s for s in seen if s and s.item_key == fx.ALPINE_ID and s.position == 734.0]:
            await asyncio.sleep(0.02)  # the reported position is the observed one
    state = await vt.state()
    assert state.status == "playing" and state.position == 734.0 and state.duration == fx.ALPINE_DURATION
    assert state.problem is None and "seek" in state.capabilities
    # A retry of the same command after everything settled still does not reach the app.
    assert (await vt.open(request)) == first
    assert len([c for c in bridge.calls if c["command"] == "open"]) == 1
    await vt.close()


async def test_wrong_video_appearing_while_loading_is_not_seeked(bridge, link, sites, fetcher):
    bridge.vacuumtube.wrong_first = fx.OTHER_ID
    candidate = await resolve_alpine(sites, fetcher)
    vt = adapter(link)
    await vt.open(OpenRequest("cmd-wrong", candidate.media, start_time=734.0))
    await settle(vt)
    seeks = [c for c in bridge.calls if c["command"] == "seek"]
    assert len(seeks) == 1  # only once the requested video is there
    assert fx.OTHER_ID in vt.expect.wrong_seen
    assert (await vt.state()).item_key == fx.ALPINE_ID
    await vt.close()


async def test_wrong_video_that_stays_is_never_seeked_and_reported(bridge, link, sites, fetcher):
    bridge.vacuumtube.wrong_first = fx.OTHER_ID
    bridge.vacuumtube.step = 5.0  # the wrong video stays for longer than we wait
    candidate = await resolve_alpine(sites, fetcher)
    vt = adapter(link, settle=0.6)
    await vt.open(OpenRequest("cmd-stuck", candidate.media, start_time=734.0))
    await settle(vt)
    assert not [c for c in bridge.calls if c["command"] == "seek"]
    assert vt.expect.problem.code == "wrong_item"
    state = await vt.state()
    assert state.item_key == fx.OTHER_ID and state.problem is None  # not our item: no claim about it
    assert (await vt.control("seek", 10, fx.ALPINE_ID)).problem.code == "wrong_item"
    await vt.close()


async def test_live_link_never_seeks(bridge, link, sites, fetcher):
    resolution = await YouTubeResolver(fetcher).resolve(
        f"https://www.youtube.com/live/{fx.LIVE_ID}?t=120", room=None
    )
    [candidate] = resolution.candidates
    assert candidate.media.type == "youtube_live" and candidate.start_time is None
    assert any("Live" in n for n in candidate.notes)
    bridge.vacuumtube.live = True
    vt = adapter(link)
    await vt.open(OpenRequest("cmd-live", candidate.media, start_time=120.0))  # even if a start slips through
    await settle(vt)
    assert not [c for c in bridge.calls if c["command"] == "seek"]
    state = await vt.state()
    assert state.live and "seek" not in state.capabilities and state.duration is None
    assert (await vt.control("seek", 5.0, None)).problem.code == "unsupported"
    bridge.vacuumtube.live = False
    await vt.close()


async def test_watch_link_that_turns_out_live_is_detected_and_not_seeked(bridge, link, sites, fetcher):
    bridge.vacuumtube.live = True  # a /watch link to a live stream: duration grows, seek advertised
    candidate = await resolve_alpine(sites, fetcher)
    vt = adapter(link)
    await vt.open(OpenRequest("cmd-live-watch", candidate.media, start_time=734.0))
    await settle(vt)
    assert not [c for c in bridge.calls if c["command"] == "seek"]
    assert vt.expect.detected_live and vt.expect.problem.code == "unsupported"
    bridge.vacuumtube.live = False
    await vt.close()


async def test_slow_readiness_still_one_open_and_seek(bridge, link, sites, fetcher):
    bridge.vacuumtube.ready_after = 0.4
    candidate = await resolve_alpine(sites, fetcher)
    vt = adapter(link)
    result = await vt.open(OpenRequest("cmd-slow", candidate.media, start_time=734.0))
    assert result.ok
    await settle(vt)
    assert len([c for c in bridge.calls if c["command"] == "open"]) == 1
    assert len([c for c in bridge.calls if c["command"] == "seek"]) == 1
    await vt.close()


async def test_missing_player_is_explained(bridge, link, sites, fetcher):
    bridge.vacuumtube.installed = False
    vt = adapter(link)
    info = await vt.info()
    assert not info.installed and "not installed" in info.note
    candidate = await resolve_alpine(sites, fetcher)
    result = await vt.open(OpenRequest("cmd-missing", candidate.media, start_time=734.0))
    assert (
        not result.ok
        and result.problem.code == "player_missing"
        and "choose_player" in result.problem.alternatives
    )
    assert not bridge.calls


async def test_installed_without_hook_is_explained(bridge, link):
    bridge.vacuumtube.hooked = False
    info = await adapter(link).info()
    assert info.installed and not info.reachable and "control hook" in info.note


async def test_bridge_down_is_unreachable_not_a_crash(tmp_path):
    link = BridgeLink(tmp_path / "missing.json")
    vt = adapter(link)
    info = await vt.info()
    assert not info.reachable and "not set up" in info.note
    await link.close()


async def test_uncertain_open_is_not_resent(bridge, link, sites, fetcher):
    bridge.drop_after_open = True
    candidate = await resolve_alpine(sites, fetcher)
    vt = adapter(link)
    request = OpenRequest("cmd-uncertain", candidate.media, start_time=734.0)
    result = await vt.open(request)
    assert not result.ok and result.uncertain
    bridge.drop_after_open = False
    assert (await vt.open(request)).uncertain  # the ledger answers; the app is not asked again
    assert len([c for c in bridge.calls if c["command"] == "open"]) == 1
    # Reconcile from observed state: the video did open.
    await asyncio.sleep(0.3)
    assert (await vt.state()).item_key == fx.ALPINE_ID
    await vt.close()


async def test_playlist_context_and_controls(bridge, link):
    from couchloom_protocol.ports import Media

    vt = adapter(link)
    media = Media("youtube_playlist", {"playlist_id": "PLBCF2DAC6FFB574DE"})
    result = await vt.open(OpenRequest("cmd-pl", media))
    assert result.ok and result.item_key is None
    assert bridge.calls[-1]["content_type"] == "playlist"
    bad = await vt.open(OpenRequest("cmd-bad", Media("youtube_video", {"video_id": "short"})))
    assert bad.problem.code == "invalid_url"
    other = await vt.open(OpenRequest("cmd-other", Media("movie", {"imdb_id": "tt1"})))
    assert other.problem.code == "unsupported"
    await vt.close()


async def test_volume_and_transport_through_the_bridge(bridge, link, sites, fetcher):
    candidate = await resolve_alpine(sites, fetcher)
    vt = adapter(link)
    await vt.open(OpenRequest("cmd-vol", candidate.media))
    await settle(vt)
    await asyncio.sleep(0.1)
    state = await vt.state()
    assert state.volume.mode == "absolute" and state.volume.level == 0.36
    assert (await vt.control("volume_set", 0.5, fx.ALPINE_ID)).ok
    assert (await vt.control("volume_up", None, None)).ok
    assert (await vt.control("mute", None, None)).ok
    assert (await vt.control("pause", None, fx.ALPINE_ID)).ok
    await asyncio.sleep(0.1)
    assert (await vt.state()).status == "paused"
    assert (await vt.control("play", None, None)).ok
    assert (await vt.control("next", None, None)).problem.code == "unsupported"
    assert (await vt.focus()).ok
    commands = [c["command"] for c in bridge.calls]
    assert commands.count("volume_set") == 2 and "volume_mute" in commands and "pause" in commands
    await vt.close()


async def test_bridge_link_reads_the_bridge_private_config(tmp_path, bridge):
    import json
    import os

    folder = tmp_path / "bigscreen-bridge"
    folder.mkdir(mode=0o700)
    config = folder / "config.json"
    config.write_text(json.dumps({"token": bridge.token, "device_id": "x", "port": bridge.port}))
    os.chmod(config, 0o600)
    link = BridgeLink(config)
    await link.connect()
    assert link.app("vacuumtube") is not None
    await link.close()
    os.chmod(config, 0o644)  # readable by others: refused like the bridge itself refuses it
    link = BridgeLink(config)
    assert await link.fresh_app("vacuumtube") is None and "not set up" in link.last_error
    config.write_text(json.dumps({"token": "wrong-token-0123456789abcdef0123456789", "port": bridge.port}))
    os.chmod(config, 0o600)
    assert await BridgeLink(config).fresh_app("vacuumtube") is None


needs_private_bus = pytest.mark.skipif(
    not (os.environ.get("COUCHLOOM_TEST_PRIVATE_BUS") and os.environ.get("DBUS_SESSION_BUS_ADDRESS")),
    reason="needs a private session bus: COUCHLOOM_TEST_PRIVATE_BUS=1 dbus-run-session -- pytest",
)


@needs_private_bus
async def test_transport_commands_use_the_local_control_interface(bridge, sites, fetcher):
    from dbus_next.aio import MessageBus

    from couchloom_adapters.bridge import CONTROL_NAME, CONTROL_PATH
    from couchloom_adapters.testing.fake_bridge import control_interface

    service = await MessageBus().connect()  # the private bus started by dbus-run-session
    service.export(CONTROL_PATH, control_interface(bridge))
    await service.request_name(CONTROL_NAME)
    link = BridgeLink(url=bridge.url, token=bridge.token, timeout=10)  # no injected control: real D-Bus
    try:
        vt = adapter(link)
        candidate = await resolve_alpine(sites, fetcher)
        await vt.open(OpenRequest("cmd-bus", candidate.media))
        await settle(vt)
        over_ws = len(bridge.ws_requests)
        assert (await vt.control("pause", None, fx.ALPINE_ID)).ok
        await asyncio.sleep(0.1)
        assert (await vt.state()).status == "paused"
        assert len(bridge.ws_requests) == over_ws  # the pause went over D-Bus, not the WebSocket
        assert bridge.calls[-1]["command"] == "pause"
    finally:
        await link.close()
        service.disconnect()
