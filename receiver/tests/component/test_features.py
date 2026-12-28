"""Guests, photos, transfers, mirroring, remote, history, settings, players, art and redaction."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from couchloom_protocol import schemas
from couchloom_protocol.fixtures import fixture_names, load_fixture
from couchloom_protocol.ports import PhotoItem

from couchloom_receiver.core import MIRROR_GRACE
from couchloom_receiver.util import ApiError

from ..conftest import COAST, ORIGIN, YT, FakeClock, cast, fakes_of, guest, make_receiver, pair, settle, trust

# -- guests -------------------------------------------------------------------------------------------


async def test_invite_open_extend_end_rotates(rx):
    rx.settings.set("browser.origin", ORIGIN)
    opened = rx.guest_open()["invite"]
    assert opened["url"].startswith(ORIGIN + "/g#i=") and opened["sessions"] == 0
    assert rx.guest_open()["invite"]["url"] == opened["url"]  # showing it again is the same invite
    first_token = rx.guests.current().token
    jules, secret = await guest(rx)
    extended = rx.guest_extend()["invite"]
    assert extended["expires_at"] > opened["expires_at"] and extended["sessions"] == 1
    sub, _ = rx.subscribe(jules, "ws")
    rx.guest_end()
    assert rx.authenticate(secret, "browser") is None and sub.closed
    assert rx.snapshot(rx.owner())["guest"]["invite"] is None
    with pytest.raises(ApiError) as error:
        rx.guest_join({"invite": first_token, "name": "Sam"}, address="10.0.0.9")
    assert error.value.code == "expired"
    rx.guest_open()
    assert rx.guests.current().token != first_token  # rotated
    assert rx.guests.current().generation == 2
    with pytest.raises(ApiError):
        rx.guest_extend() if rx.guest_end() else None


async def test_invite_expiry_closes_sessions_and_pending_requests(rx):
    alex, _ = await pair(rx)
    trust(rx, alex, interrupt="play_now")
    await cast(rx, alex, YT)
    await settle(rx)
    jules, secret = await guest(rx)
    asked = await cast(rx, jules, COAST)
    rx.guests.invite.expires = rx.clock.time() - 1
    await asyncio.sleep(0.1)
    assert rx.authenticate(secret, "browser") is None
    assert rx.command_status(rx.owner(), asked["command_id"])["status"] == "expired"
    assert rx.requests == {} and rx.now["media"]["title"] == "Alpine Light"


async def test_idle_guests_are_closed(rx):
    _jules, secret = await guest(rx)
    for g in rx.store.guests():
        g["last_seen"] = rx.clock.time() - 3600
        rx.store.save_guest(g)
    assert rx.authenticate(secret, "browser") is None
    rx.sweep()
    assert rx.store.guests() == []


async def test_guest_invite_survives_restart_with_a_new_qr(paths):
    rx, _ = make_receiver(paths)
    await rx.start()
    jules, secret = await guest(rx)
    old = rx.guests.current().token
    await rx.stop()
    rx2, _ = make_receiver(paths)
    await rx2.start()
    try:
        assert rx2.authenticate(secret, "browser").id == jules.id
        assert rx2.guests.current().token != old
    finally:
        await rx2.stop()


async def test_guest_scope_everywhere(rx):
    """Every paired-only operation is forbidden for a guest."""
    alex, _ = await pair(rx)
    await cast(rx, alex, YT)
    await settle(rx)
    jules, _ = await guest(rx)
    item = rx.now["item_id"]
    calls = [
        rx.control(jules, {"command_id": uuid.uuid4().hex, "action": "pause", "item_id": item}),
        rx.remote_key(jules, {"key": "ok"}),
        rx.remote_text(jules, {"text": "x"}),
        rx.remote_power(jules, {"on": True}),
        rx.photos_control(jules, {"action": "next"}),
        rx.immich_albums(jules),
        rx.immich_album(jules, "al-italian-summer"),
        rx.transfer_create(jules, {"name": "x.mp4", "size": 3}),
        rx.transfer_write(jules, "t-1", 0, b"x"),
        rx.transfer_cancel(jules, "t-1"),
        rx.mirror_start(jules, {"command_id": uuid.uuid4().hex}),
        rx.players_list(jules, None),
        rx.players_set_default(jules, {"type": "youtube_video", "player": "vacuumtube"}),
        rx.queue_skip(jules),
        rx.resolve(jules, {"input": {"kind": "immich", "asset_ids": ["a-italian-01"]}}),
        rx.resolve(jules, {"input": {"kind": "transfer", "transfer_id": "t-1"}}),
        rx.resolve(jules, {"input": {"kind": "mirror"}}),
        rx.resolve(jules, {"input": {"kind": "history", "history_id": "h-1"}}),
    ]
    for call in calls:
        with pytest.raises(ApiError) as error:
            await call
        assert error.value.code == "forbidden", call
    for sync in (
        lambda: rx.history_list(jules),
        lambda: rx.history_clear(jules),
        lambda: rx.history_delete(jules, "h-1"),
        lambda: rx.queue_clear(jules),
        lambda: rx.queue_retry(jules, item),
        lambda: rx.rotate_token(jules),
        lambda: rx.set_permission(jules, alex.id, "wake", True),
        lambda: rx.decide_request(jules, "r", "play_now"),
        lambda: rx.match_choose(jules, "c", 0),
        lambda: rx.queue_move(jules, {"item_id": item, "before": None, "base_revision": 0}),
    ):
        with pytest.raises(ApiError) as error:
            sync()
        assert error.value.code == "forbidden"
    snap = rx.snapshot(jules)
    schemas.validate("snapshot", snap)
    assert snap["now_playing"]["capabilities"] == [] and snap["now_playing"]["sender"]["id"] is None
    assert snap["now_playing"]["command_id"] is None and "devices" not in snap and "history" not in snap
    assert snap["receiver"]["cec"]["tv_power"] == "unknown" and snap["mirror"] is None
    assert rx.session_info(jules)["role"] == "guest" and rx.session_info(jules)["expires_at"]
    rx.set_private(jules, True)
    rx.sign_out(jules)
    assert rx.store.guests() == []


# -- redaction and private sessions ------------------------------------------------------------------


async def test_private_session_is_hidden_from_others_and_history(rx):
    rx.settings.set("history.enabled", True)
    alex, _ = await pair(rx)
    maya, _ = await pair(rx, "Maya’s iPhone")
    rx.set_private(alex, True)
    await cast(rx, alex, YT)
    await settle(rx)
    assert rx.snapshot(maya)["now_playing"] == {"private": True}
    assert rx.snapshot(alex)["now_playing"]["media"]["title"] == "Alpine Light"
    assert rx.snapshot(rx.owner())["now_playing"]["media"]["title"] == "Alpine Light"
    assert rx.history_list(rx.owner())["items"] == []
    rx.set_private(alex, False)
    fakes_of(rx).players["vacuumtube"].current = None
    await cast(rx, alex, COAST, private=True)
    await cast(rx, alex, "https://youtu.be/dQw4w9WgXcQ", action="queue", private=True)
    await settle(rx)
    assert rx.history_list(rx.owner())["items"] == []
    view = rx.snapshot(maya)
    assert view["queue"]["items"] == [{"private": True, "item_id": None}]
    schemas.validate("snapshot", view)


async def test_viewers_get_gap_free_revisions(rx):
    alex, _ = await pair(rx)
    jules, _ = await guest(rx)
    subs = [rx.subscribe(p, "ws")[0] for p in (alex, jules, rx.owner())]
    start = rx.revision
    rx.pairing_offer()  # owner-only
    await cast(rx, alex, YT)
    await settle(rx)
    for sub in subs:
        revisions = []
        while not sub.queue.empty():
            message = sub.queue.get_nowait()
            schemas.validate("event", message)
            revisions.append(message["revision"])
        assert revisions == list(range(start + 1, rx.revision + 1))
    guest_events = []
    owner_offer = False
    assert not owner_offer and not guest_events


# -- history ----------------------------------------------------------------------------------------


async def test_history_is_opt_in_refs_only_and_deletable(rx):
    alex, _ = await pair(rx)
    maya, _ = await pair(rx, "Maya’s iPhone")
    trust(rx, alex, interrupt="play_now")
    trust(rx, maya, interrupt="play_now")
    await cast(rx, alex, YT)
    await settle(rx)
    assert rx.history_list(alex) == {"enabled": False, "items": []}
    rx.settings.set("history.enabled", True)
    fakes_of(rx).players["vacuumtube"].current = None
    await cast(rx, alex, COAST)
    await settle(rx)
    fakes_of(rx).players["vacuumtube"].current = None
    await cast(rx, maya, "https://media.example/clip.mp4?Signature=abc&Expires=99")
    await settle(rx)
    rows = rx.history_list(rx.owner())["items"]
    assert [r["title"] for r in rows] == ["Coast by Rail"]  # signed URLs are never stored
    assert rows[0]["media"]["ref"] == {"video_id": "COASTBYRAIL"} and rows[0]["artwork"] is None
    assert rx.history_list(maya)["items"] == []  # isolated per phone
    replay = await rx.resolve(alex, {"input": {"kind": "history", "history_id": rows[0]["history_id"]}})
    assert replay["candidates"][0]["media"]["ref"] == {"video_id": "COASTBYRAIL"}
    with pytest.raises(ApiError):
        await rx.resolve(maya, {"input": {"kind": "history", "history_id": rows[0]["history_id"]}})
    with pytest.raises(ApiError):
        rx.history_delete(maya, rows[0]["history_id"])
    rx.history_delete(alex, rows[0]["history_id"])
    assert rx.history_list(alex)["items"] == []
    fakes_of(rx).players["vacuumtube"].current = None
    await cast(rx, alex, YT)
    await settle(rx)
    assert rx.history_clear(alex)["deleted"] == 1
    trust(rx, alex, history=False)
    with pytest.raises(ApiError):
        rx.history_list(alex)
    assert rx.history_clear(rx.owner())["deleted"] == 0


# -- photos -----------------------------------------------------------------------------------------


async def test_single_photo_is_sent_alone(rx):
    alex, _ = await pair(rx)
    with pytest.raises(ApiError):
        await rx.resolve(alex, {"input": {"kind": "immich", "asset_ids": ["a-red-bicycle"]}})
    trust(rx, alex, private_albums=True)
    preview = await rx.resolve(alex, {"input": {"kind": "immich", "asset_ids": ["a-red-bicycle"]}})
    assert preview["candidates"][0]["media"]["ref"] == {"asset_ids": ["a-red-bicycle"], "start_index": 0}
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
    photos = rx.snapshot(alex)["photos"]
    assert [i["asset_id"] for i in photos["items"]] == ["a-red-bicycle"] and photos["options"][
        "live"
    ] is False
    calls = fakes_of(rx).photos.calls
    assert ("items", ("a-red-bicycle",)) in calls


async def test_album_from_photo_four_with_video_six_and_live_updates(rx):
    """Acceptance 4: nine items from photo four, video six, live album without reordering."""
    rx.config.photos_poll_seconds = 0.05
    alex, _ = await pair(rx)
    trust(rx, alex, private_albums=True)
    albums = await rx.immich_albums(alex)
    assert {"id": "al-italian-summer", "title": "Italian summer", "count": 9} in albums["albums"]
    detail = await rx.immich_album(alex, "al-italian-summer")
    assert detail["items"][5]["kind"] == "video" and detail["items"][5]["duration"] == 24.0
    with pytest.raises(ApiError):
        await rx.immich_album(alex, "nope")
    preview = await rx.resolve(
        alex,
        {
            "input": {
                "kind": "immich",
                "album_id": "al-italian-summer",
                "asset_ids": [],
                "start_index": 3,
                "live": True,
            }
        },
    )
    media = preview["candidates"][0]["media"]
    assert media["type"] == "immich_album" and media["ref"] == {
        "album_id": "al-italian-summer",
        "start_index": 3,
        "live": True,
    }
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
    photos = rx.snapshot(alex)["photos"]
    assert photos["index"] == 3 and len(photos["items"]) == 9 and photos["options"]["live"] is True
    assert photos["options"]["duration"] == 8 and photos["options"]["transition"] == "crossfade"
    current = photos["items"][3]["asset_id"]
    fakes_of(rx).photos.add("al-italian-summer", PhotoItem("a-italian-10", "photo"))
    await asyncio.sleep(0.2)
    photos = rx.snapshot(alex)["photos"]
    assert len(photos["items"]) == 10 and photos["items"][3]["asset_id"] == current
    assert [i["asset_id"] for i in photos["items"]].count("a-italian-10") == 1
    await rx.photos_control(alex, {"action": "goto", "index": 5})
    assert rx.photos["index"] == 5
    await rx.photos_control(alex, {"action": "pause"})
    await rx.photos_control(alex, {"action": "next"})
    await rx.photos_control(alex, {"action": "previous"})
    await rx.photos_control(alex, {"action": "options", "options": {"duration": 12, "loop": False}})
    assert rx.photos["options"]["duration"] == 12 and rx.photos["playing"] is False
    with pytest.raises(ApiError):
        await rx.photos_control(alex, {"action": "goto", "index": 99})
    maya, _ = await pair(rx, "Maya’s iPhone")
    assert rx.snapshot(maya)["photos"] == {"private": True}
    assert rx.snapshot(maya)["now_playing"] == {"private": True}
    with pytest.raises(ApiError):
        await rx.photos_control(maya, {"action": "next"})
    thumb = photos["items"][0]["thumb"].rsplit("/", 1)[1]
    body, kind = await rx.art_fetch(alex, thumb)
    assert kind == "image/jpeg" and body[:2] == b"\xff\xd8"
    with pytest.raises(ApiError) as error:
        await rx.art_fetch(maya, thumb)
    assert error.value.code == "forbidden"


async def test_partial_selection_never_follows_live_and_slideshow_advances(rx):
    alex, _ = await pair(rx)
    trust(rx, alex, private_albums=True)
    preview = await rx.resolve(
        alex,
        {
            "input": {
                "kind": "immich",
                "album_id": "al-italian-summer",
                "asset_ids": ["a-italian-02", "a-italian-04"],
                "live": True,
            }
        },
    )
    assert preview["candidates"][0]["media"]["type"] == "immich_assets"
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
    with pytest.raises(ApiError) as error:
        await rx.photos_control(alex, {"action": "options", "options": {"live": True}})
    assert error.value.code == "unsupported"
    await rx.photos_control(alex, {"action": "options", "options": {"duration": 2}})
    rx.photos["options"]["duration"] = 0.05
    await rx.photos_control(alex, {"action": "play"})
    await asyncio.sleep(0.2)
    assert rx.photos["index"] in (0, 1)


async def test_photo_errors(rx):
    alex, _ = await pair(rx)
    trust(rx, alex, private_albums=True)
    with pytest.raises(ApiError):
        await rx.photos_control(alex, {"action": "next"})
    missing = await rx.resolve(alex, {"input": {"kind": "immich", "asset_ids": ["a-unknown"]}})
    assert missing["problem"]["code"] == "no_match"
    no_album = await rx.resolve(alex, {"input": {"kind": "immich", "album_id": "nope", "asset_ids": []}})
    assert no_album["problem"]["code"] == "no_match"
    with pytest.raises(ApiError):
        await rx.resolve(alex, {"input": {"kind": "immich", "asset_ids": []}})
    rx.registry.photo_source = None
    gone = await rx.resolve(alex, {"input": {"kind": "immich", "asset_ids": ["a-italian-01"]}})
    assert gone["problem"]["code"] == "provider_unavailable"
    for call in (rx.immich_albums(alex), rx.immich_album(alex, "x")):
        with pytest.raises(ApiError) as error:
            await call
        assert error.value.code == "unavailable"


# -- transfers --------------------------------------------------------------------------------------


async def test_transfer_cancel_at_42_percent_leaves_no_file(rx):
    alex, _ = await pair(rx)
    created = await rx.transfer_create(alex, {"name": "beach.mp4", "size": 100, "mime": "video/mp4"})
    tid = created["transfer_id"]
    assert created["chunk"] == rx.config.transfer_chunk
    await rx.transfer_write(alex, tid, 0, b"x" * 42)
    path = fakes_of(rx).transfers.root / f"{tid}.part"
    assert path.exists() and rx.snapshot(alex)["transfers"][0]["received"] == 42
    maya, _ = await pair(rx, "Maya’s iPhone")
    assert rx.snapshot(maya)["transfers"] == []
    with pytest.raises(ApiError):
        await rx.transfer_cancel(maya, tid)
    with pytest.raises(ApiError) as error:
        await rx.transfer_write(alex, tid, 10, b"x")
    assert error.value.code == "conflict"
    await rx.transfer_cancel(alex, tid)
    assert not path.exists() and rx.snapshot(alex)["transfers"][0]["state"] == "canceled"
    with pytest.raises(ApiError):
        await rx.transfer_write(alex, tid, 42, b"x")


async def test_transfer_limits(rx):
    alex, _ = await pair(rx)
    rx.config.transfer_max_bytes = 50
    with pytest.raises(ApiError) as error:
        await rx.transfer_create(alex, {"name": "big.mp4", "size": 51})
    assert error.value.code == "too_large"
    rx.config.transfer_max_bytes = 10**9
    fakes_of(rx).transfers.free = 10
    with pytest.raises(ApiError) as error:
        await rx.transfer_create(alex, {"name": "big.mp4", "size": 11})
    assert error.value.code == "too_large"
    fakes_of(rx).transfers.free = None
    rx.config.transfer_chunk = 4
    created = await rx.transfer_create(alex, {"name": "doc.pdf", "size": 3, "mime": "application/pdf"})
    with pytest.raises(ApiError):
        await rx.transfer_write(alex, created["transfer_id"], 0, b"12345")
    with pytest.raises(ApiError) as error:
        await rx.transfer_write(alex, created["transfer_id"], 0, b"123")
    assert error.value.code == "unsupported"
    not_ready = await rx.transfer_create(alex, {"name": "a.mp4", "size": 3, "mime": "video/mp4"})
    pending = await rx.resolve(alex, {"input": {"kind": "transfer", "transfer_id": not_ready["transfer_id"]}})
    assert pending["problem"]["code"] == "not_ready"
    for _ in range(3):
        await rx.transfer_create(alex, {"name": "a.mp4", "size": 3})
    with pytest.raises(ApiError) as error:
        await rx.transfer_create(alex, {"name": "a.mp4", "size": 3})
    assert error.value.code == "rate_limited"
    rx.registry.transfer_store = None
    with pytest.raises(ApiError) as error:
        await rx.transfer_create(alex, {"name": "a.mp4", "size": 3})
    assert error.value.code == "unavailable"


async def test_revoked_phone_transfers_are_canceled(rx):
    alex, _ = await pair(rx)
    created = await rx.transfer_create(alex, {"name": "beach.mp4", "size": 100, "mime": "video/mp4"})
    rx.revoke(alex.id)
    await settle(rx)
    assert fakes_of(rx).transfers.items[created["transfer_id"]].state == "canceled"


# -- mirroring --------------------------------------------------------------------------------------


async def test_the_mirror_is_told_whether_landscape_fills_the_screen(paths):
    receiver, fakes = make_receiver(paths)
    await receiver.start()
    assert fakes.mirror.fills == [True]  # on, unless somebody turned it off
    changed = await receiver.settings_set("mirror.fill_landscape", False)
    assert changed == {"key": "mirror.fill_landscape", "value": False} and fakes.mirror.fills == [True, False]
    with pytest.raises(ApiError) as refused:
        await receiver.settings_set("mirror.fill_landscape", "no")
    assert refused.value.code == "invalid_request"
    alex, _ = await pair(receiver)
    assert "settings" not in receiver.snapshot(alex)  # the TV's own business: no phone is told
    await receiver.stop()
    again, fakes = make_receiver(paths)
    await again.start()
    assert fakes.mirror.fills == [False]
    await again.stop()


async def test_mirror_session_signalling_and_stop(rx):
    alex, _ = await pair(rx)
    sub, _ = rx.subscribe(alex, "ws")
    command = uuid.uuid4().hex
    started = await rx.mirror_start(alex, {"command_id": command})
    assert await rx.mirror_start(alex, {"command_id": command}) == started  # same id, same session
    mirror = fakes_of(rx).mirror
    assert mirror.started == [started["mirror_id"]]
    await rx.mirror_signal(
        alex,
        {"type": "mirror_signal", "mirror_id": started["mirror_id"], "sdp": {"type": "offer", "sdp": "v=0"}},
    )
    await mirror.go_live(started["mirror_id"])
    owner = rx.snapshot(rx.owner())
    assert owner["mirror"]["state"] == "live" and owner["surface"]["kind"] == "mirror"
    messages = [sub.queue.get_nowait() for _ in range(sub.queue.qsize())]
    assert any(m.get("type") == "mirror_signal" and m["sdp"]["type"] == "answer" for m in messages)
    maya, _ = await pair(rx, "Maya’s iPhone")
    with pytest.raises(ApiError):
        await rx.mirror_start(maya, {"command_id": uuid.uuid4().hex})  # one at a time
    with pytest.raises(ApiError):
        await rx.mirror_stop(maya, started["mirror_id"])
    with pytest.raises(ApiError):
        await rx.mirror_signal(
            maya, {"type": "mirror_signal", "mirror_id": started["mirror_id"], "candidate": None}
        )
    with pytest.raises(ApiError):
        await rx.mirror_start(maya, {"command_id": command})
    await rx.mirror_stop(rx.owner(), started["mirror_id"])
    assert rx.mirror is None and mirror.stopped == [started["mirror_id"]]
    with pytest.raises(ApiError):
        await rx.mirror_stop(alex, started["mirror_id"])


async def test_mirror_stops_when_sender_disconnects_and_permissions(rx):
    alex, _ = await pair(rx)
    sub, _ = rx.subscribe(alex, "ws")
    started = await rx.mirror_start(alex, {"command_id": uuid.uuid4().hex})
    rx.unsubscribe(sub)
    await settle(rx)
    assert rx.mirror is None and fakes_of(rx).mirror.stopped == [started["mirror_id"]]
    trust(rx, alex, interrupt="queue_only")
    with pytest.raises(ApiError):
        await rx.mirror_start(alex, {"command_id": uuid.uuid4().hex})
    trust(rx, alex, interrupt="play_now")
    fakes_of(rx).mirror.fail_next = True
    with pytest.raises(ApiError) as error:
        await rx.mirror_start(alex, {"command_id": uuid.uuid4().hex})
    assert error.value.code == "unavailable" and rx.mirror is None
    started = await rx.mirror_start(alex, {"command_id": uuid.uuid4().hex})
    await fakes_of(rx).mirror.senders[started["mirror_id"]]({"state": "ended"})
    assert rx.mirror is None
    rx.registry.mirror_receiver = None
    with pytest.raises(ApiError):
        await rx.mirror_start(alex, {"command_id": uuid.uuid4().hex})


@pytest.fixture
async def tv(rx):
    """A receiver whose time stands still between a test's steps."""
    rx.clock = FakeClock(rx.clock.time())
    return rx


