"""VacuumTube and Stremio TV adapters against an in-memory bridge: every branch of their rules."""

from __future__ import annotations

import pytest
from adapters_stubs import StubBridge, not_sent, sent, until
from couchloom_protocol.ports import Media, OpenRequest

from couchloom_adapters.bridge import BridgeError
from couchloom_adapters.players.bridged import (
    StremioAdapter,
    VacuumTubeAdapter,
    _bridge_failure,
    _Bridged,
    _number,
    _when,
)

ALPINE = "aLpInE1ight"
OTHER = "c0astByRa1l"


def vt_entry(media=None, *, caps=("play", "pause", "stop", "seek", "volume_set"), control=True, **extra):
    entry = {
        "id": "vacuumtube",
        "installed": True,
        "content_types": ["youtube_video", "youtube_playlist"],
        "control_available": control,
        "capabilities": list(caps),
        "media": media or {"state": "idle"},
    }
    entry.update(extra)
    return entry


def playing(video=ALPINE, duration=2707.0, state="playing", **extra):
    return {"video_id": video, "state": state, "duration": duration, "position": 3.0, **extra}


def video(command_id="cmd-1", start=None, video_id=ALPINE, kind="youtube_video", live=False):
    return OpenRequest(command_id, Media(kind, {"video_id": video_id}, live=live), start_time=start)


def test_helpers_read_only_sane_values():
    assert _when("2026-12-21T10:00:00Z").year == 2026
    assert _when(12) is None and _when("yesterday") is None
    assert _number(3) == 3.0 and _number(2.5) == 2.5
    assert _number(True) is None and _number(-1) is None and _number("4") is None


@pytest.mark.parametrize(
    ("error", "code", "uncertain"),
    [
        (sent("timeout"), "timeout", True),
        (not_sent("not_installed"), "player_missing", False),
        (not_sent("unknown_app"), "player_missing", False),
        (not_sent("readiness_timeout"), "player_unreachable", False),
        (not_sent("player_unreachable"), "player_unreachable", False),
        (not_sent("content_not_found"), "no_match", False),
        (not_sent("invalid_request"), "unsupported", False),
        (not_sent("superseded"), "not_ready", False),
    ],
)
def test_bridge_failures_become_honest_open_results(error, code, uncertain):
    result = _bridge_failure(error, "VacuumTube")
    assert not result.ok and result.problem.code == code and result.uncertain is uncertain


async def test_the_shared_base_has_no_state_of_its_own():
    with pytest.raises(NotImplementedError):
        await _Bridged(StubBridge()).state()


async def test_info_explains_a_missing_bridge_app_or_hook():
    bridge = StubBridge([vt_entry()])
    vt = VacuumTubeAdapter(bridge)
    info = await vt.info()
    assert info.installed and info.reachable and info.note is None
    bridge.reachable = False
    info = await vt.info()
    assert not info.installed and info.note == "The Bigscreen Bridge is not running"
    bridge.reachable = True
    bridge.push([vt_entry(installed=False)])
    assert "not installed" in (await vt.info()).note
    bridge.push([vt_entry(content_types=[])])
    info = await vt.info()
    assert info.installed and not info.reachable and "control hook" in info.note


async def test_open_refuses_what_it_cannot_do_without_asking_the_bridge():
    bridge = StubBridge([vt_entry(content_types=[])])
    vt = VacuumTubeAdapter(bridge)
    assert (await vt.open(video("c1"))).problem.code == "player_unreachable"
    bridge.push([vt_entry(installed=False)])
    assert (await vt.open(video("c2"))).problem.code == "player_missing"
    bad = OpenRequest("c3", Media("youtube_playlist", {"playlist_id": "short"}))
    assert (await vt.open(bad)).problem.code == "invalid_url"
    assert not bridge.requests


async def test_open_without_a_confirmed_view_is_uncertain():
    bridge = StubBridge([vt_entry()])
    vt = VacuumTubeAdapter(bridge)
    bridge.replies["open"] = {"delivery": "launched"}
    result = await vt.open(video("c1"))
    assert result.uncertain and not result.ok
    bridge.replies["open"] = "not a dict"
    assert (await vt.open(video("c2"))).uncertain
    bridge.replies["open"] = sent()
    assert (await vt.open(video("c3"))).uncertain
    assert len(bridge.requests) == 3


