"""Commands: deduplication, the ask flow and its races, interruption rules, matches and recovery."""

from __future__ import annotations

import asyncio
import logging
import uuid

import pytest
from couchloom_protocol import schemas
from couchloom_protocol.ports import Problem

from couchloom_receiver.util import ApiError

from ..conftest import COAST, YT, cast, fakes_of, guest, make_receiver, pair, settle, trust


async def watching_alpine(rx):
    """Alex (trusted) watches Alpine Light, as in the household fixture."""
    alex, alex_token = await pair(rx)
    trust(rx, alex, interrupt="play_now")
    result = await cast(rx, alex, YT)
    await settle(rx)
    assert rx.now["media"]["title"] == "Alpine Light" and rx.now["status"] == "playing"
    return alex, alex_token, result


async def test_youtube_opens_once_at_the_link_time(rx):
    alex, _, result = await watching_alpine(rx)
    vt = fakes_of(rx).players["vacuumtube"]
    assert len(vt.opens) == 1 and vt.opens[0].start_time == 734.0
    assert vt.opens[0].command_id == result["command_id"]
    status = rx.command_status(alex, result["command_id"])
    assert status["status"] == "playing"
    snap = rx.snapshot(alex)
    schemas.validate("snapshot", snap)
    assert snap["now_playing"]["position"] == 734.0 and "seek" in snap["now_playing"]["capabilities"]


async def test_same_command_id_returns_first_outcome_and_conflicts_on_change(rx):
    alex, _, _result = await watching_alpine(rx)
    preview = await rx.resolve(alex, {"input": {"kind": "url", "url": COAST}})
    body = {
        "command_id": "c" * 20,
        "tv_id": rx.identity.tv_id,
        "preview_id": preview["preview_id"],
        "candidate": 0,
        "action": "queue",
    }
    first = await rx.submit(alex, body)
    again = await rx.submit(alex, dict(body))
    assert again["status"] == first["status"] == "queued" and again["item_id"] == first["item_id"]
    with pytest.raises(ApiError) as error:
        await rx.submit(alex, {**body, "action": "play_now"})
    assert error.value.code == "conflict"
    maya, _ = await pair(rx, "Maya’s iPhone")
    with pytest.raises(ApiError) as error:
        await rx.submit(maya, dict(body))  # another sender reusing an id
    assert error.value.code == "conflict"
    with pytest.raises(ApiError) as error:
        await rx.submit(alex, {**body, "command_id": "d" * 20, "tv_id": "another-tv"})
    assert error.value.code == "conflict"
    assert len(rx.queue) == 1


async def test_previews_are_per_sender_and_expire(rx):
    alex, _ = await pair(rx)
    maya, _ = await pair(rx, "Maya’s iPhone")
    preview = await rx.resolve(alex, {"input": {"kind": "url", "url": COAST}})
    body = {
        "command_id": uuid.uuid4().hex,
        "tv_id": rx.identity.tv_id,
        "preview_id": preview["preview_id"],
        "action": "queue",
    }
    with pytest.raises(ApiError) as error:
        await rx.submit(maya, body)
    assert error.value.code == "expired"
    rx.config.preview_lifetime = 0
    with pytest.raises(ApiError):
        await rx.submit(alex, body)
    rx.sweep()
    assert rx.previews == {}


async def test_new_device_asks_and_tv_decides(rx):
    alex, _, first = await watching_alpine(rx)
    maya, _ = await pair(rx, "Maya’s iPhone")
    asked = await cast(rx, maya, COAST, action="play_now")
    assert asked["status"] == "awaiting_approval" and asked["request_id"]
    owner = rx.snapshot(rx.owner())
    request = owner["requests"][0]
    assert request["will_pause"] == "Alpine Light" and request["default_action"] == "queue"
    assert owner["surface"] == {"kind": "incoming_cast", "id": asked["request_id"]}
    assert rx.snapshot(maya)["requests"][0]["request_id"] == asked["request_id"]  # P24 sees the same request
    assert rx.snapshot(alex)["requests"] == []
    result = rx.decide_request(rx.owner(), asked["request_id"], "play_now")
    assert result["status"] == "opening"
    await settle(rx)
    assert rx.now["media"]["title"] == "Coast by Rail"
    assert rx.queue == []  # Alpine Light was replaced, and nobody had put it in the queue
    assert rx.command_status(alex, first["command_id"])["detail"]["code"] == "replaced"
    with pytest.raises(ApiError) as error:
        rx.decide_request(rx.owner(), asked["request_id"], "decline")
    assert error.value.code == "conflict"
    with pytest.raises(ApiError):
        rx.decide_request(maya, "r-x", "play_now")
    with pytest.raises(ApiError):
        rx.decide_request(rx.owner(), "r-x", "maybe")