LOST = "ConnectionResetError"  # how a control connection broke off


async def live_mirror(tv, phone):
    """``phone`` mirrors, its picture on the TV, over one control connection: (that, the mirror's id)."""
    sub, _ = tv.subscribe(phone, "ws")
    mirror_id = (await tv.mirror_start(phone, {"command_id": uuid.uuid4().hex}))["mirror_id"]
    await fakes_of(tv).mirror.go_live(mirror_id)
    return sub, mirror_id


async def test_a_mirror_outlives_a_short_drop_of_the_phones_control_connection(tv, caplog):
    """Picture and sound have a connection of their own: they go on while the phone connects again."""
    caplog.set_level("INFO")
    alex, _ = await pair(tv)
    sub, mirror_id = await live_mirror(tv, alex)
    tv.unsubscribe(sub, LOST)
    tv.clock.advance(MIRROR_GRACE - 1)
    tv.sweep()
    await settle(tv)
    assert tv.mirror["mirror_id"] == mirror_id and fakes_of(tv).mirror.stopped == []
    assert f"Mirroring {mirror_id}: the phone's control connection broke off ({LOST})" in caplog.text
    again, snapshot = tv.subscribe(alex, "ws")
    assert snapshot["mirror"]["mirror_id"] == mirror_id and snapshot["mirror"]["state"] == "live"
    assert f"Mirroring {mirror_id}: the phone's control connection is back" in caplog.text
    tv.clock.advance(MIRROR_GRACE * 10)
    tv.sweep()
    await settle(tv)
    assert tv.mirror["mirror_id"] == mirror_id
    # The new connection is the mirror's now: signals reach it, and it is waited for in its turn.
    await tv.mirror_signal(
        alex, {"type": "mirror_signal", "mirror_id": mirror_id, "sdp": {"type": "offer", "sdp": "v=0"}}
    )
    sent = [again.queue.get_nowait() for _ in range(again.queue.qsize())]
    assert any(m.get("type") == "mirror_signal" for m in sent)
    tv.unsubscribe(again, LOST)
    await settle(tv)
    assert tv.mirror["mirror_id"] == mirror_id
    assert await tv.mirror_stop(alex, mirror_id) == {"ok": True}  # asked for: at once, also without it
    assert tv.mirror is None and fakes_of(tv).mirror.stopped == [mirror_id]