async def test_a_playlist_opens_without_following_it():
    bridge = StubBridge([vt_entry()])
    vt = VacuumTubeAdapter(bridge)
    bridge.replies["open"] = {"delivery": "playlist_selected"}
    request = OpenRequest("c-pl", Media("youtube_playlist", {"playlist_id": "PLharbourLights01"}))
    result = await vt.open(request)
    assert result.ok and result.status == "ready" and result.item_key == "PLharbourLights01"
    assert result.shown == "item" and vt.expect.done and not vt._tasks
    assert bridge.requests[0][1]["content_type"] == "playlist"
    # its videos come and go: it is still the playlist that was cast
    bridge.push([vt_entry({"state": "idle", "playlist_id": "PLharbourLights01"})])
    assert vt._state_now() is None  # shown, nothing loaded yet: not an end
    for video_id in (ALPINE, OTHER):
        bridge.push([vt_entry(playing(video_id, playlist_id="PLharbourLights01"))])
        assert vt._state_now().item_key == "PLharbourLights01" and vt._state_now().status == "playing"
    assert (await vt.control("pause", None, "PLharbourLights01")).ok
    bridge.push([vt_entry(playing(OTHER))])  # a person moved on to something else
    assert vt._state_now().item_key == OTHER
    assert (await vt.control("pause", None, "PLharbourLights01")).problem.code == "wrong_item"


async def opened(bridge: StubBridge, start, *, settle=2.0, sample=0.05):
    vt = VacuumTubeAdapter(bridge, settle_timeout=settle, live_sample=sample, poll=0.01)
    bridge.replies["open"] = {"delivery": "video_selected"}
    result = await vt.open(video("c-follow", start=start))
    assert result.ok and result.status == "opening"
    return vt


async def test_no_start_time_means_no_seek():
    bridge = StubBridge([vt_entry(playing())])
    vt = await opened(bridge, None)
    await until(lambda: vt.expect.done)
    assert not bridge.controls and vt.expect.problem is None
    await vt.close()


async def test_a_start_past_the_end_is_not_applied():
    bridge = StubBridge([vt_entry(playing(duration=60.0))])
    vt = await opened(bridge, 734.0)
    await until(lambda: vt.expect.done)
    assert not bridge.controls and "past the end" in vt.expect.problem.message
    assert (await vt.state()).problem.code == "unsupported"
    await vt.close()


async def test_a_live_request_never_seeks_and_says_so():
    bridge = StubBridge([vt_entry(playing())])
    vt = VacuumTubeAdapter(bridge, settle_timeout=2, poll=0.01)
    bridge.replies["open"] = {"delivery": "video_selected"}
    await vt.open(OpenRequest("c-live", Media("youtube_live", {"video_id": ALPINE}), start_time=60.0))
    await until(lambda: vt.expect.done)
    assert not bridge.controls and "Live video" in vt.expect.problem.message
    state = await vt.state()
    assert state.live and "seek" not in state.capabilities and state.duration is None
    await vt.close()


async def test_seek_waits_for_a_known_duration_and_the_seek_capability():
    bridge = StubBridge([vt_entry(playing(duration=0.0), caps=("pause", "stop"))])
    vt = await opened(bridge, 734.0)
    bridge.push([vt_entry(playing(duration=0.0), caps=("pause", "stop"))])
    await until(lambda: not vt._changed.is_set())  # the follower looked and waits for a change
    assert not vt.expect.done and not bridge.controls  # nothing to seek in yet
    bridge.push([vt_entry(playing())])
    await until(lambda: vt.expect.done)
    assert bridge.controls == [
        ("seek", {"rid": bridge.controls[0][1]["rid"], "app": "vacuumtube", "position": 734.0})
    ]
    assert vt.expect.seeked and vt.expect.problem is None
    await vt.close()


@pytest.mark.parametrize(("error", "code"), [(sent(), "timeout"), (not_sent(), "player_unreachable")])
async def test_a_failed_seek_is_reported_on_the_state(error, code):
    bridge = StubBridge([vt_entry(playing())])
    bridge.replies["seek"] = error
    vt = await opened(bridge, 734.0)
    await until(lambda: vt.expect.done)
    assert vt.expect.problem.code == code and not vt.expect.seeked
    await vt.close()


