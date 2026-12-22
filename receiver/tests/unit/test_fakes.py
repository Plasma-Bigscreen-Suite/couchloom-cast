"""The shipped fakes (couchloom_receiver.testing) behave like the adapters they stand in for.

Every package's tests and ``couchloom-castd --fakes`` rely on them, so their own rules are
checked here: an open is never performed twice, the sample resolver understands only the
sample hosts, the photo source is read-only, transfers never grow past what was announced.
"""

from __future__ import annotations

import pytest
from couchloom_protocol.ports import Media, OpenRequest, Problem

from couchloom_receiver.testing.fakes import (
    TINY_PNG,
    FakePhotoSource,
    FakePlayer,
    FakeResolver,
    FakeRoomControl,
    FakeTransferStore,
    default_players,
)


def players() -> dict[str, FakePlayer]:
    return {p.id: p for p in default_players()}


def video(command_id: str = "c-1", start: float | None = None) -> OpenRequest:
    return OpenRequest(command_id, Media("youtube_video", {"video_id": "ALPINELIGHT"}, "Alpine Light"), start)


def test_listeners_hear_at_once_without_an_event_loop():
    player = players()["vacuumtube"]
    heard = []
    unsubscribe = player.subscribe(lambda pid, state: heard.append((pid, state.status)))
    player.emit(status="paused")
    assert heard == [("vacuumtube", "paused")]
    unsubscribe()
    unsubscribe()  # twice is harmless
    player.emit(status="playing")
    assert len(heard) == 1


async def test_the_same_command_never_opens_twice():
    player = players()["vacuumtube"]
    player.open_delay = 0.001
    first = await player.open(video())
    again = await player.open(video())
    assert again is first and player.duplicate_opens == ["c-1"] and len(player.opens) == 1
    assert (await player.focus()).ok and await player.close() is None


async def test_music_only_plays_on_this_tvs_speaker():
    music = players()["couchside"]
    track = Media("music_track", {"provider": "ytmusic", "item_id": "violet-hour"}, "Violet Hour")
    refused = await music.open(OpenRequest("c-2", track, None, "Kitchen"))
    assert not refused.ok and refused.problem.code == "player_missing"
    assert (await music.open(OpenRequest("c-3", track, None, ""))).ok


async def test_controls_follow_what_is_showing():
    player = players()["vacuumtube"]
    idle = await player.control("pause", None, None)
    assert not idle.ok and idle.problem.code == "not_ready"
    await player.open(video(start=12.0))
    assert (await player.control("volume_up", None, None)).ok
    assert player.volume.level == pytest.approx(0.41)
    assert (await player.control("volume_down", None, None)).ok
    assert player.volume.level == pytest.approx(0.36)
    await player.control("mute", None, None)
    assert player.volume.muted is True
    await player.control("volume_set", 0.5, None)
    assert player.volume.level == 0.5 and player.volume.muted is True
    await player.control("unmute", None, None)
    assert player.volume.muted is False
    await player.control("seek_by", -30, None)
    assert player.current.position == 0.0
    wrong = await player.control("pause", None, "something-else")
    assert wrong.problem.code == "wrong_item"


async def test_expired_links_fail_honestly():
    direct = players()["direct"]
    link = Media("stream", {"url": "https://media.example/expired/clip.mp4", "format": "mp4"})
    result = await direct.open(OpenRequest("c-4", link))
    assert not result.ok and result.problem.code == "expired"


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("https://www.youtube.com/watch?v=short", "invalid_url"),
        ("https://unknown.example/video", "unsupported_media"),
        ("https://films.example/unknown-title", "no_match"),
    ],
)
async def test_resolver_problems(url, code):
    resolver = FakeResolver()
    assert resolver.claims(url)
    resolution = await resolver.resolve(url, room=None)
    assert resolution.problem is not None and resolution.problem.code == code
    assert not resolver.claims("https://elsewhere.org/")


async def test_resolver_samples():
    resolver = FakeResolver()
    short = await resolver.resolve("https://youtu.be/COASTBYRAIL?t=90s", room=None)
    assert short.candidates[0].media.title == "Coast by Rail" and short.candidates[0].start_time == 90.0
    live = await resolver.resolve("https://www.youtube.com/live/LIVESTREAM1", room=None)
    assert live.candidates[0].media.live
    music = await resolver.resolve("https://music.apple.com/album/violet-hour?substitute=1", room="Den")
    assert music.candidates[0].notes == ("Plays in Den", "substitute")
    stream = await resolver.resolve("https://media.example/live/index.m3u8?start=5", room=None)
    assert stream.candidates[0].media.ref["format"] == "hls" and stream.candidates[0].start_time == 5.0


async def test_photo_source_is_read_only(tmp_path):
    photos = FakePhotoSource(tmp_path)
    assert (await photos.status()).ok
    photos.connected = False
    assert not (await photos.status()).ok
    assert await photos.thumbnail("a-red-bicycle") == (TINY_PNG, "image/png")
    assert await photos.thumbnail("a-italian-01") == (TINY_PNG, "image/png")  # no sample picture here
    assert await photos.thumbnail("a-unknown") is None
    assert [chunk async for chunk in photos.original("a-red-bicycle")] == [TINY_PNG]
    assert ("original", "a-red-bicycle") in photos.calls
    assert not any(name.startswith(("delete", "update", "upload")) for name in dir(photos))


async def test_transfers_stop_at_the_announced_size(tmp_path):
    store = FakeTransferStore(tmp_path / "transfers")
    info = await store.create("device:d-1", "clip.mp4", 4, "video/mp4")
    info = await store.write(info.transfer_id, 0, b"abc")
    assert info.received == 3
    failed = await store.write(info.transfer_id, 3, b"too much")
    assert failed.state == "failed" and failed.problem.code == "too_large"
    assert not (tmp_path / "transfers" / f"{info.transfer_id}.part").exists()
    assert (await store.get(info.transfer_id)).state == "failed"
    assert await store.get("t-unknown") is None


async def test_transfer_cleanup_keeps_known_files(tmp_path):
    root = tmp_path / "transfers"
    store = FakeTransferStore(root)
    assert await store.cleanup() == 0  # nothing yet
    info = await store.create("device:d-1", "clip.mp4", 4, "video/mp4")
    (root / "left-over.part").write_bytes(b"x")
    assert await store.cleanup() == 1
    assert (root / f"{info.transfer_id}.part").exists()
    assert await store.cleanup(startup=True) == 1
    assert list(root.iterdir()) == []


async def test_room_refuses_unknown_keys_and_text_without_a_field():
    room = FakeRoomControl()
    assert (await room.key("ok")).ok and room.keys == ["ok"]
    refused = await room.key("volume_up")
    assert not refused.ok and refused.problem.code == "unsupported"
    typed = await room.text("Alpine")
    assert not typed.ok and typed.problem == Problem("not_ready", "No text field")
    room.text_active = True
    assert (await room.text("Alpine")).ok and room.texts == ["Alpine"]