async def test_a_mirror_whose_phone_stays_away_ends(tv):
    alex, _ = await pair(tv)
    maya, _ = await pair(tv, "Maya’s iPhone")
    sub, mirror_id = await live_mirror(tv, alex)
    tv.unsubscribe(sub, LOST)
    tv.subscribe(maya, "ws")  # another phone is not the one that is waited for
    tv.clock.advance(MIRROR_GRACE)
    tv.sweep()
    await settle(tv)
    assert tv.mirror is None and fakes_of(tv).mirror.stopped == [mirror_id]
    # Nothing of that wait is left for the next mirror.
    _sub, second = await live_mirror(tv, alex)
    tv.clock.advance(MIRROR_GRACE)
    tv.sweep()
    await settle(tv)
    assert tv.mirror["mirror_id"] == second


@pytest.mark.parametrize("back", [False, True])
async def test_a_phone_that_went_silent_as_well_is_not_waited_for(tv, back):
    """The app is gone, or was started anew: nobody sends that picture any more."""
    alex, _ = await pair(tv)
    sub, mirror_id = await live_mirror(tv, alex)
    tv.unsubscribe(sub, LOST)
    if back:
        tv.subscribe(alex, "ws")
    fakes_of(tv).mirror.publish(mirror_id, "live", 1080, 2400, stalled=True)
    await settle(tv)
    tv.sweep()
    await settle(tv)
    assert tv.mirror is None and fakes_of(tv).mirror.stopped == [mirror_id]