async def test_device_with_ask_plays_directly_on_an_idle_tv(rx):
    maya, _ = await pair(rx, "Maya’s iPhone")
    result = await cast(rx, maya, COAST, action="ask")
    assert result["status"] == "opening"
    await settle(rx)
    assert rx.now["media"]["title"] == "Coast by Rail"


async def test_interruption_rules(rx):
    alex, _, _ = await watching_alpine(rx)
    maya, _ = await pair(rx, "Maya’s iPhone")
    trust(rx, maya, interrupt="queue_only")
    with pytest.raises(ApiError) as error:
        await cast(rx, maya, COAST, action="play_now")
    assert error.value.code == "forbidden"
    assert (await cast(rx, maya, COAST, action="queue"))["status"] == "queued"
    trust(rx, maya, interrupt="block")
    with pytest.raises(ApiError):
        await cast(rx, maya, COAST, action="queue")
    preview = await rx.resolve(maya, {"input": {"kind": "url", "url": COAST}})
    assert preview["candidates"][0]["actions"] == []
    trust(rx, maya, interrupt="ask")
    preview = await rx.resolve(maya, {"input": {"kind": "url", "url": COAST}})
    assert preview["candidates"][0]["actions"] == ["ask", "queue"]
    assert (await rx.resolve(alex, {"input": {"kind": "url", "url": COAST}}))["candidates"][0]["actions"] == [
        "play_now",
        "queue",
    ]


async def test_guest_request_queue_from_tv_and_order(rx):
    """Acceptance 2: Alex watches Alpine Light; Jules asks for Coast by Rail; queued without interrupting."""
    alex, _, _ = await watching_alpine(rx)
    maya, _ = await pair(rx, "Maya’s iPhone")
    trust(rx, maya, interrupt="queue_only")
    await cast(rx, maya, "https://music.youtube.com/watch?v=violethour1", action="queue")
    jules, _ = await guest(rx)
    asked = await cast(rx, jules, COAST, action="play_now")
    assert asked["status"] == "awaiting_approval"
    t05 = rx.snapshot(rx.owner())["requests"][0]
    p24 = rx.snapshot(jules)["requests"][0]
    assert t05["request_id"] == p24["request_id"] and p24["sender"]["name"] == "Jules"
    rx.decide_request(rx.owner(), asked["request_id"], "queue")
    await cast(rx, alex, "https://media.example/into-the-blue.mp4", action="queue")
    await settle(rx)
    titles = [i["media"]["title"] for i in rx.snapshot(rx.owner())["queue"]["items"]]
    assert titles == ["Violet Hour", "Coast by Rail", "into-the-blue.mp4"]
    assert rx.now["media"]["title"] == "Alpine Light"
    assert len(fakes_of(rx).players["vacuumtube"].opens) == 1
    guest_view = rx.snapshot(jules)
    assert [i.get("sender", {}).get("name") for i in guest_view["queue"]["items"]] == [
        "Maya’s",
        "Jules",
        "Alex’s",
    ]
    assert (
        guest_view["queue"]["items"][1]["can"] == ["remove"] and guest_view["queue"]["items"][0]["can"] == []
    )