async def test_a_video_that_never_loads_leaves_the_start_time_unapplied():
    bridge = StubBridge([vt_entry({"state": "buffering", "video_id": ALPINE, "duration": 0})])
    vt = await opened(bridge, 734.0, settle=0.1)
    await until(lambda: vt.expect.done)
    assert vt.expect.problem.code == "not_ready" and not bridge.controls
    await vt.close()


async def test_a_newer_open_stops_following_the_older_one():
    bridge = StubBridge([vt_entry({"state": "buffering", "video_id": ALPINE})])
    vt = await opened(bridge, 734.0, settle=5.0)
    first = vt.expect
    bridge.replies["open"] = {"delivery": "video_selected"}
    await vt.open(video("c-newer"))
    await until(lambda: first.done)
    assert first.problem is None and not bridge.controls  # superseded, not "not ready"
    await vt.close()


async def test_state_reports_what_the_hook_shows():
    bridge = StubBridge([vt_entry(control=False)])
    vt = VacuumTubeAdapter(bridge)
    assert await vt.state() is None
    bridge.push([vt_entry({"state": "idle"})])
    assert await vt.state() is None  # nothing loaded
    bridge.push([vt_entry({"state": "idle", "video_id": ALPINE, "title": "Alpine Light"})])
    ended = await vt.state()
    assert ended.status == "ended" and ended.rate == 0.0 and ended.title == "Alpine Light"
    bridge.push([vt_entry({"state": "seeking", "video_id": ALPINE}, caps=("pause",))])
    state = await vt.state()
    assert state.status == "opening" and state.volume.mode != "absolute" and state.capabilities == ("pause",)
    bridge.push([vt_entry(playing(volume=0.4, muted=True, updated_at="2026-12-21T10:00:00Z", poster="p"))])
    state = await vt.state()
    assert (
        state.status == "playing" and state.rate == 1.0 and state.volume.level == 0.4 and state.volume.muted
    )
    assert state.position_at is not None and state.artwork_url == "p" and state.problem is None


async def test_controls_check_the_item_capabilities_and_values():
    bridge = StubBridge([vt_entry(playing(volume=0.5), caps=("pause", "seek", "volume_set"))])
    vt = VacuumTubeAdapter(bridge)
    assert (await vt.control("pause", None, OTHER)).problem.code == "wrong_item"
    assert (await vt.control("play", None, ALPINE)).problem.code == "unsupported"  # not advertised
    assert (await vt.control("seek", None, None)).problem.code == "unsupported"
    assert (await vt.control("seek", -5, None)).problem.code == "unsupported"
    assert (await vt.control("seek", "later", None)).problem.code == "unsupported"
    assert not bridge.controls
    assert (await vt.control("seek", "90", None)).ok
    assert bridge.controls[-1] == ("seek", {"app": "vacuumtube", "position": 90.0})
    assert (await vt.control("volume_down", None, None)).ok
    assert (await vt.control("volume_set", 7, None)).ok
    assert [r[1]["volume_level"] for r in bridge.requests] == [0.45, 1.0]
    assert (await vt.control("unmute", None, None)).ok and bridge.requests[-1][1]["muted"] is False
    bridge.replies["pause"] = sent()
    assert (await vt.control("pause", None, None)).problem.code == "timeout"
    bridge.replies["pause"] = not_sent()
    assert (await vt.control("pause", None, None)).problem.code == "player_unreachable"
    bridge.replies["volume_set"] = not_sent()
    assert (await vt.control("volume_up", None, None)).problem.code == "player_unreachable"
    bridge.push([vt_entry(playing(), caps=("pause",))])
    assert (await vt.control("mute", None, None)).problem.code == "unsupported"


async def test_focus_goes_through_the_bridge():
    bridge = StubBridge([vt_entry()])
    vt = VacuumTubeAdapter(bridge)
    assert (await vt.focus()).ok and bridge.controls == [("focus", {"app": "vacuumtube"})]
    bridge.replies["focus"] = BridgeError("not_found", "Application is not installed")
    refused = await vt.focus()
    assert refused.problem.code == "player_unreachable" and "not installed" in refused.problem.message