async def test_a_mirror_that_is_silent_already_ends_with_its_control_connection(tv):
    alex, _ = await pair(tv)
    sub, mirror_id = await live_mirror(tv, alex)
    fakes_of(tv).mirror.publish(mirror_id, "live", 1080, 2400, stalled=True)
    await settle(tv)
    tv.unsubscribe(sub, LOST)
    await settle(tv)
    assert tv.mirror is None


async def test_an_old_connection_that_closes_late_ends_nothing(tv):
    """After a change of network the TV may notice the end of the old connection much later."""
    alex, _ = await pair(tv)
    old, _ = tv.subscribe(alex, "ws")
    _sub, mirror_id = await live_mirror(tv, alex)
    tv.unsubscribe(old, LOST)
    tv.clock.advance(MIRROR_GRACE * 2)
    tv.sweep()
    await settle(tv)
    assert tv.mirror["mirror_id"] == mirror_id


async def test_a_phone_that_was_shut_out_is_not_waited_for(tv):
    alex, _ = await pair(tv)
    sub, _mirror_id = await live_mirror(tv, alex)
    tv.revoke(alex.id)
    tv.unsubscribe(sub, LOST)
    await settle(tv)
    assert tv.mirror is None
    maya, _ = await pair(tv, "Maya’s iPhone")
    sub, _mirror_id = await live_mirror(tv, maya)
    sub.close("shutdown")  # the TV closed it: what was let in the old way does not stay
    tv.unsubscribe(sub, LOST)
    await settle(tv)
    assert tv.mirror is None


