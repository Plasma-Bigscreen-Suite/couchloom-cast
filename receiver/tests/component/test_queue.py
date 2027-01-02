"""The single ordered queue per TV: order, roles, advancement and the player's end events."""

from __future__ import annotations

import uuid

import pytest

from couchloom_receiver.util import ApiError

from ..conftest import COAST, YT, cast, fakes_of, guest, pair, settle, trust
from .test_airplay import air, song, tv  # noqa: F401 - the fixture

DIRECT = "https://media.example/into-the-blue.mp4"
MUSIC = "https://music.apple.com/us/album/violet-hour/1"


async def setup_queue(rx):
    alex, _ = await pair(rx)
    trust(rx, alex, interrupt="play_now")
    maya, _ = await pair(rx, "Maya’s iPhone")
    await cast(rx, alex, YT)
    await settle(rx)
    m1 = await cast(rx, maya, MUSIC, action="queue")
    a1 = await cast(rx, alex, COAST, action="queue")
    a2 = await cast(rx, alex, DIRECT, action="queue")
    await settle(rx)
    return alex, maya, [m1["item_id"], a1["item_id"], a2["item_id"]]


def ids(rx):
    return [i["item_id"] for i in rx.queue]


async def test_move_with_base_revision(rx):
    alex, maya, items = await setup_queue(rx)
    base = rx.snapshot(alex)["queue"]["revision"]
    moved = rx.queue_move(alex, {"item_id": items[2], "before": items[0], "base_revision": base})
    assert [i["item_id"] for i in moved["items"]] == [items[2], items[0], items[1]]
    with pytest.raises(ApiError) as error:
        rx.queue_move(alex, {"item_id": items[1], "before": None, "base_revision": base})
    assert error.value.code == "stale_revision" and error.value.extra["queue"]["items"]
    fresh = rx.snapshot(alex)["queue"]["revision"]
    rx.queue_move(alex, {"item_id": items[2], "before": None, "base_revision": fresh})
    assert ids(rx) == [items[0], items[1], items[2]]
    with pytest.raises(ApiError):  # Maya (ask) may only move her own items
        rx.queue_move(maya, {"item_id": items[1], "before": None, "base_revision": rx.queue_revision})
    rx.queue_move(maya, {"item_id": items[0], "before": None, "base_revision": rx.queue_revision})
    for bad in (
        {"item_id": items[0], "before": items[0]},
        {"item_id": items[0], "before": "i-unknown"},
        {"item_id": "i-unknown", "before": None},
    ):
        with pytest.raises(ApiError):
            rx.queue_move(alex, {**bad, "base_revision": rx.queue_revision})


async def test_remove_roles_and_guests_own_pending_only(rx):
    alex, maya, items = await setup_queue(rx)
    jules, _ = await guest(rx)
    rx.settings.set("guest.decision", "queue_only")
    mine = await cast(rx, jules, "https://youtu.be/dQw4w9WgXcQ", action="queue")
    with pytest.raises(ApiError):
        rx.queue_remove(jules, items[0])
    with pytest.raises(ApiError):
        rx.queue_remove(maya, items[1])
    rx.queue_remove(jules, mine["item_id"])
    assert rx.command_status(jules, mine["command_id"])["status"] == "canceled"
    rx.queue_remove(maya, items[0])
    rx.queue_remove(alex, items[1])
    with pytest.raises(ApiError):
        rx.queue_remove(alex, items[1])
    assert ids(rx) == [items[2]]
    for forbidden in (
        lambda: rx.queue_move(jules, {"item_id": items[2], "before": None, "base_revision": 0}),
        lambda: rx.queue_clear(jules),
        lambda: rx.queue_retry(jules, items[2]),
    ):
        with pytest.raises(ApiError) as error:
            forbidden()
        assert error.value.code == "forbidden"
    with pytest.raises(ApiError):
        await rx.queue_skip(jules)


async def test_clear_needs_trust(rx):
    alex, maya, _items = await setup_queue(rx)
    with pytest.raises(ApiError):
        rx.queue_clear(maya)
    assert rx.queue_clear(alex)["items"] == []
    assert rx.queue == []


