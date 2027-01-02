"""Opening, reconciling, the queue's advance, controls, the remote and the room, at their edges."""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import replace
from datetime import timedelta

import pytest
from couchloom_protocol import schemas
from couchloom_protocol.ports import Candidate, ControlResult, Media, PlayerInfo, Problem, Resolution

import couchloom_receiver.core as core_module
from couchloom_receiver.util import ApiError, parse_iso

from ..conftest import COAST, YT, cast, fakes_of, guest, pair, settle, trust
from .test_airplay import air, song, tv  # noqa: F401 - the fixture

CLIP = "https://media.example/clips/harbour.mp4"


async def until(condition, rounds: int = 2000) -> None:
    """Let the loop run until ``condition()`` holds (no wall-clock waiting)."""
    for _ in range(rounds):
        if condition():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition never held")


async def trusted(rx, name="Alex’s Pixel"):
    alex, _ = await pair(rx, name)
    return trust(rx, alex, interrupt="play_now", wake=True, remote=True)


def control_body(rx, action, value=None):
    body = {"command_id": uuid.uuid4().hex, "item_id": rx.now["item_id"], "action": action}
    if value is not None:
        body["value"] = value
    return body


async def test_waking_the_tv_may_fail_without_stopping_the_cast(rx, caplog):
    await rx.settings_set("cec.wake_and_switch", True)
    room = fakes_of(rx).room
    room.tv_power, room.cec_connected = "standby", False
    alex = await trusted(rx)
    with caplog.at_level(logging.WARNING, logger="couchloom_receiver.core"):
        await cast(rx, alex, YT)
        await settle(rx)
        assert rx.now["media"]["title"] == "Alpine Light"
        assert "Waking the TV failed: player_unreachable" in caplog.text

        async def state():
            raise TimeoutError

        room.state = state
        await cast(rx, alex, COAST)
        await settle(rx)
    assert rx.now["media"]["title"] == "Coast by Rail"
    assert "Waking the TV failed: TimeoutError" in caplog.text


async def test_a_position_that_only_moves_on_is_told_to_nobody(rx):
    """mpv says where it is for every picture of a film. Clients work that out (CONTRACT section 6)."""
    alex = await trusted(rx)
    await cast(rx, alex, CLIP)
    await settle(rx)
    player = fakes_of(rx).players["direct"]
    sub, _ = rx.subscribe(alex, "ws")
    begun = player.emit(position=10.0, duration=3600.0)
    await settle(rx)

    def told() -> list:
        found = [sub.queue.get_nowait() for _ in range(sub.queue.qsize())]
        return [m["data"] for m in found if m.get("event") == "now_playing"]

    def says(after: float, **changes):
        player.current = replace(
            begun, position=10.0 + after, position_at=begun.position_at + timedelta(seconds=after)
        )
        player.current = replace(player.current, **changes)
        player._notify()

    assert len(told()) == 1
    for picture in range(1, 300):
        says(picture / 30)
    await settle(rx)
    assert told() == [] and rx.now["position"] == 10.0  # as it was told, with its own time
    for picture in range(1, 30):  # a live stream grows with every picture
        says(10 + picture / 30, duration=begun.duration + picture / 30)
    await settle(rx)
    assert told() == []
    says(11, duration=begun.duration + 1.5)
    await settle(rx)
    assert [now["duration"] for now in told()] == [begun.duration + 1.5]
    begun = replace(begun, duration=begun.duration + 1.5)
    says(10, volume=replace(begun.volume, muted=True))
    await settle(rx)
    assert [now["volume"]["muted"] for now in told()] == [True]
    says(11, volume=replace(begun.volume, muted=True), position=300.0)  # somebody moved it
    await settle(rx)
    assert [now["position"] for now in told()] == [300.0]
    says(12, volume=replace(begun.volume, muted=True), position=301.0, status="paused")
    await settle(rx)
    assert [(now["status"], now["position"]) for now in told()] == [("paused", 301.0)]
    says(60, volume=replace(begun.volume, muted=True), position=301.0, status="paused")
    await settle(rx)
    assert told() == []
    says(61, volume=replace(begun.volume, muted=True), position=None, status="paused")
    await settle(rx)
    assert [now["position"] for now in told()] == [None]