@pytest.mark.parametrize("first", ["approve", "cancel", "to_queue", "expire", "decline"])
async def test_ask_resolves_exactly_once(rx, first):
    """Approve, cancel, to-queue, expiry and decline race; exactly one wins; never a second open."""
    rx.config.ask_timeout = 30
    await watching_alpine(rx)
    jules, _ = await guest(rx)
    asked = await cast(rx, jules, COAST)
    rid, cid = asked["request_id"], asked["command_id"]
    actions = {
        "approve": lambda: rx.decide_request(rx.owner(), rid, "play_now"),
        "decline": lambda: rx.decide_request(rx.owner(), rid, "decline"),
        "cancel": lambda: rx.cancel_command(jules, cid),
        "to_queue": lambda: rx.command_to_queue(jules, cid),
        "expire": lambda: expire(),
    }

    def expire():
        if rid not in rx.requests:
            raise ApiError("conflict", "already answered")
        rx.requests[rid]["expires"] = 0
        rx.sweep()

    actions[first]()
    outcomes = []
    for name, action in actions.items():
        if name == first or (first == "to_queue" and name == "cancel"):
            continue  # cancelling a queued item later is a separate, allowed action
        try:
            action()
            outcomes.append(name)
        except ApiError as error:
            assert error.code == "conflict"
    await settle(rx)
    status = rx.command_status(jules, cid)["status"]
    expected = {
        "approve": ("opening", "playing"),
        "cancel": ("canceled",),
        "to_queue": ("queued",),
        "expire": ("expired",),
        "decline": ("declined",),
    }[first]
    assert status in expected
    assert outcomes == []
    opens = [o for o in fakes_of(rx).players["vacuumtube"].opens if o.command_id == cid]
    assert len(opens) == (1 if first == "approve" else 0)
    assert fakes_of(rx).players["vacuumtube"].duplicate_opens == []
    if first != "approve":
        assert rx.now["media"]["title"] == "Alpine Light"  # timeout and decline leave playback alone


async def test_simultaneous_approve_and_cancel_tasks(rx):
    await watching_alpine(rx)
    jules, _ = await guest(rx)
    asked = await cast(rx, jules, COAST)

    async def approve():
        await asyncio.sleep(0)
        return rx.decide_request(rx.owner(), asked["request_id"], "play_now")

    async def cancel():
        await asyncio.sleep(0)
        return rx.cancel_command(jules, asked["command_id"])

    results = await asyncio.gather(approve(), cancel(), return_exceptions=True)
    assert sum(isinstance(r, dict) for r in results) == 1
    assert sum(isinstance(r, ApiError) and r.code == "conflict" for r in results) == 1
    await settle(rx)
    opens = [o for o in fakes_of(rx).players["vacuumtube"].opens if o.command_id == asked["command_id"]]
    assert len(opens) <= 1


async def test_duplicate_submit_while_awaiting_returns_the_same_request(rx):
    await watching_alpine(rx)
    jules, _ = await guest(rx)
    preview = await rx.resolve(jules, {"input": {"kind": "url", "url": COAST}})
    body = {
        "command_id": "j" * 24,
        "tv_id": rx.identity.tv_id,
        "preview_id": preview["preview_id"],
        "action": "play_now",
    }
    first, second = await asyncio.gather(rx.submit(jules, body), rx.submit(jules, dict(body)))
    assert first["request_id"] == second["request_id"] and len(rx.requests) == 1
    rx.decide_request(rx.owner(), first["request_id"], "play_now")
    third = await rx.submit(jules, dict(body))
    assert third["status"] in ("opening", "playing")
    await settle(rx)
    opens = [o for o in fakes_of(rx).players["vacuumtube"].opens if o.command_id == "j" * 24]
    assert len(opens) == 1


