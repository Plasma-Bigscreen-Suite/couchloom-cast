"""Resolving, photos, mirroring, files, history and artwork at their edges."""

from __future__ import annotations

import asyncio
import logging
import uuid
from types import SimpleNamespace

import pytest
from couchloom_protocol.ports import Candidate, Media, Resolution

import couchloom_receiver.core as core_module
from couchloom_receiver.testing.fakes import TINY_PNG
from couchloom_receiver.util import ApiError

from ..conftest import COAST, YT, cast, fakes_of, pair, settle, trust
from .test_airplay import air, song, tv  # noqa: F401 - the fixture

ALBUM = "al-italian-summer"


async def trusted(rx):
    alex, _ = await pair(rx)
    return trust(rx, alex, interrupt="play_now", private_albums=True, history=True)


async def submit(rx, principal, preview, action="play_now"):
    body = {
        "command_id": uuid.uuid4().hex,
        "tv_id": rx.identity.tv_id,
        "preview_id": preview["preview_id"],
        "action": action,
    }
    return await rx.submit(principal, body)


async def show(rx, principal, source):
    preview = await rx.resolve(principal, {"input": {"kind": "immich", **source}})
    assert preview["preview_id"], preview
    result = await submit(rx, principal, preview)
    await settle(rx)
    return result


async def next_photos(sub) -> dict:
    while True:
        message = await asyncio.wait_for(sub.queue.get(), 5)
        if message.get("event") == "photos":
            return message["data"]


# -- resolving -----------------------------------------------------------------------------------


async def test_resolve_problems_that_are_not_errors(rx):
    alex = await trusted(rx)
    mirror = await rx.resolve(alex, {"input": {"kind": "mirror"}})
    assert mirror["problem"]["code"] == "unsupported" and mirror["preview_id"] is None
    partly = await rx.resolve(
        alex, {"input": {"kind": "immich", "album_id": ALBUM, "asset_ids": ["a-italian-01", "a-gone"]}}
    )
    assert partly["problem"]["code"] == "no_match"

    async def slow():
        raise TimeoutError

    fakes_of(rx).photos.albums = slow
    silent = await rx.resolve(alex, {"input": {"kind": "immich", "album_id": ALBUM, "asset_ids": []}})
    assert silent["problem"] == {
        "code": "provider_unavailable",
        "message": "Immich did not answer",
        "alternatives": [],
    }
    with pytest.raises(ApiError) as unknown:
        await rx.resolve(alex, {"input": {"kind": "transfer", "transfer_id": "t-9999"}})
    assert unknown.value.code == "not_found"


async def test_history_that_can_no_longer_be_opened(rx):
    alex = await trusted(rx)
    stale = {
        "command_id": "c-old",
        "player": "VacuumTube",
        "sender": alex.sender(),
        "media": {"type": "youtube_video", "ref": {"video_id": "not a video id!"}, "title": "Old"},
    }
    rx.store.add_history("h-old", rx.clock.time(), alex.key, stale)
    preview = await rx.resolve(alex, {"input": {"kind": "history", "history_id": "h-old"}})
    assert preview["problem"]["code"] == "expired" and preview["preview_id"] is None
    with pytest.raises(ApiError, match="can no longer be opened") as replay:
        await rx.history_replay(rx.owner(), "h-old")
    assert replay.value.code == "unavailable" and replay.value.extra["problem"]["code"] == "expired"


async def test_old_previews_are_forgotten(rx):
    alex = await trusted(rx)
    first = await rx.resolve(alex, {"input": {"kind": "url", "url": YT}})
    for _ in range(512):
        await rx.resolve(alex, {"input": {"kind": "url", "url": COAST}})
    assert len(rx.previews) == 512
    with pytest.raises(ApiError) as expired:
        await submit(rx, alex, first)
    assert expired.value.code == "expired"


# -- files and history ---------------------------------------------------------------------------


async def upload(rx, principal, name="beach.mp4"):
    created = await rx.transfer_create(principal, {"name": name, "size": 4, "mime": "video/mp4"})
    await rx.transfer_write(principal, created["transfer_id"], 0, b"mp4!")
    return created["transfer_id"]


async def test_a_file_that_left_the_tv_cannot_be_cast(rx):
    alex = await trusted(rx)
    transfer_id = await upload(rx, alex)
    preview = await rx.resolve(rx.owner(), {"input": {"kind": "transfer", "transfer_id": transfer_id}})
    rx.sign_out(alex)  # the phone leaves: its unqueued files go with it
    with pytest.raises(ApiError, match="no longer on the TV") as gone:
        await submit(rx, rx.owner(), preview)
    assert gone.value.code == "not_found"