async def test_advances_on_observed_end_and_ignores_stale_ends(rx):
    _alex, _maya, _items = await setup_queue(rx)
    vt = fakes_of(rx).players["vacuumtube"]
    couchside = fakes_of(rx).players["couchside"]
    vt.end(item_key="SOMETHINGOLD")  # an old item's end on the same player
    couchside.end(item_key="whatever")  # another player's end
    await settle(rx)
    assert rx.now["media"]["title"] == "Alpine Light"
    vt.end()
    await settle(rx)
    assert rx.now["media"]["title"] == "Violet Hour" and rx.now["player"]["id"] == "couchside"
    vt.end(item_key="ALPINELIGHT")  # the old player's late end must not advance the new session
    await settle(rx)
    assert rx.now["media"]["title"] == "Violet Hour"
    couchside.end()
    await settle(rx)
    assert rx.now["media"]["title"] == "Coast by Rail"
    assert len(couchside.opens) == 1  # one playback command for the music


async def test_unknown_duration_and_unavailable_player(rx):
    alex, _maya, items = await setup_queue(rx)
    rx.queue_remove(alex, items[0])
    couch = fakes_of(rx).players["vacuumtube"]
    couch.reachable = False
    couch.end()
    await settle(rx)
    snap = rx.snapshot(alex)
    assert snap["now_playing"] is None and snap["queue"]["paused_reason"] == "player_unavailable"
    assert snap["queue"]["items"][0]["status"] == "queued"
    couch.reachable = True
    rx.queue_retry(alex, items[1])
    await settle(rx)
    assert rx.now["media"]["title"] == "Coast by Rail"
    fakes_of(rx).players["vacuumtube"].end()
    await settle(rx)
    assert rx.now["media"]["type"] == "stream" and rx.now["duration"] is None  # unknown duration is fine


async def test_failed_item_stays_for_retry_and_queue_continues(rx):
    alex, _maya, items = await setup_queue(rx)
    rx.queue_remove(alex, items[0])
    vt = fakes_of(rx).players["vacuumtube"]
    from couchloom_protocol.ports import Problem

    vt.fail_next = Problem("unsupported_media", "Cannot play")
    vt.end()
    await settle(rx)
    snap = rx.snapshot(alex)
    assert snap["queue"]["items"][0]["status"] == "failed" and "retry" in snap["queue"]["items"][0]["can"]
    assert rx.now["media"]["type"] == "stream"
    rx.queue_retry(alex, items[1])
    assert rx.queue[0]["status"] == "queued"
    rx.queue_retry(alex, items[1])  # nothing to retry: unchanged
    fakes_of(rx).players["direct"].end()
    await settle(rx)
    assert rx.now["media"]["title"] == "Coast by Rail"


async def test_manual_stop_pauses_advancement_until_skip(rx):
    alex, maya, _items = await setup_queue(rx)
    await rx.control(alex, {"command_id": uuid.uuid4().hex, "action": "stop", "item_id": rx.now["item_id"]})
    await settle(rx)
    assert rx.now is None and rx.snapshot(alex)["queue"]["paused_reason"] == "stopped"
    await cast(rx, maya, "https://youtu.be/dQw4w9WgXcQ", action="queue")
    await settle(rx)
    assert rx.now is None
    with pytest.raises(ApiError):
        await rx.queue_skip(maya)  # only a trusted phone starts the queue again
    await rx.queue_skip(alex)
    await settle(rx)
    assert rx.now["media"]["title"] == "Violet Hour"


def stop_body(rx):
    return {"command_id": uuid.uuid4().hex, "action": "stop", "item_id": rx.now["item_id"]}


@pytest.fixture(params=[False, True], ids=["silent-stop", "tells-of-stop"])
async def clip(tv, request):  # noqa: F811
    """A clip in the direct player before a video that AirPlay interrupted, or one that was queued."""
    fakes_of(tv).players["direct"].tells_of_stop = request.param
    alex = trust(tv, (await pair(tv))[0], interrupt="play_now")

    async def play(following):
        if following == "interrupted":
            await cast(tv, alex, YT)
            await settle(tv)
            air(tv).say(session=song())
            await settle(tv)
        sent = await cast(tv, alex, "https://media.example/clips/harbour.mp4")
        await settle(tv)
        if following == "queued":
            await cast(tv, alex, YT, action="queue")
            await settle(tv)
        assert tv.now["player"]["id"] == "direct" and [q["status"] for q in tv.queue] == ["queued"]
        detail = tv.queue[0].get("detail") or {}
        assert (detail.get("code") == "interrupted") is (following == "interrupted")
        return alex, sent["command_id"]

    return play


