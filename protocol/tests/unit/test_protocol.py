"""Contract package: media refs, codes, schemas, fixtures and the JSON Schema export."""

from __future__ import annotations

import json

import pytest

from couchloom_protocol import constants as C
from couchloom_protocol import fixtures, schemas
from couchloom_protocol.media import (
    MediaError,
    is_signed_url,
    media_from_wire,
    media_key,
    media_to_wire,
    url_problem,
    validate_media,
    validate_ref,
)
from couchloom_protocol.ports import Media

GOOD_REFS = [
    ("youtube_video", {"video_id": "ALPINELIGHT"}),
    ("youtube_video", {"video_id": "dQw4w9WgXcQ", "playlist_id": "PL123abc", "index": 3}),
    ("youtube_live", {"video_id": "dQw4w9WgXcQ"}),
    ("youtube_playlist", {"playlist_id": "PLabc", "video_id": "dQw4w9WgXcQ", "index": 0}),
    ("movie", {"imdb_id": "tt9000002"}),
    ("series", {"stremio_id": "kitsu:123"}),
    ("movie", {"imdb_id": "tt9000002", "stremio_id": "tt9000002"}),
    ("episode", {"series_id": "tt0944947", "video_id": "tt0944947:1:2", "season": 1, "episode": 2}),
    ("music_track", {"provider": "ytmusic", "item_id": "abc", "uri": "ytmusic://track/abc"}),
    ("music_album", {"provider": "apple_music", "item_id": "1"}),
    ("music_playlist", {"provider": "spotify", "item_id": "x"}),
    ("immich_assets", {"asset_ids": ["a-1", "a-2"], "start_index": 1}),
    ("immich_album", {"album_id": "al-1", "start_index": 3, "live": True}),
    ("file", {"transfer_id": "t-0001"}),
    ("stream", {"url": "https://media.example/x.m3u8", "format": "hls"}),
    ("webpage", {"url": "https://films.example/watch/x"}),
    ("mirror", {"mirror_id": "m-1"}),
    ("music_search", {"query": "June Vale Violet Hour"}),
]

BAD_REFS = [
    ("nope", {}),
    ("youtube_video", []),
    ("youtube_video", {"video_id": "short"}),
    ("youtube_video", {"video_id": "ALPINELIGHT", "extra": 1}),
    ("youtube_video", {"video_id": "ALPINELIGHT", "index": True}),
    ("youtube_video", {"video_id": "ALPINELIGHT", "index": -1}),
    ("movie", {}),
    ("movie", {"imdb_id": "nm123"}),
    ("episode", {"series_id": "tt1"}),
    ("music_track", {"provider": "Bad Provider", "item_id": "x"}),
    ("music_track", {"provider": "ytmusic", "item_id": "a\nb"}),
    ("immich_assets", {"asset_ids": []}),
    ("immich_assets", {"asset_ids": ["a", "a"]}),
    ("immich_assets", {"asset_ids": ["../etc"]}),
    ("immich_assets", {"asset_ids": ["a"], "start_index": 5}),
    ("immich_album", {"album_id": "x", "live": "yes"}),
    ("file", {"transfer_id": "/tmp/x"}),
    ("stream", {"url": "file:///etc/passwd"}),
    ("stream", {"url": "https://media.example/x", "format": "exe"}),
    ("webpage", {"url": "https://user:pw@example.org/"}),
    ("mirror", {}),
    ("music_search", {}),
    ("music_search", {"query": "June Vale", "uri": "ytmusic://track/abc"}),
]


@pytest.mark.parametrize(("media_type", "ref"), GOOD_REFS)
def test_good_refs_validate_and_have_keys(media_type, ref):
    out = validate_ref(media_type, ref)
    assert out == ref
    assert media_key(media_type, out)


@pytest.mark.parametrize(("media_type", "ref"), BAD_REFS)
def test_bad_refs_are_refused(media_type, ref):
    with pytest.raises(MediaError):
        validate_ref(media_type, ref)


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://example.org/a", True),
        ("http://example.org:8080/a?b=c", True),
        ("ftp://example.org/", False),
        ("https:///nohost", False),
        ("https://a b.example/", False),
        ("https://example.org:99999/", False),
        ("https://u@example.org/", False),
        ("x" * 3000, False),
        (None, False),
        ("https://exa\x00mple.org", False),
        ("https://[::1", False),
    ],
)
def test_url_problem(url, ok):
    assert (url_problem(url) is None) is ok