async def test_a_client_is_never_more_than_a_second_off(rx):
    """What is sent has to say when the position was there as exactly as the receiver compares it."""
    alex = await trusted(rx)
    await cast(rx, alex, CLIP)
    await settle(rx)
    player = fakes_of(rx).players["direct"]
    begun = player.emit(position=10.0, duration=3600.0)
    at = begun.position_at.replace(microsecond=955_000)
    player.current = replace(begun, position_at=at, volume=replace(begun.volume, muted=True))
    player._notify()
    await settle(rx)
    now = rx.snapshot(alex)["now_playing"]
    assert now["volume"]["muted"] is True and now["position_at"].endswith(".955Z")
    schemas.validate("snapshot", rx.snapshot(alex))
    for late in (0.6, 1.4):  # the film stood still for a moment: more than a second is told
        seen = at + timedelta(seconds=10)
        player.current = replace(player.current, position=20.0 - late, position_at=seen)
        player._notify()
        await settle(rx)
        now = rx.snapshot(alex)["now_playing"]
        counted = now["position"] + seen.timestamp() - parse_iso(now["position_at"])
        assert abs(counted - (20.0 - late)) <= 1.0


async def test_an_item_is_never_opened_twice(rx):
    alex = await trusted(rx)
    await cast(rx, alex, YT)
    await settle(rx)
    assert await rx._play(rx.now, approved=True) is False  # a second open of the same command
    assert len(fakes_of(rx).players["vacuumtube"].opens) == 1


async def test_an_app_removed_after_the_preview_offers_another_player(rx):
    alex = await trusted(rx)
    preview = await rx.resolve(alex, {"input": {"kind": "url", "url": YT}})
    fakes_of(rx).players["vacuumtube"].installed = False
    body = {
        "command_id": uuid.uuid4().hex,
        "tv_id": rx.identity.tv_id,
        "preview_id": preview["preview_id"],
        "action": "play_now",
    }
    result = await rx.submit(alex, body)
    await settle(rx)
    status = rx.command_status(alex, result["command_id"])
    assert status["status"] == "failed" and status["detail"]["code"] == "player_missing"
    assert "choose_player" in rx.recovery["problem"]["alternatives"]


@pytest.mark.parametrize("error", [TimeoutError(), RuntimeError("socket closed")])
async def test_an_open_that_raises_is_uncertain_and_never_resent(rx, monkeypatch, error):
    monkeypatch.setattr(core_module, "RECONCILE_DELAYS", (0.0,))
    player = fakes_of(rx).players["vacuumtube"]
    calls = []

    async def open_(request):
        calls.append(request.command_id)
        raise error

    player.open = open_
    alex = await trusted(rx)
    result = await cast(rx, alex, YT)
    await settle(rx)
    status = rx.command_status(alex, result["command_id"])
    assert status["status"] == "failed" and status["detail"]["code"] == "timeout"
    assert calls == [result["command_id"]] and rx.now is None


async def test_a_player_that_stops_answering_between_checks_pauses_the_queue(rx):
    alex = await trusted(rx)
    await cast(rx, alex, YT)
    await settle(rx)
    queued = await cast(rx, alex, CLIP, action="queue")
    direct = fakes_of(rx).players["direct"]
    answers = []

    async def info():
        answers.append(1)
        return PlayerInfo("direct", "Video player", True, len(answers) == 1, ("file", "stream", "webpage"))

    direct.info = info
    fakes_of(rx).players["vacuumtube"].end()
    await settle(rx)
    assert len(answers) == 2 and direct.opens == []
    assert rx.queue[0]["command_id"] == queued["command_id"] and rx.queue[0]["status"] == "queued"
    assert rx.snapshot(alex)["queue"]["paused_reason"] == "player_unavailable"
    assert rx.command_status(alex, queued["command_id"])["detail"]["code"] == "player_unreachable"
    assert rx.recovery is None  # the queue waits; nothing is put in front of the room


async def test_an_interrupted_item_without_a_position_starts_over(tv):  # noqa: F811
    alex = await trusted(tv)
    first = await cast(tv, alex, COAST)
    await settle(tv)
    fakes_of(tv).players["vacuumtube"].emit(position=None)
    await settle(tv)
    air(tv).say(session=song())
    await settle(tv)
    assert tv.now["player"]["id"] == "airplay"
    assert tv.queue[0]["command_id"] == first["command_id"] and tv.queue[0]["start_time"] is None


async def uncertain_open(rx):
    alex = await trusted(rx)
    player = fakes_of(rx).players["vacuumtube"]
    player.uncertain_next, player.uncertain_acted = True, False
    result = await cast(rx, alex, YT)
    await until(lambda: rx.uncertain)
    await asyncio.sleep(0)  # the reconcile task has started and waits for its first look
    item = next(iter(rx.uncertain.values()))
    return alex, player, result, item