@pytest.mark.parametrize("following", ["interrupted", "queued"])
async def test_skip_starts_the_next_item_whenever_the_player_says_it_ended(tv, clip, following):  # noqa: F811
    alex, command = await clip(following)
    await tv.queue_skip(alex)
    await settle(tv)
    assert tv.now is not None and tv.now["media"]["title"] == "Alpine Light"
    assert tv.snapshot(alex)["queue"]["paused_reason"] is None and tv.queue == []
    status = tv.command_status(alex, command)
    assert status["status"] == "ended" and status["detail"]["code"] == "skipped"


@pytest.mark.parametrize("following", ["interrupted", "queued"])
async def test_stop_pauses_the_queue_whenever_the_player_says_it_ended(tv, clip, following):  # noqa: F811
    alex, command = await clip(following)
    await tv.control(alex, stop_body(tv))
    await settle(tv)
    assert tv.now is None and tv.snapshot(alex)["queue"]["paused_reason"] == "stopped"
    assert [q["status"] for q in tv.queue] == ["queued"]
    status = tv.command_status(alex, command)
    assert status["status"] == "ended" and status["detail"]["code"] == "stopped"


async def test_an_end_after_a_refused_stop_is_an_ordinary_end(tv, clip):  # noqa: F811
    alex, command = await clip("queued")
    direct = fakes_of(tv).players["direct"]
    showing, direct.current = direct.current, None
    with pytest.raises(ApiError):
        await tv.control(alex, stop_body(tv))
    direct.current = showing
    direct.end()
    await settle(tv)
    assert tv.now["media"]["title"] == "Alpine Light"
    assert (tv.command_status(alex, command).get("detail") or {}).get("code") != "stopped"


async def test_skip_roles(rx):
    alex, maya, _items = await setup_queue(rx)
    with pytest.raises(ApiError):
        await rx.queue_skip(maya)  # Alex's show
    await rx.queue_skip(alex)
    await settle(rx)
    assert rx.now["media"]["title"] == "Violet Hour"
    await rx.queue_skip(maya)  # her own item
    await settle(rx)
    assert rx.now["media"]["title"] == "Coast by Rail"
    assert fakes_of(rx).players["couchside"].controls[-1][0] == "stop"


async def test_stremio_ready_pauses_advancement(rx):
    alex, _ = await pair(rx)
    trust(rx, alex, interrupt="play_now")
    preview = await rx.resolve(alex, {"input": {"kind": "url", "url": "https://films.example/the-crossing"}})
    await rx.submit(
        alex,
        {
            "command_id": uuid.uuid4().hex,
            "tv_id": rx.identity.tv_id,
            "preview_id": preview["preview_id"],
            "candidate": 1,
            "action": "play_now",
        },
    )
    await cast(rx, alex, COAST, action="queue")
    await settle(rx)
    assert rx.now["status"] == "ready" and rx.snapshot(alex)["queue"]["paused_reason"] == "awaiting_person"
    assert len(rx.queue) == 1  # waits for a person on the Stremio screen
    stremio = fakes_of(rx).players["stremio"]
    stremio.emit(status="playing", rate=1.0)
    await settle(rx)
    assert rx.now["status"] == "playing" and rx.snapshot(alex)["queue"]["paused_reason"] is None
    stremio.end()
    await settle(rx)
    assert rx.now["media"]["title"] == "Coast by Rail"