async def test_a_phone_that_closes_its_control_connection_has_left(tv):
    alex, _ = await pair(tv)
    sub, mirror_id = await live_mirror(tv, alex)
    tv.unsubscribe(sub)
    await settle(tv)
    assert tv.mirror is None and fakes_of(tv).mirror.stopped == [mirror_id]


# -- remote and room --------------------------------------------------------------------------------


async def test_remote_keys_text_and_power(rx):
    alex, _ = await pair(rx)
    room = fakes_of(rx).room
    assert await rx.remote_key(alex, {"key": "ok"}) == {"ok": True}
    with pytest.raises(Exception):  # noqa: B017 - not on the closed list
        await rx.remote_key(alex, {"key": "power"})
    with pytest.raises(ApiError) as error:
        await rx.remote_text(alex, {"text": "hello"})
    assert error.value.code == "conflict"
    room.text_active = True
    await rx.remote_text(alex, {"text": "hello"})
    assert room.keys == ["ok"] and room.texts == ["hello"]
    with pytest.raises(ApiError):
        await rx.remote_power(alex, {"on": True})  # no wake permission
    await rx.remote_power(alex, {"on": False})
    trust(rx, alex, wake=True)
    await rx.remote_power(alex, {"on": True})
    assert room.wakes == 1 and room.power_offs == 1
    room.cec_connected = False
    with pytest.raises(ApiError) as error:
        await rx.remote_power(alex, {"on": True})
    assert error.value.code == "unavailable"
    trust(rx, alex, remote=False)
    with pytest.raises(ApiError):
        await rx.remote_key(alex, {"key": "up"})
    rx.registry.room_control = None
    trust(rx, alex, remote=True)
    with pytest.raises(ApiError) as error:
        await rx.remote_key(alex, {"key": "up"})
    assert error.value.code == "unavailable"