async def test_a_confirmation_that_arrives_between_looks_ends_the_reconcile(rx, monkeypatch):
    monkeypatch.setattr(core_module, "RECONCILE_DELAYS", (0.5, 0.5))
    alex, player, result, item = await uncertain_open(rx)
    player.emit(status="playing", item_key=item["item_key"])  # the app confirms on its own
    player.emit(item_key="another-video")  # and moves on before the receiver looks
    await settle(rx)
    await rx.idle()
    assert rx.command_status(alex, result["command_id"])["status"] == "playing"
    assert len(player.opens) == 1 and rx.uncertain == {}


async def test_a_confirmation_during_the_last_look_wins(rx, monkeypatch):
    monkeypatch.setattr(core_module, "RECONCILE_DELAYS", (0.5,))
    alex, player, result, item = await uncertain_open(rx)
    fakes_of(rx).players["direct"].reachable = False
    queued = await cast(rx, rx.owner(), CLIP, action="queue")
    await until(lambda: rx.paused_reason == "player_unavailable")
    player.emit(status="playing", item_key=item["item_key"])
    await until(lambda: rx.now is not None)
    assert rx.paused_reason is None  # the playing app answered: the queue is no longer stuck
    player.emit(item_key="another-video")
    await rx.idle()
    assert rx.command_status(alex, result["command_id"])["status"] == "playing"
    assert rx.command_status(rx.owner(), queued["command_id"])["status"] == "queued"


async def test_player_problems_and_unknown_states(rx):
    alex = await trusted(rx)
    await cast(rx, alex, YT)
    await settle(rx)
    player = fakes_of(rx).players["vacuumtube"]
    player.emit(problem=Problem("drm", "This video is protected"))
    await settle(rx)
    assert rx.now["detail"]["code"] == "drm"
    player.emit(status="buffering")
    await settle(rx)
    assert rx.now["status"] == "playing"


async def test_two_queue_decisions_in_one_moment_open_one_item(rx):
    fakes_of(rx).players["vacuumtube"].open_delay = 0.01  # the first open is still running
    jules, _ = await guest(rx, "Jules")
    sam, _ = await guest(rx, "Sam")
    first = await cast(rx, jules, YT)
    second = await cast(rx, sam, COAST)
    rx.decide_request(rx.owner(), first["request_id"], "queue")
    rx.decide_request(rx.owner(), second["request_id"], "queue")
    await settle(rx)
    opens = fakes_of(rx).players["vacuumtube"].opens
    assert [o.command_id for o in opens] == [first["command_id"]]
    assert [i["command_id"] for i in rx.queue] == [second["command_id"]]


async def test_the_queue_stops_when_its_only_item_fails(rx):
    fakes_of(rx).players["direct"].fail_next = Problem("unsupported_media", "This file cannot be played")
    result = await cast(rx, rx.owner(), CLIP, action="queue")
    await settle(rx)
    assert rx.now is None and rx.queue[0]["status"] == "failed"
    assert rx.command_status(rx.owner(), result["command_id"])["status"] == "failed"


async def test_retry_is_for_your_own_items(rx):
    alex = await trusted(rx)
    await cast(rx, alex, YT)
    await settle(rx)
    queued = await cast(rx, alex, COAST, action="queue")
    maya, _ = await pair(rx, "Maya’s iPhone")
    trust(rx, maya, interrupt="ask")
    item_id = rx.queue[0]["item_id"]
    with pytest.raises(ApiError, match="only your own") as refused:
        rx.queue_retry(maya, item_id)
    assert refused.value.code == "forbidden" and queued["status"] == "queued"


async def test_controls_when_the_app_is_gone_or_silent(rx):
    alex = await trusted(rx)
    await cast(rx, alex, YT)
    await settle(rx)
    player = fakes_of(rx).players["vacuumtube"]

    async def silent(action, value, item_key):
        raise TimeoutError

    player.control = silent
    with pytest.raises(ApiError, match="did not answer") as timeout:
        await rx.control(alex, control_body(rx, "pause"))
    assert timeout.value.code == "unavailable"
    del rx.registry.players["vacuumtube"]
    with pytest.raises(ApiError, match="The player is gone"):
        await rx.control(alex, control_body(rx, "pause"))


async def test_remembered_control_ids_are_bounded(rx):
    alex = await trusted(rx)
    await cast(rx, alex, YT)
    await settle(rx)
    first = control_body(rx, "pause")
    await rx.control(alex, first)
    for n in range(256):
        await rx.control(alex, control_body(rx, "play" if n % 2 else "pause"))
    assert first["command_id"] not in rx.controls_seen and len(rx.controls_seen) == 256
    reused = dict(first, action="play")  # forgotten: the id is not checked against the old body
    assert (await rx.control(alex, reused))["ok"] is True