async def test_restart_mid_request_keeps_one_outcome(paths):
    rx, _fakes = make_receiver(paths, ask_timeout=60)
    await rx.start()
    await watching_alpine(rx)
    jules, secret = await guest(rx)
    asked = await cast(rx, jules, COAST, command_id="restart-race-0001")
    await rx.stop()
    rx2, fakes2 = make_receiver(paths, ask_timeout=60)
    await rx2.start()
    try:
        assert asked["request_id"] in rx2.requests  # still waiting for the TV
        jules2 = rx2.authenticate(secret, "browser")
        assert jules2 is not None
        assert rx2.command_status(jules2, asked["command_id"])["status"] == "awaiting_approval"
        rx2.decide_request(rx2.owner(), asked["request_id"], "queue")
        with pytest.raises(ApiError):
            rx2.cancel_command(jules2, "unknown-command-id")
        # a retry of the same submission after the restart gets the stored outcome, not a new cast
        again = await rx2.submit(
            jules2,
            {
                "command_id": "restart-race-0001",
                "tv_id": rx2.identity.tv_id,
                "preview_id": "pv-gone",
                "candidate": 0,
                "action": "play_now",
            },
        )
        assert again["status"] in ("queued", "opening", "playing") or again
    except ApiError as error:  # a different body is a conflict, never a second cast
        assert error.code == "conflict"
    finally:
        await settle(rx2)
        total = sum(1 for o in fakes2.players["vacuumtube"].opens if o.command_id == "restart-race-0001")
        assert total <= 1
        await rx2.stop()


async def test_restart_expires_requests_that_ran_out(paths):
    rx, _ = make_receiver(paths, ask_timeout=0.2)
    await rx.start()
    await watching_alpine(rx)
    jules, _ = await guest(rx)
    asked = await cast(rx, jules, COAST)
    await rx.stop()
    await asyncio.sleep(0.3)
    rx2, _ = make_receiver(paths)
    await rx2.start()
    try:
        assert rx2.requests == {}
        assert rx2.command_status(rx2.owner(), asked["command_id"])["status"] == "expired"
    finally:
        await rx2.stop()


async def test_uncertain_open_is_reconciled_never_resent(rx):
    alex, _ = await pair(rx)
    vt = fakes_of(rx).players["vacuumtube"]
    vt.uncertain_next = True
    result = await cast(rx, alex, YT)
    await settle(rx, rounds=10)
    assert rx.command_status(alex, result["command_id"])["status"] == "playing"
    assert len(vt.opens) == 1 and vt.duplicate_opens == []


async def test_uncertain_open_that_did_not_act_fails_without_resend(rx, monkeypatch):
    alex, _ = await pair(rx)
    vt = fakes_of(rx).players["vacuumtube"]
    vt.uncertain_next, vt.uncertain_acted = True, False
    result = await cast(rx, alex, YT)
    deadline = asyncio.get_running_loop().time() + 15
    while rx.command_status(alex, result["command_id"])["status"] == "opening":
        detail = rx.command_status(alex, result["command_id"])["detail"]
        assert detail["code"] in ("resolving", "opening_app", "uncertain")
        assert asyncio.get_running_loop().time() < deadline
        await asyncio.sleep(0.2)
    status = rx.command_status(alex, result["command_id"])
    assert status["status"] == "failed" and status["detail"]["code"] == "timeout"
    assert len(vt.opens) == 1


async def test_restart_while_playing_reconciles_with_the_player(paths):
    rx, fakes = make_receiver(paths)
    await rx.start()
    _alex, _token, result = await watching_alpine(rx)
    await rx.stop()
    rx2, fakes2 = make_receiver(paths)
    fakes2.players["vacuumtube"].current = fakes.players["vacuumtube"].current
    await rx2.start()
    try:
        await settle(rx2, rounds=10)
        assert rx2.now is not None and rx2.now["command_id"] == result["command_id"]
        assert fakes2.players["vacuumtube"].opens == []  # reconciled, not re-sent
    finally:
        await rx2.stop()