def test_signed_urls_are_detected():
    assert is_signed_url("https://cdn.example/v.mp4?Signature=abc&Expires=1")
    assert is_signed_url("https://cdn.example/v.mp4?X-Amz-Credential=x")
    assert not is_signed_url("https://www.youtube.com/watch?v=abc&t=3")


def test_media_round_trip_and_wire_validation():
    media = Media("youtube_video", {"video_id": "ALPINELIGHT"}, "Alpine Light", duration=2707)
    wire = media_to_wire(media, "/api/v1/art/x")
    assert validate_media(wire)["duration"] == 2707.0
    back = media_from_wire(wire, artwork_url="https://img.example/a.jpg")
    assert back.ref == {"video_id": "ALPINELIGHT"} and back.artwork_url
    for bad in (
        {"type": "youtube_video"},
        "x",
        {**wire, "duration": -1},
        {**wire, "live": "no"},
        {**wire, "title": 3},
        {**wire, "unknown": 1},
        {**wire, "type": 7},
    ):
        with pytest.raises(MediaError):
            validate_media(bad)


def test_codes():
    assert C.normalize_code("7kq4-mxd2") == "7KQ4MXD2"
    assert C.normalize_code(" 7KQ4 MXD2 ") == "7KQ4MXD2"
    for bad in ("7KQ4-MXD", "7KQ4-MXD0", None, 12345678, "x" * 40, "IIII-LLLL"):
        assert C.normalize_code(bad) is None
    assert C.format_code("7KQ4MXD2") == "7KQ4-MXD2"
    assert set(C.ERROR_CODES) == set(C.ERROR_HTTP_STATUS)


@pytest.mark.parametrize("name", fixtures.fixture_names())
def test_every_fixture_is_a_valid_snapshot(name):
    data = fixtures.load_fixture(name)
    schemas.validate("snapshot", data)
    for item in data["queue"]["items"]:
        assert item["media"]["title"]
    blob = json.dumps(data).lower()
    for secret in ("bearer", "password", "x-amz", "signature="):
        assert secret not in blob


def test_required_fixtures_exist_with_their_story():
    names = set(fixtures.fixture_names())
    assert {
        "fresh",
        "household",
        "guest-request",
        "pairing-pending",
        "photos",
        "mirror",
        "music",
        "recovery",
        "match",
    } <= names
    fresh = fixtures.load_fixture("fresh")
    assert fresh["settings"]["history.enabled"] is False and fresh["settings"]["airplay.enabled"] is False
    assert (
        fresh["settings"]["browser.origin"] is None
        and fresh["devices"] == []
        and fresh["queue"]["items"] == []
    )
    request = fixtures.load_fixture("guest-request")["requests"][0]
    assert request["sender"]["name"] == "Jules" and request["media"]["title"] == "Coast by Rail"
    assert request["will_pause"] == "Alpine Light"
    pending = fixtures.load_fixture("pairing-pending")["pairing"]["requests"][0]
    assert pending["device_name"] == "Alex’s Pixel" and pending["confirm_code"] == "7KQ4-MXD2"
    photos = fixtures.load_fixture("photos")["photos"]
    assert photos["album"] == {"id": "al-italian-summer", "title": "Italian summer", "count": 9}
    assert (
        photos["index"] == 3
        and photos["items"][5]["kind"] == "video"
        and photos["items"][5]["duration"] == 24
    )
    assert fixtures.load_fixture("mirror")["mirror"]["state"] == "live"
    music = fixtures.load_fixture("music")["now_playing"]
    assert (music["media"]["title"], music["position"], music["duration"]) == ("Violet Hour", 68.0, 227.0)
    assert music["player"]["id"] == "couchside"
    assert fixtures.load_fixture("recovery")["recovery"]["problem"]["message"] == "This page needs a sign-in"
    years = [c["year"] for c in fixtures.load_fixture("match")["match"]["candidates"]]
    assert years == [1961, 2023]


def test_load_unknown_fixture():
    with pytest.raises(FileNotFoundError):
        fixtures.load_fixture("../secrets")