def st_entry(media=None, *, caps=(), **extra):
    entry = {
        "id": "stremio",
        "installed": True,
        "content_types": ["stremio_movie", "stremio_series", "stremio_episode"],
        "control_available": True,
        "capabilities": list(caps),
        "media": media or {"state": "idle"},
    }
    entry.update(extra)
    return entry


async def test_stremio_refuses_without_asking_and_flags_an_unconfirmed_open():
    bridge = StubBridge([st_entry()])
    stremio = StremioAdapter(bridge)
    other = await stremio.open(OpenRequest("s1", Media("webpage", {"url": "https://cast.home.example"})))
    assert other.problem.code == "unsupported"
    episode = Media("episode", {"series_id": "tt9100001", "video_id": "bad id!"})
    assert (await stremio.open(OpenRequest("s2", episode))).problem.code == "invalid_url"
    film = Media("movie", {"stremio_id": "harbour-lights"})
    bridge.push([st_entry(content_types=[])])
    assert (await stremio.open(OpenRequest("s3", film))).problem.code == "player_unreachable"
    bridge.push([st_entry(installed=False)])
    assert (await stremio.open(OpenRequest("s4", film))).problem.code == "player_missing"
    assert not bridge.requests
    bridge.push([st_entry()])
    bridge.replies["open"] = {"delivery": "player"}  # never playback: only the details page counts
    assert (await stremio.open(OpenRequest("s5", film))).uncertain
    bridge.replies["open"] = sent()
    assert (await stremio.open(OpenRequest("s6", film))).uncertain
    assert bridge.requests[0][1]["content_id"] == "harbour-lights"


async def test_stremio_state_and_controls():
    bridge = StubBridge([st_entry(control_available=False)])
    stremio = StremioAdapter(bridge)
    assert await stremio.state() is None
    bridge.push([st_entry()])
    assert await stremio.state() is None  # nothing opened, nothing playing
    bridge.replies["open"] = {"delivery": "detail"}
    await stremio.open(OpenRequest("s1", Media("series", {"imdb_id": "tt9100001"})))
    ready = await stremio.state()
    assert ready.status == "ready" and ready.item_key == "tt9100001" and ready.capabilities == ()
    playing_media = {
        "state": "playing",
        "content_id": "tt9100001",
        "title": "Harbour Lights",
        "episode": "S1 E2",
    }
    bridge.push([st_entry(playing_media, caps=("pause", "seek"))])
    state = await stremio.state()
    assert state.status == "playing" and state.subtitle == "S1 E2" and state.capabilities == ("pause", "seek")
    assert (await stremio.control("pause", None, "tt0000001")).problem.code == "wrong_item"
    assert (await stremio.control("seek", 30, "tt9100001")).ok
    assert (await stremio.control("next", None, None)).problem.code == "unsupported"


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


async def test_availability_tells_closed_starting_silent_and_uncontrollable_apart():
    bridge = StubBridge()
    vt = VacuumTubeAdapter(bridge)
    vt.watch.clock = clock = Clock()

    async def state(**entry):
        bridge.push([vt_entry(**entry)])
        info = await vt.info()
        assert info.reachable is info.availability.usable
        return info.availability.state

    assert await state(running=False, control=False) == "launchable"
    assert await state(running=True, control=False) == "launchable"  # still starting
    clock.now += 21
    assert await state(running=True, control=False) == "unreachable"
    assert "does not answer" in (await vt.info()).note
    assert await state(running=True) == "ready"
    assert await state(running=True, control=False) == "launchable"  # silent again: counted afresh
    assert await state(running=True, content_types=[]) == "uncontrollable"
    assert await state(installed=False) == "missing"
    bridge.push([vt_entry(running=False)])
    bridge.snapshot["available"] = False
    assert (await vt.info()).availability.state == "unreachable"
    bridge.reachable = False
    down = await vt.info()
    assert down.availability.state == "unreachable" and "Bridge is not running" in down.note


async def test_an_app_that_cannot_be_used_is_refused_with_its_reason():
    bridge = StubBridge([{"id": "stremio", "installed": True, "content_types": []}])
    stremio = StremioAdapter(bridge)
    refused = await stremio.open(OpenRequest("c1", Media("movie", {"imdb_id": "tt9000002"})))
    assert refused.problem.code == "player_unreachable" and "cannot be controlled" in refused.problem.message
    assert not bridge.requests