async def test_history_skips_files_and_counts_a_resumed_item_once(tv):  # noqa: F811
    await tv.settings_set("history.enabled", True)
    alex = await trusted(tv)
    transfer_id = await upload(tv, alex)
    preview = await tv.resolve(alex, {"input": {"kind": "transfer", "transfer_id": transfer_id}})
    await submit(tv, alex, preview)
    await settle(tv)
    assert tv.now["media"]["type"] == "file" and tv.history_list(alex)["items"] == []
    first = await cast(tv, alex, YT)
    await settle(tv)
    air(tv).say(session=song())  # interrupts Alpine Light
    await settle(tv)
    await cast(tv, alex, "https://media.example/clips/harbour.mp4")
    await settle(tv)
    await tv.queue_skip(alex)  # Alpine Light comes back, as the same command
    await settle(tv)
    assert tv.now["command_id"] == first["command_id"]
    titles = [row["title"] for row in tv.history_list(alex)["items"]]  # AirPlay's are not a phone's
    assert sorted(titles) == ["Alpine Light", "harbour.mp4"]


# -- photos --------------------------------------------------------------------------------------


async def test_a_photo_ending_ends_the_slideshow(rx):
    alex = await trusted(rx)
    await show(rx, alex, {"asset_ids": ["a-red-bicycle"]})
    assert rx.photos is not None
    fakes_of(rx).players["immich_viewer"].end()
    await settle(rx)
    assert rx.photos is None and rx.now is None


async def test_photos_can_be_stopped_during_the_first_one(rx):
    """The viewer says what plays before it answers the open, and then not before the next photo."""
    alex = await trusted(rx)
    await show(rx, alex, {"album_id": ALBUM, "asset_ids": []})
    offered = rx.snapshot(alex)["now_playing"]["capabilities"]
    assert offered == ["play", "pause", "next", "previous", "stop"]
    body = {"command_id": uuid.uuid4().hex, "item_id": rx.now["item_id"], "action": "stop"}
    assert (await rx.control(alex, body))["ok"] is True
    await settle(rx)
    assert rx.now is None and rx.photos is None


async def test_what_a_player_says_by_itself_is_not_overtaken_by_a_question(rx):
    """Its answer to that question may be older than its news, or about something else by now."""
    alex = await trusted(rx)
    viewer = fakes_of(rx).players["immich_viewer"]
    asked, answer = asyncio.Event(), asyncio.Event()

    async def slow():
        old = viewer.current
        asked.set()
        await answer.wait()
        return old

    viewer.state = slow
    await show(rx, alex, {"album_id": ALBUM, "asset_ids": []})
    await asyncio.wait_for(asked.wait(), 5)
    viewer.emit(status="paused", rate=0.0)
    await settle(rx)
    answer.set()
    await settle(rx)
    assert rx.now["status"] == "paused"


async def test_a_player_that_cannot_say_what_plays_keeps_its_cast(rx, caplog):
    caplog.set_level(logging.INFO, "couchloom_receiver.core")
    alex = await trusted(rx)

    async def gone():
        raise ConnectionError

    fakes_of(rx).players["immich_viewer"].state = gone
    await show(rx, alex, {"album_id": ALBUM, "asset_ids": []})
    assert rx.now["status"] == "playing" and rx.now["capabilities"] == []
    assert "Immich did not say what it can do: ConnectionError" in caplog.text


async def test_a_cast_after_photos_ends_them(rx):
    alex = await trusted(rx)
    await show(rx, alex, {"asset_ids": ["a-red-bicycle"]})
    await cast(rx, alex, YT)
    await settle(rx)
    assert rx.photos is None and rx.now["media"]["title"] == "Alpine Light"


async def test_photos_without_a_source_or_with_a_failing_one(rx, caplog):
    alex = await trusted(rx)
    preview = await rx.resolve(alex, {"input": {"kind": "immich", "asset_ids": ["a-red-bicycle"]}})
    source = rx.registry.photo_source
    rx.registry.photo_source = None  # Immich was disconnected after the preview
    await submit(rx, alex, preview)
    await settle(rx)
    assert rx.now["media"]["type"] == "immich_assets" and rx.photos is None
    rx.registry.photo_source = source

    async def broken(album_id):
        raise ConnectionError("Immich is restarting")

    source.album_items = broken
    with caplog.at_level(logging.WARNING, logger="couchloom_receiver.core"):
        await show(rx, alex, {"album_id": ALBUM, "asset_ids": []})
    assert rx.photos is None and "Photos could not be listed: ConnectionError" in caplog.text