async def test_control_checks_capabilities_and_current_item(rx):
    alex, _maya, items = await setup_queue(rx)
    current = rx.now["item_id"]
    body = {"command_id": uuid.uuid4().hex, "action": "seek", "value": 120.0, "item_id": current}
    assert (await rx.control(alex, body))["ok"] is True
    assert (await rx.control(alex, dict(body)))["ok"] is True  # same id: same result, no second seek
    seeks = [c for c in fakes_of(rx).players["vacuumtube"].controls if c[0] == "seek"]
    assert len(seeks) == 1
    with pytest.raises(ApiError) as error:
        await rx.control(alex, {**body, "value": 5.0})
    assert error.value.code == "conflict"
    with pytest.raises(ApiError) as error:
        await rx.control(alex, {**body, "command_id": uuid.uuid4().hex, "item_id": items[0]})
    assert error.value.code == "conflict"  # no seek on something that replaced it
    for action, value, code in (
        ("next", None, "unsupported"),
        ("seek", -3, "invalid_request"),
        ("seek_by", "x", "invalid_request"),
        ("volume_set", 4, "invalid_request"),
    ):
        with pytest.raises(ApiError) as error:
            await rx.control(
                alex, {"command_id": uuid.uuid4().hex, "action": action, "value": value, "item_id": current}
            )
        assert error.value.code == code
    await rx.control(
        alex, {"command_id": uuid.uuid4().hex, "action": "volume_set", "value": 0.5, "item_id": current}
    )
    await rx.control(
        alex, {"command_id": uuid.uuid4().hex, "action": "seek_by", "value": 10, "item_id": current}
    )
    await rx.control(alex, {"command_id": uuid.uuid4().hex, "action": "pause", "item_id": current})
    await settle(rx)
    assert rx.now["status"] == "paused" and rx.now["volume"]["level"] == 0.5
    jules, _ = await guest(rx)
    with pytest.raises(ApiError):
        await rx.control(jules, {"command_id": uuid.uuid4().hex, "action": "play", "item_id": current})


async def test_control_wrong_item_from_player_and_room_volume(rx):
    alex, _ = await pair(rx)
    with pytest.raises(ApiError) as error:
        await rx.control(alex, {"command_id": uuid.uuid4().hex, "action": "play", "item_id": "i-x"})
    assert error.value.code == "not_found"
    await cast(rx, alex, YT)
    await settle(rx)
    vt = fakes_of(rx).players["vacuumtube"]
    vt.current = None  # the player lost the item
    with pytest.raises(ApiError) as error:
        await rx.control(
            alex, {"command_id": uuid.uuid4().hex, "action": "pause", "item_id": rx.now["item_id"]}
        )
    assert error.value.code == "conflict"
    rx.now["volume"] = {"mode": "none"}
    rx.room["connected"] = True
    await rx.control(
        alex, {"command_id": uuid.uuid4().hex, "action": "volume_up", "item_id": rx.now["item_id"]}
    )
    assert fakes_of(rx).room.volumes == [("volume_up", None)]
    with pytest.raises(ApiError) as error:
        await rx.control(
            alex,
            {
                "command_id": uuid.uuid4().hex,
                "action": "volume_set",
                "value": 0.2,
                "item_id": rx.now["item_id"],
            },
        )
    assert error.value.code == "unsupported"


async def test_file_transfer_queue_releases_temporary_copy(rx):
    alex, _ = await pair(rx)
    created = await rx.transfer_create(alex, {"name": "clip.mp4", "size": 10, "mime": "video/mp4"})
    await rx.transfer_write(alex, created["transfer_id"], 0, b"0123456789")
    preview = await rx.resolve(alex, {"input": {"kind": "transfer", "transfer_id": created["transfer_id"]}})
    assert preview["candidates"][0]["media"]["type"] == "file"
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
    direct = fakes_of(rx).players["direct"]
    assert direct.opens[0].local_path is not None
    direct.end()
    await settle(rx)
    assert fakes_of(rx).transfers.released == [created["transfer_id"]]


async def test_publishers_get_redacted_snapshots(rx):
    alex, _ = await pair(rx)
    await cast(rx, alex, YT, private=True)
    await settle(rx)
    import asyncio

    await asyncio.sleep(0.3)
    snaps = fakes_of(rx).publisher.snapshots
    assert snaps and snaps[-1]["now_playing"] == {"private": True}
    assert "Alpine" not in str(snaps[-1]) and alex.id not in str(snaps[-1])