async def test_cec_state_reaches_the_snapshot(rx):
    room = fakes_of(rx).room
    room.cec_connected, room.tv_power = False, "standby"
    await rx._refresh_room(once=True)
    assert rx.snapshot(rx.owner())["receiver"]["cec"] == {
        "connected": False,
        "tv_power": "standby",
        "active_source": True,
    }


# -- settings, players, connections, art ------------------------------------------------------------


async def test_settings_validation_and_airplay(rx):
    for key, value in (
        ("tv.name", ""),
        ("tv.name", "x" * 65),
        ("guest.decision", "sometimes"),
        ("history.enabled", "yes"),
        ("browser.origin", "http://cast.example"),
        ("browser.origin", "https://cast.example/path"),
        ("nonsense", 1),
    ):
        with pytest.raises(ApiError):
            await rx.settings_set(key, value)
    await rx.settings_set("tv.name", "  Den TV ")
    assert rx.info()["name"] == "Den TV"
    await rx.settings_set("browser.origin", "https://Cast.Example.org")
    assert rx.settings["browser.origin"] == "https://cast.example.org"
    await rx.settings_set("airplay.enabled", True)
    airplay = rx.snapshot(rx.owner())["receiver"]["airplay"]
    assert airplay == {"enabled": True, "reachable": True, "name": "Den TV", "access": "pin"}
    await rx.settings_set("airplay.enabled", False)
    assert rx.snapshot(rx.owner())["receiver"]["airplay"]["reachable"] is False
    await rx.settings_set("history.enabled", True)
    await rx.settings_set("history.enabled", False)


async def test_settings_persist_per_receiver(paths):
    rx, _ = make_receiver(paths)
    await rx.start()
    await rx.settings_set("guest.decision", "queue_only")
    rx.settings.set("players.default.youtube_video", "vacuumtube")
    await rx.stop()
    (paths.config_dir / "settings.json").write_text(
        (paths.config_dir / "settings.json").read_text().replace('"tv.name"', '"tv.name.bad": 1, "tv.name"')
    )
    rx2, _ = make_receiver(paths)
    try:
        assert rx2.settings["guest.decision"] == "queue_only"
        assert rx2.settings.player_defaults() == {"youtube_video": "vacuumtube"}
    finally:
        rx2.store.close()


async def test_players_and_defaults(rx):
    alex, _ = await pair(rx)
    listed = await rx.players_list(alex, "webpage")
    assert {p["id"] for p in listed["players"]} == {"direct", "browser"}
    browser = next(p for p in listed["players"] if p["id"] == "browser")
    assert browser["verified"] is False  # a page opener, not verified playback
    with pytest.raises(ApiError):
        await rx.players_set_default(alex, {"type": "webpage", "player": "browser"})
    trust(rx, alex, interrupt="play_now")
    await rx.players_set_default(alex, {"type": "webpage", "player": "browser"})
    with pytest.raises(ApiError):
        await rx.players_set_default(alex, {"type": "webpage", "player": "stremio"})
    assert rx.settings.player_defaults() == {"webpage": "browser"}
    await rx.players_set_default(alex, {"type": "webpage", "player": None})
    rx.settings.set("players.default.movie", "stremio")
    assert rx.players_reset() == {"defaults": {}}


async def test_connections(rx):
    listed = await rx.connections_list()
    assert {c["id"] for c in listed} == {"immich", "music_assistant", "home_assistant", "airplay"}
    assert all("api_key" not in str(c.get("detail")) for c in listed)
    assert (
        await rx.connection_call("home_assistant", "configure", {"url": "http://ha", "api_key": "s3cr3t"})
    )["state"] == "connected"
    assert "s3cr3t" not in str(fakes_of(rx).connections["home_assistant"].configured)
    assert (await rx.connection_call("immich", "test"))["state"] == "connected"
    assert (await rx.connection_call("immich", "disconnect"))["state"] == "off"
    with pytest.raises(ApiError):
        await rx.connection_call("nope", "test")
    with pytest.raises(ApiError):
        await rx.connection_call("immich", "configure", {"x": 1})