async def test_a_cast_while_the_album_is_listed_wins(rx):
    alex = await trusted(rx)
    source = fakes_of(rx).photos
    listed = source.album_items
    release = asyncio.Event()

    async def slow(album_id):
        await release.wait()
        return await listed(album_id)

    preview = await rx.resolve(alex, {"input": {"kind": "immich", "album_id": ALBUM, "asset_ids": []}})
    source.album_items = slow
    await submit(rx, alex, preview)
    for _ in range(20):
        await asyncio.sleep(0)
    await cast(rx, alex, YT)
    await asyncio.sleep(0)
    release.set()
    await settle(rx)
    assert rx.now["media"]["title"] == "Alpine Light" and rx.photos is None


async def test_a_resolver_may_send_part_of_an_album(rx):
    class Picks:
        id = "picks"

        def claims(self, url):
            return url.startswith("https://picks.example/")

        async def resolve(self, url, *, room):
            ref = {"album_id": ALBUM, "asset_ids": ["a-italian-03", "a-italian-01"]}
            media = Media("immich_album", ref, "Italian summer", "2 picks", "Immich")
            return Resolution([Candidate(media, player_ids=("immich_viewer",))])

    rx.registry.add_resolver(Picks(), priority=10)
    alex = await trusted(rx)
    await cast(rx, alex, "https://picks.example/italy")
    await settle(rx)
    assert [i["asset_id"] for i in rx.photos["items"]] == ["a-italian-01", "a-italian-03"]
    assert rx.photos["album"]["count"] == 2


async def test_a_slideshow_without_loop_stops_at_the_end(rx, monkeypatch):
    monkeypatch.setattr(core_module, "PHOTO_DEFAULTS", dict(core_module.PHOTO_DEFAULTS, duration=0.01))
    alex = await trusted(rx)
    await show(rx, alex, {"asset_ids": ["a-red-bicycle"]})
    sub, _ = rx.subscribe(alex, "ws")
    result = await rx.photos_control(alex, {"action": "options", "options": {"loop": False}})
    assert result["playing"] is True
    while (await next_photos(sub))["playing"]:
        pass
    assert rx.photos["playing"] is False and rx.photos["index"] == 0


async def test_a_selection_never_polls_the_album(rx):
    rx.config.photos_poll_seconds = 0.002
    alex = await trusted(rx)
    source = fakes_of(rx).photos
    await show(rx, alex, {"asset_ids": ["a-italian-01", "a-italian-02"]})
    source.calls.clear()
    await asyncio.sleep(0.05)  # many poll intervals pass
    assert not any(call[0] == "album_items" for call in source.calls)
    await cast(rx, alex, YT)
    await settle(rx)
    await asyncio.sleep(0.01)  # the old poll wakes, finds no photos and ends
    assert rx.photos is None and source.calls == []


async def test_turning_live_on_refreshes_unless_immich_is_away(rx):
    alex = await trusted(rx)
    source = fakes_of(rx).photos
    await show(rx, alex, {"album_id": ALBUM, "asset_ids": []})
    count = rx.photos["album"]["count"]
    rx.registry.photo_source = None
    await rx.photos_control(alex, {"action": "options", "options": {"live": True}})
    await rx.idle()
    rx.registry.photo_source = source

    async def broken(album_id):
        raise ConnectionError("Immich is restarting")

    listed = source.album_items
    source.album_items = broken
    source.add(ALBUM, source.album_assets["al-red-bicycle"][0])
    await rx.photos_control(alex, {"action": "options", "options": {"live": True}})
    await rx.idle()
    assert rx.photos["album"]["count"] == count  # nothing could be read: nothing changed
    source.album_items = listed
    await rx.photos_control(alex, {"action": "options", "options": {"live": True}})
    await rx.idle()
    assert rx.photos["album"]["count"] == count + 1 and rx.photos["options"]["live"] is True


class SlideshowPlayerSession:
    def __init__(self):
        self.listeners = []
        self.state = {
            "album": None,
            "items": [{"asset_id": "a-red-bicycle", "kind": "photo"}],
            "index": 0,
            "playing": True,
            "options": {"duration": 8, "loop": True, "live": False},
        }

    def snapshot(self):
        return dict(self.state)