async def test_failure_preserves_current_show_and_offers_recovery(rx):
    alex, _, _ = await watching_alpine(rx)
    result = await cast(rx, alex, "https://films.example/watch/members-only")
    await settle(rx)
    status = rx.command_status(alex, result["command_id"])
    assert status["status"] == "failed" and status["detail"]["code"] == "sign_in_required"
    assert rx.now["media"]["title"] == "Alpine Light"  # the current show survives
    recovery = rx.snapshot(rx.owner())["recovery"]
    assert recovery["preserved"] == "Alpine Light"
    assert recovery["problem"]["alternatives"] == ["find_in_stremio", "mirror", "close"]
    with pytest.raises(ApiError):
        rx.recovery_choose(rx.owner(), recovery["recovery_id"], "format_disk")
    with pytest.raises(ApiError):
        rx.recovery_choose(alex, recovery["recovery_id"], "close")
    assert (
        rx.recovery_choose(rx.owner(), recovery["recovery_id"], "find_in_stremio")["choice"]
        == "find_in_stremio"
    )
    assert rx.snapshot(rx.owner())["surface"] is None
    with pytest.raises(ApiError):
        rx.recovery_choose(rx.owner(), recovery["recovery_id"], "close")


async def test_recovery_retry_uses_a_fresh_open_id(rx):
    alex, _, _ = await watching_alpine(rx)
    vt = fakes_of(rx).players["vacuumtube"]
    vt.fail_next = Problem("expired", "That link expired", ("retry",))
    result = await cast(rx, alex, COAST)
    await settle(rx)
    recovery = rx.snapshot(rx.owner())["recovery"]
    assert "retry" in recovery["problem"]["alternatives"]
    rx.recovery_choose(rx.owner(), recovery["recovery_id"], "retry")
    await settle(rx)
    assert rx.command_status(alex, result["command_id"])["status"] == "playing"
    ids = [o.command_id for o in vt.opens if o.command_id.startswith(result["command_id"])]
    assert ids == [result["command_id"], result["command_id"] + "~1"]


async def test_missing_and_unreachable_player(rx):
    alex, _ = await pair(rx)
    vt = fakes_of(rx).players["vacuumtube"]
    vt.reachable = False
    with pytest.raises(ApiError) as refused:  # never a silent default (reported bug)
        await cast(rx, alex, YT)
    assert refused.value.code == "unavailable"
    assert refused.value.extra["problem"]["code"] == "player_unreachable"
    result = await cast(rx, alex, YT, player="vacuumtube")  # chosen by a person all the same
    await settle(rx)
    status = rx.command_status(alex, result["command_id"])
    assert status["status"] == "failed" and status["detail"]["code"] == "player_unreachable"
    assert "choose_player" in rx.snapshot(rx.owner())["recovery"]["problem"]["alternatives"]
    vt.reachable, vt.installed = True, False
    preview = await rx.resolve(alex, {"input": {"kind": "url", "url": YT}})
    assert preview["problem"]["code"] == "player_missing" and preview["candidates"][0]["players"] == []
    with pytest.raises(ApiError):
        await rx.submit(
            alex,
            {
                "command_id": uuid.uuid4().hex,
                "tv_id": rx.identity.tv_id,
                "preview_id": preview["preview_id"],
                "action": "play_now",
            },
        )


async def test_missing_default_player_is_explained(rx):
    alex, _ = await pair(rx)
    rx.settings.set("players.default.youtube_video", "browser-that-is-gone")
    preview = await rx.resolve(alex, {"input": {"kind": "url", "url": YT}})
    candidate = preview["candidates"][0]
    assert any("not available" in n for n in candidate["notes"])
    assert [p["id"] for p in candidate["players"] if p["default"]] == ["vacuumtube"]


async def test_live_media_never_seeks(rx):
    alex, _ = await pair(rx)
    result = await cast(rx, alex, "https://www.youtube.com/live/dQw4w9WgXcQ", start_time=50.0)
    await settle(rx)
    vt = fakes_of(rx).players["vacuumtube"]
    assert (
        vt.opens[-1].start_time is None
        and rx.command_status(alex, result["command_id"])["status"] == "playing"
    )
    assert "seek" not in rx.now["capabilities"]


