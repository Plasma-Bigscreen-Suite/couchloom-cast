"""Couchside / Music Assistant adapter against an in-memory Music Assistant client and bridge."""

from __future__ import annotations

import pytest
from adapters_stubs import FakeMAClient, FakeMusic, StubBridge, ma_down, not_sent, until
from couchloom_protocol.ports import Media, OpenRequest

from couchloom_adapters.players.couchside import CouchsideAdapter, _current_uri, _state_of

TRACK = "apple_music://track/1440000001"
ALBUM = "apple_music://album/1440000000"
ROOM = "living-room-sendspin"


class Speaker:
    """A Music Assistant player and its queue, answering players/get and player_queues/get."""

    def __init__(self, player_id=ROOM, *, state="idle", available=True):
        self.player = {"player_id": player_id, "name": "Living Room speaker", "available": available}
        self.player["playback_state"] = state
        self.queue = {"queue_id": player_id, "current_item": None, "elapsed_time": 0}

    def handlers(self, **more):
        return {
            "players/get": lambda **_: dict(self.player),
            "player_queues/get": lambda **_: dict(self.queue),
            **more,
        }

    def plays(self, uri, *, album=None, name="Violet Hour", duration=227):
        media = {"uri": uri, "name": name, "artists": [{"name": "June Vale"}, "junk"]}
        if album:
            media["album"] = {"uri": album, "name": "Afterglow"}
        self.queue = {
            "queue_id": self.player["player_id"],
            "current_item": {"name": name, "duration": duration, "media_item": media},
            "elapsed_time": 12,
        }
        self.player = {**self.player, "playback_state": "playing", "volume_level": 42, "volume_muted": False}


def track(command_id="cmd-1", uri=TRACK, kind="music_track", room=None):
    return OpenRequest(command_id, Media(kind, {"uri": uri}), room=room)


def test_reading_player_and_queue_fields():
    class Enum:
        value = "paused"

    assert _state_of({"playback_state": Enum()}) == "paused"
    assert _state_of({"state": "playing"}) == "playing" and _state_of({}) == "idle"
    assert _current_uri(None) == (None, None)
    queue = {"current_item": {"media_item": {"uri": TRACK, "album": "flat"}}}
    assert _current_uri(queue) == (TRACK, None)


def test_the_speaker_is_the_rooms_mapping_or_this_tvs_sendspin_player():
    music = FakeMusic(rooms={"Kitchen": "kitchen-speaker"})
    adapter = CouchsideAdapter(music, StubBridge(sendspin=ROOM))
    assert adapter.target("Kitchen") == "kitchen-speaker"
    assert adapter.target(None) == ROOM and adapter.target("") == ROOM  # the bridge's Sendspin id
    assert adapter.target("Attic") is None
    music.rooms[""] = "tv-default"
    assert adapter.target(None) == "tv-default"
    assert CouchsideAdapter(FakeMusic(), None).target(None) is None
    assert CouchsideAdapter(FakeMusic(), StubBridge()).target(None) is None


async def test_info_when_music_assistant_or_couchside_is_missing():
    music = FakeMusic(configured=False)
    assert not (await CouchsideAdapter(music, None).info()).installed
    music = FakeMusic()
    music.error = ma_down()
    info = await CouchsideAdapter(music, None).info()
    assert info.installed and not info.reachable and "cannot be reached" in info.note
    music.error = None
    info = await CouchsideAdapter(music, None).info()
    assert info.reachable and "Couchside is not installed" in info.note
    bridge = StubBridge([{"id": "couchside", "installed": True}])
    assert (await CouchsideAdapter(music, bridge).info()).note is None


async def test_open_refuses_non_music_and_rooms_without_a_speaker():
    adapter = CouchsideAdapter(FakeMusic(), None)
    assert (await adapter.open(track(uri="not-a-uri"))).problem.code == "unsupported"
    video = OpenRequest("c2", Media("youtube_video", {"uri": TRACK}))
    assert (await adapter.open(video)).problem.code == "unsupported"
    missing = await adapter.open(track("c3", room="Attic"))
    assert missing.problem.code == "player_missing" and "for Attic" in missing.problem.message
    assert "for" not in (await adapter.open(track("c4"))).problem.message