REQUESTS_OK = {
    "pair_start": {
        "device_name": "Alex’s Pixel",
        "platform": "android",
        "code": "7KQ4-MXD2",
        "client_nonce": "abcdefghijklmnop",
    },
    "guest_join": {"invite": "abcdefghijklmnopqrstuv", "name": "Jules"},
    "resolve": {"input": {"kind": "url", "url": "https://youtu.be/x"}},
    "command": {
        "command_id": "0123456789abcdef",
        "tv_id": "tv",
        "preview_id": "pv-1",
        "action": "queue",
        "candidate": 0,
        "player": None,
        "start_time": 734.0,
        "remember_player": False,
        "private": False,
    },
    "queue_move": {"item_id": "i-1", "before": None, "base_revision": 3},
    "control": {"command_id": "0123456789abcdef", "action": "seek", "value": 12.5, "item_id": "i-1"},
    "remote": {"key": "ok"},
    "remote_text": {"text": "hello"},
    "remote_power": {"on": True},
    "photos_control": {
        "action": "options",
        "options": {"duration": 8, "transition": "crossfade", "live": True},
    },
    "transfer_create": {"name": "clip.mp4", "size": 1000, "mime": "video/mp4"},
    "mirror_start": {"command_id": "0123456789abcdef"},
    "mirror_signal": {"type": "mirror_signal", "mirror_id": "m-1", "sdp": {"type": "offer"}},
    "session_private": {"private": True},
    "players_default": {"type": "youtube_video", "player": "vacuumtube"},
    "ui_command": {"id": 1, "command": "pairing.offer"},
    "mirror_stop": {"id": 1, "command": "mirror.stop", "mirror_id": "m-1", "restore_focus": False},
}

REQUESTS_BAD = {
    "pair_start": [
        {"device_name": "x", "platform": "android", "client_nonce": "abcdefghijklmnop"},
        {
            "device_name": "x",
            "platform": "android",
            "code": "a",
            "offer": "abcdefghijklmnopq",
            "client_nonce": "abcdefghijklmnop",
        },
        {"device_name": "", "platform": "android", "code": "a", "client_nonce": "abcdefghijklmnop"},
        {"device_name": "x", "platform": "tizen", "code": "a", "client_nonce": "abcdefghijklmnop"},
    ],
    "command": [
        {"command_id": "short", "tv_id": "tv", "preview_id": "p", "action": "queue"},
        {"command_id": "0123456789abcdef", "tv_id": "tv", "preview_id": "p", "action": "now"},
        {
            "command_id": "0123456789abcdef",
            "tv_id": "tv",
            "preview_id": "p",
            "action": "queue",
            "sender": "someone",
        },
        {
            "command_id": "0123456789abcdef",
            "tv_id": "tv",
            "preview_id": "p",
            "action": "queue",
            "start_time": -1,
        },
    ],
    "control": [{"command_id": "0123456789abcdef", "action": "shell", "item_id": "i"}],
    "remote": [{"key": "power"}, {"key": "ok", "x": 1}],
    "resolve": [{"input": {"kind": "url"}}, {"input": {"kind": "ftp", "url": "x"}}, {"input": []}],
    "queue_move": [
        {"item_id": "i", "base_revision": -1},
        {"item_id": "i", "before": None, "base_revision": 1.5},
    ],
    "transfer_create": [{"name": "x", "size": 0}, {"name": "x", "size": 1, "mime": "not a mime"}],
    "mirror_start": [
        {"command_id": "0123456789abcdef", "audio": "yes"},
        {"command_id": "0123456789abcdef", "profile": "x" * 33},
        {"command_id": "0123456789abcdef", "video": True},
    ],
    "ui_command": [{"command": "x"}, {"id": 1, "command": "rm -rf"}],
    "mirror_stop": [{"restore_focus": "no"}, {"mirror_id": 7}],
}


@pytest.mark.parametrize("name", sorted(REQUESTS_OK))
def test_requests_accept_good_bodies(name):
    schemas.validate(name, REQUESTS_OK[name])


@pytest.mark.parametrize(("name", "body"), [(n, b) for n, bs in REQUESTS_BAD.items() for b in bs])
def test_requests_refuse_bad_bodies(name, body):
    with pytest.raises(schemas.SchemaError):
        schemas.validate(name, body)