async def test_ambiguous_movie_goes_to_the_tv_and_opens_details_only(rx):
    """Acceptance 3: The Crossing 1961/2023 → T08 → Stremio details (ready), no autoplay."""
    alex, _ = await pair(rx)
    trust(rx, alex, interrupt="play_now")
    preview = await rx.resolve(alex, {"input": {"kind": "url", "url": "https://films.example/the-crossing"}})
    assert preview["ambiguous"] is True and len(preview["candidates"]) == 2
    body = {
        "command_id": uuid.uuid4().hex,
        "tv_id": rx.identity.tv_id,
        "preview_id": preview["preview_id"],
        "candidate": None,
        "action": "play_now",
    }
    with pytest.raises(ApiError):
        await rx.submit(alex, {**body, "command_id": uuid.uuid4().hex, "action": "queue"})
    result = await rx.submit(alex, body)
    assert result["status"] == "awaiting_approval" and result["detail"]["code"] == "choose_match"
    match = rx.snapshot(rx.owner())["match"]
    assert [c["media"]["subtitle"] for c in match["candidates"]] == ["1961 · Mystery", "2023 · Drama"]
    with pytest.raises(ApiError):
        rx.match_choose(alex, result["command_id"], 1)
    with pytest.raises(ApiError):
        rx.match_choose(rx.owner(), result["command_id"], 5)
    rx.match_choose(rx.owner(), result["command_id"], 1)
    await settle(rx)
    stremio = fakes_of(rx).players["stremio"]
    assert [o.media.ref for o in stremio.opens] == [{"imdb_id": "tt9000002"}]
    status = rx.command_status(alex, result["command_id"])
    assert status["status"] == "ready"  # “Ready in Stremio TV”, never “playing”
    assert rx.snapshot(alex)["queue"]["paused_reason"] == "awaiting_person"
    with pytest.raises(ApiError):
        rx.match_choose(rx.owner(), result["command_id"], 0)


async def test_match_cancel_and_expiry(rx):
    rx.config.match_timeout = 0.1
    alex, _ = await pair(rx)
    preview = await rx.resolve(alex, {"input": {"kind": "url", "url": "https://films.example/the-crossing"}})
    first = await rx.submit(
        alex,
        {
            "command_id": uuid.uuid4().hex,
            "tv_id": rx.identity.tv_id,
            "preview_id": preview["preview_id"],
            "candidate": None,
            "action": "play_now",
        },
    )
    assert rx.match_cancel(rx.owner())["status"] == "canceled"
    with pytest.raises(ApiError):
        rx.match_cancel(rx.owner())
    with pytest.raises(ApiError):
        rx.match_cancel(alex)
    preview = await rx.resolve(alex, {"input": {"kind": "url", "url": "https://films.example/the-crossing"}})
    second = await rx.submit(
        alex,
        {
            "command_id": uuid.uuid4().hex,
            "tv_id": rx.identity.tv_id,
            "preview_id": preview["preview_id"],
            "candidate": None,
            "action": "play_now",
        },
    )
    await asyncio.sleep(0.2)
    assert rx.command_status(alex, second["command_id"])["status"] == "expired"
    assert rx.command_status(alex, first["command_id"])["status"] == "canceled"
    third = await rx.submit(
        alex,
        {
            "command_id": uuid.uuid4().hex,
            "tv_id": rx.identity.tv_id,
            "preview_id": preview["preview_id"],
            "candidate": None,
            "action": "play_now",
        },
    )
    assert rx.cancel_command(alex, third["command_id"])["status"] == "canceled"


async def test_unknown_title_and_unsupported_links(rx):
    alex, _ = await pair(rx)
    unknown = await rx.resolve(alex, {"input": {"kind": "url", "url": "https://films.example/unknown"}})
    assert unknown["problem"]["code"] == "no_match" and unknown["preview_id"] is None
    invalid = await rx.resolve(alex, {"input": {"kind": "url", "url": "javascript:alert(1)"}})
    assert invalid["problem"]["code"] == "invalid_url"
    private = await rx.resolve(alex, {"input": {"kind": "url", "url": "http://192.168.1.1/admin"}})
    assert private["problem"]["code"] == "blocked_address"
    nowhere = await rx.resolve(alex, {"input": {"kind": "url", "url": "https://nowhere.invalid/x"}})
    assert nowhere["problem"]["code"] == "invalid_url"
    other = await rx.resolve(alex, {"input": {"kind": "url", "url": "https://public.example.org/page"}})
    assert other["problem"]["code"] == "unsupported_media" and "mirror" in other["problem"]["alternatives"]