async def test_open_when_music_assistant_fails():
    speaker = Speaker()
    music = FakeMusic(FakeMAClient(speaker.handlers()), rooms={"": ROOM})
    music.error = ma_down()
    assert (await CouchsideAdapter(music, None).open(track("c1"))).problem.code == "provider_unavailable"
    music.error = None
    speaker.player["available"] = False
    offline = await CouchsideAdapter(music, None).open(track("c2"))
    assert (
        offline.problem.code == "player_unreachable"
        and "Living Room speaker is offline" in offline.problem.message
    )
    music.client.handlers["players/get"] = lambda **_: "nonsense"
    music.client.handlers["player_queues/get"] = lambda **_: None
    unknown = await CouchsideAdapter(music, None).open(track("c3"))
    assert "This room's speaker is offline" in unknown.problem.message
    speaker.player["available"] = True
    music.client.handlers = speaker.handlers(**{"player_queues/play_media": ma_down(sent=False)})
    refused = await CouchsideAdapter(music, None).open(track("c4"))
    assert refused.problem.code == "provider_unavailable" and not refused.uncertain
    music.client.handlers["player_queues/play_media"] = ma_down(sent=True)
    assert (await CouchsideAdapter(music, None).open(track("c5"))).uncertain


async def test_an_unconfirmed_play_stays_opening_and_stops_on_a_lost_connection():
    speaker = Speaker()
    client = FakeMAClient(speaker.handlers())
    adapter = CouchsideAdapter(FakeMusic(client, rooms={"": ROOM}), None, confirm_timeout=0.15)
    result = await adapter.open(track("c1"))
    assert result.ok and result.status == "opening"  # MA never showed it playing
    state = await adapter.state()
    assert state.status == "opening" and state.item_key == TRACK
    names = [n for n, _ in client.commands]
    assert names.count("player_queues/play_media") == 1 and names.count("players/get") >= 2

    calls = []

    def flaky(**_):
        calls.append(1)
        if len(calls) > 1:
            raise ma_down()
        return dict(speaker.player)

    client.handlers["players/get"] = flaky
    adapter = CouchsideAdapter(FakeMusic(client, rooms={"": ROOM}), None, confirm_timeout=0.5)
    result = await adapter.open(track("c2"))
    assert result.status == "opening" and len(calls) == 2  # gave up at the first failed refresh
    assert await adapter.state() is None  # the refresh fails: no claim


async def test_an_album_is_confirmed_by_its_album_uri_or_a_new_current_item():
    speaker = Speaker()
    client = FakeMAClient(speaker.handlers())
    music = FakeMusic(client, rooms={"": ROOM})

    def start(**_):
        speaker.plays("apple_music://track/2", album=ALBUM)

    client.handlers["player_queues/play_media"] = start
    bridge = StubBridge()
    bridge.replies["open"] = not_sent("not_found")  # Couchside missing: the music still plays
    adapter = CouchsideAdapter(music, bridge, confirm_timeout=2)
    result = await adapter.open(track("c1", uri=ALBUM, kind="music_album"))
    assert result.ok and result.status == "playing" and result.item_key == ALBUM
    await until(lambda: bridge.requests)
    [(command, arguments)] = bridge.requests
    assert (
        command == "open" and arguments["app"] == "couchside" and arguments["content_type"] == "now_playing"
    )
    await until(lambda: not adapter._tasks)

    speaker.plays("apple_music://track/0", album="apple_music://album/old")
    client.handlers["player_queues/play_media"] = lambda **_: speaker.plays("ytmusic://track/9")
    adapter = CouchsideAdapter(music, None, confirm_timeout=2)
    playlist = await adapter.open(track("c2", uri="apple_music://playlist/pl.road", kind="music_playlist"))
    assert playlist.status == "playing"  # the current item changed after our command