async def test_an_adapter_slideshow_follows_only_photo_items(paths):
    from ..conftest import make_receiver

    receiver, fakes = make_receiver(paths)
    viewer = fakes.players["immich_viewer"]
    viewer.session = None
    viewer.on_session = []
    await receiver.start()
    try:
        alex = await trusted(receiver)
        session = SlideshowPlayerSession()
        await cast(receiver, alex, YT)
        await settle(receiver)
        viewer.session = session
        for listener in viewer.on_session:
            listener(session)  # a slideshow appears while a video is on screen: not ours
        assert receiver.photos is None
        await show(receiver, alex, {"asset_ids": ["a-red-bicycle"]})
        session.listeners[0](session)
        assert receiver.photos["delegated"] is True
        viewer.session = None  # the adapter dropped it without telling us yet
        with pytest.raises(ApiError) as gone:
            await receiver.photos_control(alex, {"action": "next"})
        assert gone.value.code == "not_found"
    finally:
        await receiver.stop()


# -- mirroring and artwork -----------------------------------------------------------------------


async def test_late_signals_of_an_ended_mirror_are_dropped(rx):
    alex = await trusted(rx)
    sub, _ = rx.subscribe(alex, "ws")
    started = await rx.mirror_start(alex, {"command_id": uuid.uuid4().hex})
    send_signal = fakes_of(rx).mirror.senders[started["mirror_id"]]
    await rx.mirror_stop(alex)
    while not sub.queue.empty():
        sub.queue.get_nowait()
    await send_signal({"sdp": {"type": "answer", "sdp": "v=0 late"}})
    await send_signal({"state": "live"})
    assert sub.queue.empty() and rx.mirror is None


async def test_photo_artwork_needs_immich(rx):
    unknown = rx.art.register("immich", "a-unknown", "photos").removeprefix("/api/v1/art/")
    with pytest.raises(ApiError) as missing:
        await rx.art_fetch(rx.owner(), unknown)
    assert missing.value.code == "not_found"
    rx.registry.photo_source = None
    with pytest.raises(ApiError) as away:
        await rx.art_fetch(rx.owner(), unknown)
    assert away.value.code == "unavailable"


async def test_web_artwork_is_fetched_once_and_cached(rx):
    fetched = []

    class Fetcher:
        async def fetch(self, url, **kwargs):
            fetched.append(url)
            return SimpleNamespace(ok=True, content_type="image/png; charset=binary", body=TINY_PNG)

    rx.registry.fetcher = Fetcher()
    opaque = rx.art.register("url", "https://images.example/alpine.png").removeprefix("/api/v1/art/")
    assert await rx.art_fetch(rx.owner(), opaque) == (TINY_PNG, "image/png")
    assert await rx.art_fetch(rx.owner(), opaque) == (TINY_PNG, "image/png")
    assert fetched == ["https://images.example/alpine.png"]


async def test_a_mirror_receiver_may_stop_synchronously(rx):
    from couchloom_receiver.testing import FakeMirrorReceiver

    class PlainStop(FakeMirrorReceiver):
        def stop(self, mirror_id):  # a plain function: the port allows it
            self.stopped.append(mirror_id)

    receiver = PlainStop()
    rx.registry.set_mirror_receiver(receiver)
    alex = await trusted(rx)
    started = await rx.mirror_start(alex, {"command_id": uuid.uuid4().hex})
    await rx.mirror_stop(alex, started["mirror_id"])
    assert receiver.stopped == [started["mirror_id"]] and rx.mirror is None


async def test_the_mirror_problem_reaches_the_phone_and_a_slow_signal_keeps_the_socket(rx, monkeypatch):
    alex = await trusted(rx)
    sub, _ = rx.subscribe(alex, "ws")
    started = await rx.mirror_start(alex, {"command_id": uuid.uuid4().hex})
    mirror_id = started["mirror_id"]
    while not sub.queue.empty():
        sub.queue.get_nowait()
    problem = {
        "code": "timeout",
        "message": "The phone and the TV could not reach each other on this network",
    }
    await fakes_of(rx).mirror.senders[mirror_id]({"problem": problem, "extra": "dropped"})
    assert sub.queue.get_nowait() == {"type": "mirror_signal", "mirror_id": mirror_id, "problem": problem}
    # A receiver that does not answer in time: the phone gets an error, nothing else breaks.
    hung = asyncio.Event()

    async def slow_signal(_mirror_id, _message):
        await hung.wait()

    monkeypatch.setattr(fakes_of(rx).mirror, "signal", slow_signal)
    monkeypatch.setattr(core_module, "CALL_TIMEOUT", 0.05)
    with pytest.raises(ApiError) as slow:
        await rx.mirror_signal(alex, {"type": "mirror_signal", "mirror_id": mirror_id, "candidate": None})
    assert slow.value.code == "unavailable" and rx.mirror is not None