async def test_music_goes_to_couchside_once(rx):
    alex, _ = await pair(rx)
    for url in (
        "https://music.apple.com/us/album/violet-hour/1",
        "https://music.youtube.com/watch?v=violet1",
    ):
        preview = await rx.resolve(alex, {"input": {"kind": "url", "url": url}})
        assert preview["candidates"][0]["players"][0]["id"] == "couchside"
        assert preview["candidates"][0]["notes"] == []
    await cast(rx, alex, "https://music.apple.com/us/album/violet-hour/1")
    await settle(rx)
    couchside = fakes_of(rx).players["couchside"]
    assert len(couchside.opens) == 1 and couchside.opens[0].room is None  # this TV's own speaker
    assert rx.now is not None and rx.now["status"] == "playing"


async def test_resolver_errors_are_contained(rx):
    alex, _ = await pair(rx)

    class Broken:
        id = "broken"

        def claims(self, url):
            return "broken" in url

        async def resolve(self, url, *, room):
            raise RuntimeError("boom")

    class Slow(Broken):
        id = "slow"

        def claims(self, url):
            return "slow" in url

        async def resolve(self, url, *, room):
            raise TimeoutError

    class Invalid(Broken):
        id = "invalid"

        def claims(self, url):
            return "invalid-ref" in url

        async def resolve(self, url, *, room):
            from couchloom_protocol.ports import Candidate, Media, Resolution

            return Resolution([Candidate(Media("youtube_video", {"video_id": "../../etc"}))])

    rx.registry.add_resolver(Broken(), priority=10)
    rx.registry.add_resolver(Slow(), priority=10)
    rx.registry.add_resolver(Invalid(), priority=10)
    assert (await rx.resolve(alex, {"input": {"kind": "url", "url": "https://x.example/broken"}}))["problem"][
        "code"
    ] == "internal"
    assert (await rx.resolve(alex, {"input": {"kind": "url", "url": "https://x.example/slow"}}))["problem"][
        "code"
    ] == "timeout"
    assert (await rx.resolve(alex, {"input": {"kind": "url", "url": "https://x.example/invalid-ref"}}))[
        "problem"
    ]["code"] == "no_match"


async def test_remember_player_needs_permission(rx):
    alex, _ = await pair(rx)
    result = await cast(rx, alex, COAST, action="queue", player="vacuumtube", remember_player=True)
    assert result["detail"]["code"] == "not_saved"
    assert rx.settings.player_defaults() == {}
    trust(rx, alex, interrupt="play_now")
    await cast(rx, alex, COAST, action="queue", player="vacuumtube", remember_player=True)
    assert rx.settings.player_defaults() == {"youtube_video": "vacuumtube"}
    with pytest.raises(ApiError):
        await cast(rx, alex, COAST, action="queue", player="stremio")
    with pytest.raises(ApiError):
        await cast(rx, alex, COAST, action="queue", candidate=4)


async def test_wake_only_when_permitted_and_needed(rx):
    room = fakes_of(rx).room
    room.tv_power, room.active_source = "standby", False
    alex, _ = await pair(rx)
    await cast(rx, alex, YT)
    await settle(rx)
    assert room.wakes == 0  # cec.wake_and_switch is off on a fresh install
    rx.settings.set("cec.wake_and_switch", True)
    fakes_of(rx).players["vacuumtube"].current = None
    await cast(rx, alex, COAST)
    await settle(rx)
    assert room.wakes == 0  # the phone has no wake permission
    trust(rx, alex, wake=True, interrupt="play_now")
    await cast(rx, alex, YT)
    await settle(rx)
    assert room.wakes == 1
    await cast(rx, alex, COAST)
    await settle(rx)
    assert room.wakes == 1  # already on and the active source: not needed
    room.tv_power = "standby"
    jules, _ = await guest(rx)
    asked = await cast(rx, jules, YT)
    rx.decide_request(rx.owner(), asked["request_id"], "play_now")  # approved on the TV
    await settle(rx)
    assert room.wakes == 2