async def test_events_update_the_state_and_only_ours_are_announced():
    speaker = Speaker()
    client = FakeMAClient(speaker.handlers(**{"player_queues/play_media": lambda **_: None}))
    adapter = CouchsideAdapter(FakeMusic(client, rooms={"": ROOM}), None, confirm_timeout=0.05)
    seen = []
    adapter.subscribe(lambda _pid, state: seen.append(state))
    await adapter.open(track("c1"))
    client.event("media_item_added", {"uri": TRACK})
    client.event("player_updated", "not a dict")
    client.event("player_updated", {"player_id": "kitchen-speaker", "playback_state": "playing"})
    assert seen == [] and "kitchen-speaker" in adapter.players
    speaker.plays(TRACK)
    client.event("queue_updated", speaker.queue)
    client.event("player_updated", speaker.player)
    state = seen[-1]
    assert state.status == "playing" and state.title == "Violet Hour" and state.subtitle == "June Vale"
    assert state.position == 12.0 and state.duration == 227.0 and "seek" in state.capabilities
    assert state.volume.level == 0.42 and state.volume.target == "Living Room speaker"
    client.event("player_updated", {**speaker.player, "playback_state": "idle"})
    assert seen[-1].status == "ended"
    client.event("player_updated", {**speaker.player, "playback_state": "buffering"})
    assert seen[-1].status == "opening"
    client.event(
        "queue_updated",
        {
            **speaker.queue,
            "current_item": {"name": "Violet Hour", "media_item": {"uri": TRACK}},
            "elapsed_time": None,
        },
    )
    assert (
        "seek" not in seen[-1].capabilities and seen[-1].position is None and seen[-1].title == "Violet Hour"
    )


async def test_state_before_anything_was_opened():
    adapter = CouchsideAdapter(FakeMusic(), None)
    assert await adapter.state() is None and adapter._state_now() is None


async def test_controls_map_to_music_assistant_commands():
    speaker = Speaker()
    client = FakeMAClient(speaker.handlers(**{"player_queues/play_media": lambda **_: speaker.plays(TRACK)}))
    adapter = CouchsideAdapter(FakeMusic(client, rooms={"": ROOM}), None, confirm_timeout=1)
    assert (await adapter.control("play", None, None)).problem.code == "not_ready"
    await adapter.open(track("c1"))
    client.commands.clear()
    for action, value in (
        ("seek", "61.7"),
        ("seek", None),
        ("volume_set", 2),
        ("volume_down", None),
        ("unmute", None),
    ):
        assert (await adapter.control(action, value, TRACK)).ok, action
    assert client.commands == [
        ("players/cmd/seek", {"player_id": ROOM, "position": 61}),
        ("players/cmd/seek", {"player_id": ROOM, "position": 0}),
        ("players/cmd/volume_set", {"player_id": ROOM, "volume_level": 100}),
        ("players/cmd/volume_down", {"player_id": ROOM}),
        ("players/cmd/volume_mute", {"player_id": ROOM, "muted": False}),
    ]
    client.handlers["players/cmd/stop"] = ma_down()
    refused = await adapter.control("stop", None, None)
    assert refused.problem.code == "provider_unavailable"


async def test_focus_shows_couchside_through_the_bridge():
    assert (await CouchsideAdapter(FakeMusic(), None).focus()).problem.code == "player_missing"
    bridge = StubBridge()
    adapter = CouchsideAdapter(FakeMusic(), bridge)
    assert (await adapter.focus()).ok and bridge.controls == [("focus", {"app": "couchside"})]
    bridge.replies["focus"] = not_sent("not_found")
    assert (await adapter.focus()).problem.code == "player_unreachable"


@pytest.mark.parametrize("subscribed_twice", [False, True])
async def test_the_client_is_subscribed_once(subscribed_twice):
    client = FakeMAClient()
    adapter = CouchsideAdapter(FakeMusic(client), None)
    await adapter._client()
    if subscribed_twice:
        await adapter._client()
    assert client.listeners == [adapter._event]