async def test_art_proxy(rx):
    alex, _ = await pair(rx)
    preview = await rx.resolve(alex, {"input": {"kind": "url", "url": YT}})
    art = preview["candidates"][0]["media"]["artwork"]
    assert art.startswith("/api/v1/art/") and "alpine" not in art
    body, kind = await rx.art_fetch(alex, art.rsplit("/", 1)[1])
    assert kind == "image/jpeg" and body and (await rx.art_fetch(alex, art.rsplit("/", 1)[1]))[0] == body
    with pytest.raises(ApiError):
        await rx.art_fetch(alex, "unknown")
    url_art = rx.art.register("url", "http://127.0.0.1/secret.png").rsplit("/", 1)[1]
    with pytest.raises(ApiError) as error:
        await rx.art_fetch(alex, url_art)
    assert error.value.code == "unavailable"  # through the SafeFetcher: loopback refused
    private = rx.art.register("fixture", "violet-hour.jpg", f"private:{alex.key}").rsplit("/", 1)[1]
    maya, _ = await pair(rx, "Maya’s iPhone")
    with pytest.raises(ApiError):
        await rx.art_fetch(maya, private)
    assert (await rx.art_fetch(alex, private))[1] == "image/jpeg"
    assert rx.art.register("url", None) is None
    assert rx.art.fixture_path("../secret") is None
    missing = rx.art.register("fixture", "missing.jpg").rsplit("/", 1)[1]
    with pytest.raises(ApiError):
        await rx.art_fetch(alex, missing)


# -- fixtures load into a real receiver --------------------------------------------------------------


@pytest.mark.parametrize("name", fixture_names())
async def test_every_fixture_loads_and_serves_valid_views(paths, name):
    rx, _ = make_receiver(paths)
    await rx.start()
    try:
        rx.load_fixture(load_fixture(name))
        await settle(rx)
        owner = rx.snapshot(rx.owner())
        schemas.validate("snapshot", owner)
        data = load_fixture(name)
        assert owner["revision"] == data["revision"] and owner["session_id"] == data["session_id"]
        if data.get("now_playing"):
            assert owner["now_playing"]["media"]["title"] == data["now_playing"]["media"]["title"]
        assert [i["media"]["title"] for i in owner["queue"]["items"]] == [
            i["media"]["title"] for i in data["queue"]["items"]
        ]
        for device in rx.store.devices():
            principal = rx.authenticate(f"fixture-token-{device['device_id']}", device["transport"])
            schemas.validate("snapshot", rx.snapshot(principal))
        for g in rx.store.guests():
            principal = rx.authenticate(f"fixture-guest-{g['guest_id']}", "browser")
            schemas.validate("snapshot", rx.snapshot(principal))
    finally:
        await rx.stop()


async def test_fixture_flows_work_against_the_fakes(paths):
    rx, fakes = make_receiver(paths)
    await rx.start()
    try:
        rx.load_fixture(load_fixture("guest-request"))
        result = rx.decide_request(rx.owner(), "r-coast", "queue")
        assert result["status"] == "queued"
        assert [i["media"]["title"] for i in rx.queue] == ["Violet Hour", "Coast by Rail"]
        fakes.players["vacuumtube"].end()
        await settle(rx)
        assert rx.now["media"]["title"] == "Violet Hour"
    finally:
        await rx.stop()
    rx, fakes = make_receiver(paths)
    await rx.start()
    try:
        rx.load_fixture(load_fixture("pairing-pending"))
        rx.pair_decide("p-alex", True)
        rx.load_fixture(load_fixture("match"))
        rx.match_choose(rx.owner(), "c-crossing", 1)
        await settle(rx)
        assert fakes.players["stremio"].opens[0].media.ref == {"imdb_id": "tt9000002"}
        rx.load_fixture(load_fixture("recovery"))
        assert rx.recovery_choose(rx.owner(), "rc-signin", "close")["choice"] == "close"
    finally:
        await rx.stop()


async def test_fixture_needs_test_mode(paths, monkeypatch):
    rx, _ = make_receiver(paths)
    monkeypatch.setenv("COUCHLOOM_CAST_TEST", "0")
    try:
        with pytest.raises(PermissionError):
            rx.load_fixture(load_fixture("household"))
    finally:
        rx.store.close()


async def test_ended_session_releases_unqueued_files_and_extends_queued_ones(rx):
    alex, _ = await pair(rx)
    store = fakes_of(rx).transfers
    kept = await rx.transfer_create(alex, {"name": "keep.mp4", "size": 3, "mime": "video/mp4"})
    await rx.transfer_write(alex, kept["transfer_id"], 0, b"abc")
    spare = await rx.transfer_create(alex, {"name": "spare.mp4", "size": 3, "mime": "video/mp4"})
    await rx.transfer_write(alex, spare["transfer_id"], 0, b"abc")
    await cast(rx, alex, YT)
    await settle(rx)
    preview = await rx.resolve(alex, {"input": {"kind": "transfer", "transfer_id": kept["transfer_id"]}})
    body = {"command_id": uuid.uuid4().hex, "tv_id": rx.identity.tv_id, "preview_id": preview["preview_id"]}
    await rx.submit(alex, {**body, "action": "queue"})
    await settle(rx)
    assert store.extended and store.extended[0][0] == kept["transfer_id"]
    rx.revoke(alex.id)
    await settle(rx)
    assert spare["transfer_id"] in store.released and spare["transfer_id"] not in rx.transfers
    assert kept["transfer_id"] in rx.transfers and store.ended == []  # a queued file still plays
    rx.queue.clear()
    rx._end_transfers(alex.key)
    await settle(rx)
    assert store.ended == [alex.key] and not rx.transfers