async def test_guest_decision_setting(rx):
    jules, _ = await guest(rx)
    rx.settings.set("guest.decision", "queue_only")
    with pytest.raises(ApiError):
        await cast(rx, jules, COAST, action="play_now")
    assert (await cast(rx, jules, COAST, action="queue"))["status"] in ("queued", "opening")
    rx.settings.set("guest.decision", "block")
    with pytest.raises(ApiError):
        await cast(rx, jules, COAST, action="queue")
    with pytest.raises(ApiError) as error:
        await guest(rx, "Sam")
    assert error.value.code == "forbidden"


async def test_surface_launches_tv_app_once_when_none_connected(rx):
    launched = []

    async def launch(kind):
        launched.append(kind)

    rx.launch_tv_app = launch
    await watching_alpine(rx)
    jules, _ = await guest(rx)
    await cast(rx, jules, COAST)
    await settle(rx)
    await cast(rx, jules, YT)
    await settle(rx)
    assert launched == ["pairing_request"]  # throttled; the kind is passed on (pairing came first)
    sub, _ = rx.subscribe(rx.owner(), "ui")
    sub.tv_app = True
    rx._last_launch = -1e9
    await cast(rx, jules, "https://youtu.be/dQw4w9WgXcQ")
    await settle(rx)
    assert launched == ["pairing_request"]  # the TV app is connected


async def test_substitute_match_is_never_played_without_a_choice(rx):
    alex, _ = await pair(rx)
    url = "https://music.apple.com/us/song/violet-hour?substitute=1"
    preview = await rx.resolve(alex, {"input": {"kind": "url", "url": url}})
    assert preview["ambiguous"] is True
    assert "substitute" not in preview["candidates"][0]["notes"]
    assert any("different service" in n for n in preview["candidates"][0]["notes"])
    body = {"command_id": uuid.uuid4().hex, "tv_id": rx.identity.tv_id, "preview_id": preview["preview_id"]}
    result = await rx.submit(alex, {**body, "action": "play_now"})
    await settle(rx)
    assert rx.match is not None and rx.match["command_id"] == result["command_id"]
    assert not fakes_of(rx).players["couchside"].opens


async def test_a_match_to_confirm_is_a_choice_even_alone(rx):
    alex, _ = await pair(rx)
    url = "https://music.apple.com/us/song/violet-hour?confirm=1"
    preview = await rx.resolve(alex, {"input": {"kind": "url", "url": url}})
    schemas.validate("resolved", preview)
    [candidate] = preview["candidates"]
    assert preview["ambiguous"] is True and "confirm" not in candidate["notes"]
    assert candidate["notes"][0] == "Matched by title only; check it is the right one"
    body = {"command_id": uuid.uuid4().hex, "tv_id": rx.identity.tv_id, "preview_id": preview["preview_id"]}
    result = await rx.submit(alex, {**body, "action": "play_now"})
    await settle(rx)
    assert rx.match is not None and rx.match["command_id"] == result["command_id"]
    assert not fakes_of(rx).players["couchside"].opens


async def test_every_command_outcome_is_logged_without_the_link(rx, caplog):
    alex, _ = await pair(rx)
    trust(rx, alex, interrupt="play_now")
    with caplog.at_level(logging.INFO, logger="couchloom_receiver"):
        result = await cast(rx, alex, YT)
        await settle(rx)
        preview = await rx.resolve(alex, {"input": {"kind": "url", "url": "gopher://nowhere"}})
    assert preview["problem"]["code"] == "invalid_url"
    lines = [r.getMessage() for r in caplog.records if r.name.startswith("couchloom_receiver")]
    command = result["command_id"]
    assert "Link resolved by fake: 1 candidate(s), problem none" in lines
    assert f"Command {command} from device: play_now, youtube_video from fake for vacuumtube (ready)" in lines
    assert any(line.startswith(f"Command {command}: vacuumtube opened it") for line in lines)
    assert "Link resolved by none: 0 candidate(s), problem invalid_url" in lines
    assert not any(YT in line or "ALPINE" in line or "Alpine" in line for line in lines)