def test_responses_and_events():
    schemas.validate("error", {"ok": False, "error": {"code": "forbidden", "message": "no"}})
    with pytest.raises(schemas.SchemaError):
        schemas.validate("error", {"ok": True, "error": {"code": "forbidden", "message": "no"}})
    with pytest.raises(schemas.SchemaError):
        schemas.validate("error", {"ok": False, "error": {"code": "teapot", "message": "no"}})
    schemas.validate(
        "event",
        {
            "type": "event",
            "revision": 3,
            "event": "command",
            "data": {"command_id": "c-1", "status": "queued"},
        },
    )
    schemas.validate("event", {"type": "event", "revision": 4, "event": "revision", "data": {}})
    for bad in (
        {"type": "event", "revision": 4, "event": "nonsense", "data": {}},
        {"type": "event", "revision": 4, "event": "command", "data": {"command_id": "c", "status": "done"}},
    ):
        with pytest.raises(schemas.SchemaError):
            schemas.validate("event", bad)
    schemas.validate(
        "info",
        {
            "protocol": 1,
            "tv_id": "t",
            "name": "Living Room TV",
            "version": "0.1.0",
            "pairing": "closed",
            "browser_origin": None,
            "pin": "a" * 43,
        },
    )
    schemas.validate("pair_state", {"state": "approved", "device_id": "d", "token": "t" * 40})


def test_validators_cover_edge_types():
    S = schemas
    with pytest.raises(S.SchemaError):
        S.Num(0, 1).validate(float("nan"))
    with pytest.raises(S.SchemaError):
        S.Num(0, 1).validate(True)
    with pytest.raises(S.SchemaError):
        S.Int().validate(1.5)
    with pytest.raises(S.SchemaError):
        S.Num(0, 1).validate(2)
    with pytest.raises(S.SchemaError):
        S.Arr(S.Bool(), 1).validate([True, False])
    with pytest.raises(S.SchemaError):
        S.Arr(S.Bool()).validate("x")
    with pytest.raises(S.SchemaError):
        S.Obj(values=S.Bool()).validate({"a": 1})
    with pytest.raises(S.SchemaError):
        S.Null().validate(0)
    with pytest.raises(S.SchemaError):
        S.Str(enum=("a",)).validate("b")
    with pytest.raises(S.SchemaError):
        S.Str(3).validate("abcd")
    with pytest.raises(S.SchemaError):
        S.Str().validate(1)
    assert S.Any_().validate(object) is object
    assert S.Obj(values=S.Bool()).json()["additionalProperties"] == {"type": "boolean"}
    assert S.Maybe(S.Int(0)).json()["anyOf"][1] == {"type": "null"}


def test_immich_album_partial_selection():
    from couchloom_protocol.media import MediaError, validate_ref

    ref = validate_ref("immich_album", {"album_id": "al-1", "asset_ids": ["a-1", "a-2"], "start_index": 1})
    assert ref["asset_ids"] == ["a-1", "a-2"]
    with pytest.raises(MediaError):
        validate_ref("immich_album", {"album_id": "al-1", "asset_ids": ["a-1"], "live": True})
    with pytest.raises(MediaError):
        validate_ref("immich_album", {"album_id": "al-1", "asset_ids": []})


def fixture(name):
    document = json.loads((fixtures.fixture_dir() / f"{name}.json").read_text())
    schemas.validate(document["_schema"], document["value"])
    return document["value"]


def test_request_fixtures_validate():
    names = {path.stem for path in (fixtures.fixture_dir() / "requests").glob("*.json")}
    assert names == {
        "mirror-start",
        "mirror-start-sound",
        "mirror-start-sound-ahead",
        "mirror-start-background",
    }
    assert set(fixture("requests/mirror-start")) == {"command_id"}  # all an older receiver takes
    sound = fixture("requests/mirror-start-sound")
    assert sound["audio"] is True
    schemas.validate("mirror_start", {**sound, "profile": "a profile of a later phone"})
    ahead = fixture("requests/mirror-start-sound-ahead")
    assert ahead == {**sound, "sound_ahead": 0.054}
    for wrong in (0.6, -0.6, None, "0.05"):
        with pytest.raises(schemas.SchemaError):
            schemas.validate("mirror_start", {**ahead, "sound_ahead": wrong})
    behind = fixture("requests/mirror-start-background")
    assert behind == {**ahead, "background": True}
    with pytest.raises(schemas.SchemaError):
        schemas.validate("mirror_start", {**behind, "background": "yes"})


def test_the_phone_is_told_what_is_in_the_background():
    snapshot = fixture("responses/snapshot-device-background")
    assert snapshot["mirror"]["state"] == "live" and snapshot["mirror"]["background"] is True
    assert snapshot["now_playing"]["status"] == "paused" and snapshot["now_playing"]["background"] is True