async def test_remote_refusals_from_the_tv(rx):
    alex = await trusted(rx)
    room = fakes_of(rx).room

    async def refuse(*args):
        return ControlResult(False)

    room.key = refuse
    with pytest.raises(ApiError, match="did not respond") as key:
        await rx.remote_key(alex, {"key": "ok"})
    assert key.value.code == "unavailable"
    room.text_active = True
    room.text = refuse
    with pytest.raises(ApiError, match="did not respond"):
        await rx.remote_text(alex, {"text": "Alpine"})


async def test_room_and_connections_that_stop_answering(rx):
    fakes = fakes_of(rx)
    assert rx.room["connected"] is True

    async def broken():
        raise ConnectionError("CEC adapter unplugged")

    fakes.room.state = broken
    fakes.connections["immich"].status = broken
    await rx._refresh_room(once=True)
    assert rx.room == {"connected": False, "tv_power": "unknown", "active_source": False}
    assert rx.connection_states["immich"] == "error"
    listed = {c["id"]: c for c in await rx.connections_list()}
    assert listed["immich"] == {
        "id": "immich",
        "name": "immich",
        "state": "error",
        "detail": "Not answering",
        "fields": {},
    }
    assert listed["airplay"]["state"] == "off"


async def next_event(sub, name: str) -> dict:
    while True:
        message = await asyncio.wait_for(sub.queue.get(), 5)
        if message.get("event") == name:
            return message["data"]


async def test_text_field_watch_survives_errors(rx):
    rx.text_poll = 0.01
    alex = await trusted(rx)
    room = fakes_of(rx).room
    room.text_active = True
    sub, _ = rx.subscribe(alex, "ws")
    assert (await next_event(sub, "text_input"))["focused"] is True

    async def broken():
        raise ConnectionError("bus gone")

    room.text_entry_active = broken
    assert (await next_event(sub, "text_input"))["focused"] is False
    rx.unsubscribe(sub)


async def test_unknown_players_and_players_that_do_not_answer(rx):
    alex = await trusted(rx)
    with pytest.raises(ApiError) as unknown:
        await rx.players_set_default(alex, {"type": "youtube_video", "player": "kodi"})
    assert unknown.value.code == "invalid_request"

    async def broken():
        raise ConnectionError("D-Bus name vanished")

    await rx.players_list(alex, None)  # the TV has seen every player once
    fakes_of(rx).players["stremio"].info = broken
    listed = {p["id"]: p for p in (await rx.players_list(alex, None))["players"]}
    assert listed["stremio"]["reachable"] is False and listed["stremio"]["note"] == "The app did not answer"
    assert listed["stremio"]["name"] == "Stremio TV"  # the name it gave before


async def test_choosing_a_match_for_another_player(rx):
    class Choices:
        id = "choices"

        def claims(self, url):
            return url.startswith("https://choices.example/")

        async def resolve(self, url, *, room):
            return Resolution(
                [
                    Candidate(
                        Media("youtube_video", {"video_id": "ALPINELIGHT"}, "Alpine Light"),
                        None,
                        None,
                        ("vacuumtube",),
                    ),
                    Candidate(
                        Media("stream", {"url": CLIP, "format": "mp4"}, "Alpine Light (clip)"),
                        None,
                        None,
                        ("direct",),
                    ),
                ],
                ambiguous=True,
            )

    rx.registry.add_resolver(Choices(), priority=10)
    result = await cast(rx, rx.owner(), "https://choices.example/alpine", candidate=None)
    assert result["status"] == "awaiting_approval"
    rx.match_choose(rx.owner(), result["command_id"], 1)
    await settle(rx)
    assert rx.now["player"] == {"id": "direct", "name": "Video player"}
    assert [o.media.type for o in fakes_of(rx).players["direct"].opens] == ["stream"]


async def test_a_new_match_replaces_the_one_waiting(rx):
    alex = await trusted(rx)
    first = await cast(rx, alex, "https://films.example/the-crossing", candidate=None)
    second = await cast(rx, alex, "https://films.example/the-crossing", candidate=None)
    assert rx.command_status(alex, first["command_id"])["status"] == "canceled"
    assert rx.match["command_id"] == second["command_id"]


async def test_integration_submit_ids_and_start_times(rx):
    alex = await trusted(rx)
    used = await cast(rx, alex, YT)
    body = {
        "source": "home_assistant",
        "command_id": used["command_id"],
        "input": {"kind": "url", "url": COAST},
        "action": "play_now",
    }
    with pytest.raises(ApiError, match="already used") as taken:
        await rx.integration_submit(body)
    assert taken.value.code == "conflict"
    await rx.integration_submit(dict(body, command_id=uuid.uuid4().hex, start_time=90))
    await settle(rx)
    assert fakes_of(rx).players["vacuumtube"].opens[-1].start_time == 90