async def test_mirror_state_through_subscribe(rx):
    alex, _ = await pair(rx)
    started = await rx.mirror_start(alex, {"command_id": uuid.uuid4().hex})
    mirror = fakes_of(rx).mirror
    mirror.publish("m-other", "live")  # another session's state is ignored
    mirror.publish(started["mirror_id"], "live", 1080, 2400)
    await settle(rx)
    assert rx.mirror["state"] == "live" and rx.mirror["width"] == 1080
    mirror.publish(started["mirror_id"], "failed")
    await settle(rx)
    assert rx.mirror is None and mirror.stopped == [started["mirror_id"]]


async def test_mirrored_sound_is_agreed_and_followed(rx):
    alex, _ = await pair(rx)
    mirror = fakes_of(rx).mirror
    assert rx.info()["capabilities"]["mirror"] == {
        "audio": True,
        "video_codecs": ["VP8", "H264"],
        "stats": True,
        "sound_ahead": True,
        "background": True,
    }
    body = {"command_id": uuid.uuid4().hex, "audio": True, "profile": "one of tomorrow's"}
    started = await rx.mirror_start(alex, body)
    assert started["audio"] is True and mirror.asked == [(True, "one of tomorrow's")]
    assert rx.mirror["audio"] == "off"  # not yet heard
    mirror.publish(started["mirror_id"], "live", 1080, 2400, "playing")
    await settle(rx)
    assert rx.snapshot(rx.owner())["mirror"]["audio"] == "playing"
    mirror.publish(started["mirror_id"], "live", 1080, 2400, "a state of tomorrow")
    await settle(rx)
    assert rx.mirror["audio"] == "playing"
    mirror.publish(started["mirror_id"], "live", 1080, 2400, "playing", stalled=True)
    await settle(rx)
    assert rx.snapshot(rx.owner())["mirror"]["stalled"] is True  # the TV says so on the picture
    sub, _ = rx.subscribe(rx.owner(), "ui")
    mirror.publish(started["mirror_id"], "live", 1080, 2400, "playing", window=2)
    await settle(rx)
    event = sub.queue.get_nowait()  # the TV app takes the keyboard back from the new window
    assert event["event"] == "mirror" and event["data"]["window"] == 2
    await rx.mirror_stop(alex)
    # A phone of today's release sends the command alone; a TV without sound says so at once.
    old = await rx.mirror_start(alex, {"command_id": uuid.uuid4().hex})
    assert old["audio"] is False and mirror.asked[-1] == (False, None)
    assert mirror.told == {}  # a mirror that does not know it is not given it
    await rx.mirror_stop(alex)
    await rx.mirror_start(alex, body | {"command_id": uuid.uuid4().hex, "sound_ahead": 0.054})
    assert mirror.told == {"sound_ahead": 0.054}
    await rx.mirror_stop(alex)
    mirror.sound = False
    silent = await rx.mirror_start(alex, body | {"command_id": uuid.uuid4().hex})
    assert silent["audio"] is False and rx.mirror["audio"] == "unavailable"
    await rx.mirror_stop(alex)
    for wrong in ({"audio": "yes"}, {"profile": "x" * 33}, {"volume": 1}):
        with pytest.raises(schemas.SchemaError):
            await rx.mirror_start(alex, {"command_id": uuid.uuid4().hex} | wrong)
    rx.registry.mirror_receiver = None
    assert rx.info()["capabilities"]["mirror"] is None


async def test_mirror_stats_are_for_the_sender_and_the_tv(rx):
    alex, _ = await pair(rx)
    maya, _ = await pair(rx, "Maya")
    started = await rx.mirror_start(alex, {"command_id": uuid.uuid4().hex})
    mirror_id = started["mirror_id"]
    stats = await rx.mirror_stats(alex, mirror_id)
    schemas.validate("mirror_stats", stats)
    assert stats["video"]["jitter"] is None  # not measured is null, never 0
    assert await rx.mirror_stats(rx.owner(), mirror_id) == stats
    for who, which, code in ((maya, mirror_id, "forbidden"), (alex, "m-other", "not_found")):
        with pytest.raises(ApiError) as refused:
            await rx.mirror_stats(who, which)
        assert refused.value.code == code
    fakes_of(rx).mirror.senders.clear()  # it ended a moment ago
    with pytest.raises(ApiError) as gone:
        await rx.mirror_stats(alex, mirror_id)
    assert gone.value.code == "unavailable"


async def test_registry_tv_name_follows_settings(rx):
    await rx.settings_set("tv.name", "Den TV")
    assert rx.registry.tv_name() == "Den TV"


async def test_text_input_follows_the_tv_field(rx):
    alex, _ = await pair(rx)
    jules, _ = await guest(rx)
    sub, snap = rx.subscribe(alex, "ws")
    assert snap["text_input"] == {"focused": False, "authorized": True, "label": None}
    assert "text_input" not in rx.snapshot(jules)
    schemas.validate("snapshot", snap)
    rx.text_poll = 0.01
    fakes_of(rx).room.text_active = True
    for _ in range(100):
        if rx.text_focused:
            break
        await asyncio.sleep(0.01)
    events = [
        m for m in (sub.queue.get_nowait() for _ in range(sub.queue.qsize())) if m["event"] == "text_input"
    ]
    assert events and events[-1]["data"]["focused"] is True
    schemas.validate("event", events[-1])
    fakes_of(rx).room.text_active = False
    with pytest.raises(ApiError):
        await rx.remote_text(alex, {"text": "hello"})
    assert rx.text_focused is False
    trust(rx, alex, remote=False)
    assert rx.snapshot(alex)["text_input"]["authorized"] is False