def test_capabilities_say_what_this_receiver_can_do():
    info = fixture("responses/info")
    assert info["capabilities"]["command_progress"] and info["capabilities"]["player_availability"]
    assert info["capabilities"]["mirror"]["audio"] is info["capabilities"]["mirror"]["sound_ahead"] is True
    assert info["capabilities"]["mirror"]["background"] is True
    older = {key: value for key, value in info.items() if key != "capabilities"}
    schemas.validate("info", older)
    schemas.validate("info", {**older, "capabilities": {"mirror": None, "later": {"x": 1}}})
    with pytest.raises(schemas.SchemaError):
        schemas.validate("info", {**older, "capabilities": {"mirror": {"audio": True}}})


def test_mirror_stats_may_be_mostly_null_but_never_partly_missing():
    before = fixture("responses/mirror-stats-connecting")
    assert before["silent"] is None and before["video"]["width"] is None
    measured = ("received_fps", "decoded_fps", "presented_fps", "bitrate", "dropped", "pending")
    video = {**before["video"], **dict.fromkeys((*measured, "longest_stall"))}
    schemas.validate("mirror_stats", {**before, "video": video})
    del video["hold"]  # of receivers since 2026-12-25
    schemas.validate("mirror_stats", {**before, "video": video})
    del video["bitrate"]
    with pytest.raises(schemas.SchemaError):
        schemas.validate("mirror_stats", {**before, "video": video})


def test_how_long_a_photo_stays_is_a_whole_number_both_ways():
    """JSON text tells 8 from 8.0, and a client with an integer there cannot read the second."""
    snapshot = fixtures.load_fixture("photos")
    options = snapshot["photos"]["options"]
    for wrong in (8.0, 2.5):
        photos = {**snapshot["photos"], "options": {**options, "duration": wrong}}
        with pytest.raises(schemas.SchemaError):
            schemas.validate("snapshot", {**snapshot, "photos": photos})
        with pytest.raises(schemas.SchemaError):
            schemas.validate("photos_control", {"action": "options", "options": {"duration": wrong}})


def test_mirror_block_of_older_and_newer_receivers():
    snapshot = fixtures.load_fixture("mirror")
    assert snapshot["mirror"]["audio"] in C.MIRROR_AUDIO and snapshot["mirror"]["stalled"] is False
    for key in ("audio", "stalled"):
        del snapshot["mirror"][key]
    schemas.validate("snapshot", snapshot)
    with pytest.raises(schemas.SchemaError):
        schemas.validate("snapshot", {**snapshot, "mirror": {**snapshot["mirror"], "audio": "muted"}})


def test_sound_of_older_and_newer_receivers():
    """The owner's ``sound`` block, the setting behind it and a request that cannot wait (2026-12-23)."""
    snapshot = fixtures.load_fixture("household-owner")
    assert "sound" not in snapshot and snapshot["settings"]["cast.after"] == C.SETTINGS_DEFAULTS["cast.after"]
    block = {"output": "busy", "apps": ["Stremio TV"], "message": "It did not let go."}
    for value in (None, block, {**block, "output": "free", "apps": [], "message": None}):
        schemas.validate("snapshot", {**snapshot, "sound": value})
    with pytest.raises(schemas.SchemaError):
        schemas.validate("snapshot", {**snapshot, "sound": {**block, "output": "silent"}})
    with pytest.raises(schemas.SchemaError):
        schemas.validate("snapshot", {**snapshot, "settings": {"cast.after": "sometimes"}})
    (request,) = fixtures.load_fixture("guest-request")["requests"]
    for default in C.REQUEST_DEFAULTS:
        schemas.validate("snapshot", {**snapshot, "requests": [{**request, "default_action": default}]})
    with pytest.raises(schemas.SchemaError):
        schemas.validate("snapshot", {**snapshot, "requests": [{**request, "default_action": "play_now"}]})


def test_response_fixtures_validate():
    folder = fixtures.fixture_dir() / "responses"
    names = sorted(folder.glob("*.json"))
    assert len(names) >= 9
    for path in names:
        document = json.loads(path.read_text())
        schemas.validate(document["_schema"], document["value"])
    snapshot = json.loads((folder / "snapshot-device.json").read_text())["value"]
    assert snapshot["you"]["role"] == "device" and "history" not in snapshot and "settings" not in snapshot
