"""Play now over something that plays: the item before is forgotten. What only borrows the screen or
the sound (AirPlay, a mirrored phone) leaves it waiting, and the queue holds what a person put there."""

from __future__ import annotations

import asyncio

import pytest
from couchloom_protocol.ports import ControlResult, Problem

from couchloom_receiver.util import ApiError

from ..conftest import COAST, YT, cast, fakes_of, guest, settle
from .test_airplay import air, shot, song, stop_body, trusted, tv  # noqa: F401 - the fixture
from .test_core_media import submit, upload
from .test_core_playback import until

CLIP = "https://media.example/clips/harbour.mp4"
SONG = "https://music.apple.com/us/album/violet-hour/1"
REPLACED = {"code": "replaced", "message": "Replaced by another cast"}


def verbs(rx, player):
    return [c[0] for c in fakes_of(rx).players[player].controls]


def told(sub, command_id):
    """The states of a command as its phone hears them."""
    messages = [sub.queue.get_nowait() for _ in range(sub.queue.qsize())]
    events = [m["data"] for m in messages if m and m.get("event") == "command"]
    return [(e["status"], (e["detail"] or {}).get("code")) for e in events if e["command_id"] == command_id]


@pytest.mark.parametrize("after", ["keep_paused", "resume"])
async def test_play_now_forgets_what_it_replaces_and_keeps_the_queue(tv, after):  # noqa: F811
    await tv.settings_set("cast.after", after)
    alex = await trusted(tv)
    first = await cast(tv, alex, YT)
    await settle(tv)
    queued = await cast(tv, alex, COAST, action="queue")
    phone, _ = tv.subscribe(alex, "ws")
    await cast(tv, alex, CLIP)
    await settle(tv)
    assert tv.now["media"]["title"] == "harbour.mp4"
    assert [i["command_id"] for i in shot(tv)["queue"]["items"]] == [queued["command_id"]]
    status = tv.command_status(alex, first["command_id"])
    assert (status["status"], status["detail"]) == ("ended", REPLACED)
    assert told(phone, first["command_id"]) == [("ended", "replaced")]
    assert verbs(tv, "vacuumtube") == ["stop"] and fakes_of(tv).players["vacuumtube"].current is None
    fakes_of(tv).players["direct"].end()
    await settle(tv)
    assert tv.now["command_id"] == queued["command_id"] and tv.queue == []


async def test_the_same_app_replaces_what_it_plays_by_itself(tv):  # noqa: F811
    alex = await trusted(tv)
    first = await cast(tv, alex, YT)
    await settle(tv)
    await cast(tv, alex, COAST)
    await settle(tv)
    assert tv.now["media"]["title"] == "Coast by Rail" and tv.now["status"] == "playing"
    assert verbs(tv, "vacuumtube") == [] and tv.queue == []
    assert tv.command_status(alex, first["command_id"])["detail"] == REPLACED


@pytest.mark.parametrize("raises", [False, True])
async def test_an_app_that_cannot_stop_is_paused(tv, raises):  # noqa: F811
    alex = await trusted(tv)
    await cast(tv, alex, YT)
    await settle(tv)
    app = fakes_of(tv).players["vacuumtube"]
    control = app.control

    async def refuses(action, value, item_key):
        if action != "stop":
            return await control(action, value, item_key)
        if raises:
            raise TimeoutError
        return ControlResult(False, Problem("unsupported", "It cannot stop right now"))

    app.control = refuses
    await cast(tv, alex, CLIP)
    await settle(tv)
    assert verbs(tv, "vacuumtube") == ["pause"] and app.current.status == "paused"
    assert tv.now["player"]["id"] == "direct" and tv.queue == []


async def test_a_replaced_live_or_private_item_is_forgotten_too(tv):  # noqa: F811
    alex = await trusted(tv)
    first = await cast(tv, alex, YT, private=True)
    await settle(tv)
    tv.now["media"]["live"] = True
    await cast(tv, alex, CLIP)
    await settle(tv)
    assert tv.queue == [] and tv.command_status(alex, first["command_id"])["detail"] == REPLACED
    assert [r["title"] for r in tv.history_list(alex)["items"]] == ["harbour.mp4"]


async def test_a_replaced_item_is_played_again_from_history(tv):  # noqa: F811
    alex = await trusted(tv)
    first = await cast(tv, alex, YT)
    await settle(tv)
    await cast(tv, alex, CLIP)
    await settle(tv)
    [row] = [r for r in tv.history_list(alex)["items"] if r["title"] == "Alpine Light"]
    again = await tv.history_replay(alex, row["history_id"])
    await settle(tv)
    assert tv.now["command_id"] == again["command_id"] != first["command_id"]
    assert tv.now["media"]["title"] == "Alpine Light" and tv.queue == []


async def test_a_replaced_file_leaves_the_tv_unless_it_plays_again(tv):  # noqa: F811
    alex = await trusted(tv)
    transfer_id = await upload(tv, alex)
    released = fakes_of(tv).transfers.released
    for _ in range(2):
        found = await tv.resolve(alex, {"input": {"kind": "transfer", "transfer_id": transfer_id}})
        await submit(tv, alex, found)
        await settle(tv)
    assert tv.now["media"]["type"] == "file" and tv.queue == [] and released == []
    await cast(tv, alex, YT)
    await settle(tv)
    assert released == [transfer_id]


async def test_airplay_only_borrows_the_screen(tv):  # noqa: F811
    alex = await trusted(tv)
    first = await cast(tv, alex, YT)
    await settle(tv)
    air(tv).say(session=song())
    await settle(tv)
    assert verbs(tv, "vacuumtube") == ["pause"]
    status = tv.command_status(alex, first["command_id"])
    assert (status["status"], status["detail"]["code"]) == ("queued", "interrupted")
    await cast(tv, alex, CLIP)  # instead of the music; the film goes on waiting for its turn
    await settle(tv)
    assert tv.now["player"]["id"] == "direct"
    assert [i["command_id"] for i in tv.queue] == [first["command_id"]]


async def test_a_cast_that_was_confirmed_late_is_replaced_by_the_one_after_it(tv):  # noqa: F811
    alex, app = await trusted(tv), fakes_of(tv).players["vacuumtube"]
    direct = fakes_of(tv).players["direct"]
    app.uncertain_next, app.uncertain_acted = True, False
    first = await cast(tv, alex, YT)
    await until(lambda: tv.uncertain)
    [item] = tv.uncertain.values()
    direct.open_delay = 0.05
    await cast(tv, alex, CLIP)
    await asyncio.sleep(0.01)
    app.emit(status="playing", item_key=item["item_key"])
    await until(lambda: tv.now is item)
    await until(lambda: direct.opens, rounds=10**6)
    await settle(tv)
    assert tv.now["player"]["id"] == "direct" and tv.queue == []
    assert tv.command_status(alex, first["command_id"])["detail"] == REPLACED


async def test_a_late_confirmation_does_not_forget_what_the_queue_played_since(tv):  # noqa: F811
    alex, app = await trusted(tv), fakes_of(tv).players["vacuumtube"]
    app.uncertain_next, app.uncertain_acted = True, False
    await cast(tv, alex, YT)
    await until(lambda: tv.uncertain)
    [item] = tv.uncertain.values()
    later = await cast(tv, alex, CLIP, action="queue")
    await until(lambda: tv.now is not None)
    app.emit(status="playing", item_key=item["item_key"])
    await until(lambda: tv.now is item)
    await settle(tv)
    assert [i["command_id"] for i in tv.queue] == [later["command_id"]]


async def test_a_queued_item_does_not_forget_what_was_played_while_it_opened(tv):  # noqa: F811
    alex, app = await trusted(tv), fakes_of(tv).players["vacuumtube"]
    info, asked, gate = app.info, asyncio.Event(), asyncio.Event()
    preview = await tv.resolve(alex, {"input": {"kind": "url", "url": YT}})

    async def slow():
        asked.set()
        await gate.wait()
        return await info()

    app.info = slow
    await submit(tv, alex, preview, action="queue")
    await asyncio.wait_for(asked.wait(), 5)
    app.info = info
    played = await cast(tv, alex, CLIP)
    await until(lambda: tv.now is not None)
    gate.set()
    await settle(tv)
    assert tv.now["media"]["title"] == "Alpine Light"
    assert [i["command_id"] for i in tv.queue] == [played["command_id"]]


# -- replaced while its app was still opening it -------------------------------------------------------


async def opening(rx, alex, uncertain, action="play_now"):
    """A video its app was asked for and has not shown: accepted, or not even answered."""
    app = fakes_of(rx).players["vacuumtube"]
    if uncertain:
        app.uncertain_next, app.uncertain_acted = True, False
    else:
        app.accept_only = True
    sent = await cast(rx, alex, YT, action=action)
    await until(lambda: rx.uncertain or rx.now)
    item = next(iter(rx.uncertain.values()), rx.now)
    app.accept_only = False
    return app, sent, item["item_key"]


@pytest.mark.parametrize("uncertain", [False, True], ids=["accepted", "unanswered"])
async def test_what_opens_after_it_was_replaced_is_stopped(tv, uncertain):  # noqa: F811
    alex = await trusted(tv)
    app, first, key = await opening(tv, alex, uncertain)
    played = await cast(tv, alex, CLIP)
    await until(lambda: tv.now and tv.now["command_id"] == played["command_id"])
    await settle(tv)
    assert app.current is None and tv.uncertain == {}
    assert tv.command_status(alex, first["command_id"])["detail"] == REPLACED
    app.emit(status="playing", item_key=key)  # only now it has loaded
    await settle(tv)
    assert app.current is None and verbs(tv, "vacuumtube")[-1] == "stop"  # it was playing, and is not now
    assert tv.now["command_id"] == played["command_id"] and tv.now["status"] == "playing"
    assert tv.queue == [] and verbs(tv, "direct") == []
    assert tv.command_status(alex, first["command_id"])["detail"] == REPLACED
    app.emit(status="playing", item_key=key)  # a person starts it in the app: that is theirs
    await settle(tv)
    assert app.current.status == "playing"


async def test_a_refused_stop_is_tried_again_with_the_next_news(tv):  # noqa: F811
    alex = await trusted(tv)
    app, _, key = await opening(tv, alex, False)
    await cast(tv, alex, CLIP)
    await settle(tv)
    control, refusals = app.control, []

    async def busy(action, value, item_key):
        refusals.append(action)
        return ControlResult(False, Problem("not_ready", "It is loading"))

    app.control = busy
    app.emit(status="playing", item_key=key)
    await settle(tv)
    assert refusals == ["stop", "pause"] and app.current.status == "playing"
    app.control = control
    app.emit(position=1.0)
    await settle(tv)
    assert app.current is None


async def test_playing_it_again_is_not_stopped(tv):  # noqa: F811
    alex = await trusted(tv)
    app, _, _key = await opening(tv, alex, False)
    await cast(tv, alex, CLIP)
    await settle(tv)
    again = await cast(tv, alex, YT)
    await settle(tv)
    app.emit(position=1.0)
    await settle(tv)
    assert tv.now["command_id"] == again["command_id"] and app.current.status == "playing"


async def test_long_after_it_was_replaced_the_app_is_left_alone(tv, monkeypatch):  # noqa: F811
    alex = await trusted(tv)
    monkeypatch.setattr("couchloom_receiver.core.CONFIRM_TIMEOUT", 0.0)
    app, _, key = await opening(tv, alex, False)
    await cast(tv, alex, CLIP)
    await settle(tv)
    app.emit(status="playing", item_key=key)
    await settle(tv)
    assert app.current.status == "playing"


@pytest.mark.parametrize("action", ["play_now", "queue"])
async def test_the_same_app_forgets_what_it_had_not_opened(tv, action):  # noqa: F811
    """Its own next item is on: the app is not told to stop, and the one before never comes back."""
    alex = await trusted(tv)
    app, first, key = await opening(tv, alex, True, action)
    played = await cast(tv, alex, COAST)
    await until(lambda: tv.now is not None)
    await settle(tv)
    app.emit(item_key=key)  # it shows the first one for a moment
    await settle(tv)
    assert tv.now["command_id"] == played["command_id"] and tv.queue == [] and tv.uncertain == {}
    assert tv.command_status(alex, first["command_id"])["detail"] == REPLACED
    assert verbs(tv, "vacuumtube") == []


async def test_the_same_video_asked_for_twice_plays_as_the_last_one(tv):  # noqa: F811
    alex = await trusted(tv)
    app, first, key = await opening(tv, alex, True)
    app.uncertain_next = True
    second = await cast(tv, alex, YT)
    await until(lambda: len(tv.uncertain) == 2)
    app.emit(status="playing", item_key=key)
    await settle(tv)
    assert tv.now["command_id"] == second["command_id"] and tv.queue == [] and tv.uncertain == {}
    assert tv.command_status(alex, first["command_id"])["detail"] == REPLACED


# -- skipped or stopped while its app was still opening it ---------------------------------------------


@pytest.mark.parametrize("queued", [False, True], ids=["nothing-next", "next"])
async def test_what_opens_after_it_was_skipped_is_stopped(tv, queued):  # noqa: F811
    alex = await trusted(tv)
    app, first, key = await opening(tv, alex, False)
    if queued:
        following = await cast(tv, alex, CLIP, action="queue")
    await tv.queue_skip(alex)
    await settle(tv)
    app.emit(status="playing", item_key=key)  # only now it has loaded
    await settle(tv)
    assert app.current is None
    status = tv.command_status(alex, first["command_id"])
    assert status["status"] == "ended" and status["detail"]["code"] == "skipped"
    assert (tv.now and tv.now["command_id"]) == (following["command_id"] if queued else None)
    assert verbs(tv, "direct") == [] and tv.queue == []


async def test_skipping_to_the_same_video_plays_it(tv):  # noqa: F811
    alex = await trusted(tv)
    app, _, _key = await opening(tv, alex, False)
    again = await cast(tv, alex, YT, action="queue")
    await tv.queue_skip(alex)
    await settle(tv)
    app.emit(position=1.0)
    await settle(tv)
    assert tv.now["command_id"] == again["command_id"] and app.current.status == "playing"


async def test_an_item_that_played_is_skipped_without_watching_its_app(tv):  # noqa: F811
    alex, app = await trusted(tv), fakes_of(tv).players["vacuumtube"]
    await cast(tv, alex, YT)
    await settle(tv)
    key = tv.now["item_key"]
    await tv.queue_skip(alex)
    app.emit(status="playing", item_key=key)  # someone starts it in the app
    await settle(tv)
    assert app.current.status == "playing"


@pytest.mark.parametrize("silent", [False, True], ids=["refuses", "does-not-answer"])
async def test_stop_works_while_the_app_opens(tv, monkeypatch, silent):  # noqa: F811
    alex = await trusted(tv)
    app, first, key = await opening(tv, alex, False)
    queued = await cast(tv, alex, CLIP, action="queue")
    control = app.control
    if silent:
        monkeypatch.setattr("couchloom_receiver.core.CALL_TIMEOUT", 0.01)

        async def hangs(action, value, item_key):
            await asyncio.sleep(60)

        app.control = hangs
    body = stop_body(tv)
    assert (await tv.control(alex, body))["ok"] is True
    app.control = control
    app.emit(status="playing", item_key=key)
    await settle(tv)
    assert app.current is None and tv.now is None
    status = tv.command_status(alex, first["command_id"])
    assert status["status"] == "ended" and status["detail"]["code"] == "stopped"
    assert shot(tv)["queue"]["paused_reason"] == "stopped"
    assert [i["command_id"] for i in tv.queue] == [queued["command_id"]]


async def test_only_stop_is_taken_while_the_app_opens(tv):  # noqa: F811
    alex = await trusted(tv)
    await opening(tv, alex, False)
    with pytest.raises(ApiError) as refused:
        await tv.control(alex, stop_body(tv, "pause"))
    assert refused.value.code == "unsupported" and tv.now["status"] == "opening"


async def test_stop_is_offered_while_the_app_opens(tv):  # noqa: F811
    alex = await trusted(tv)
    jules, _ = await guest(tv)

    def offered(viewer):
        return tv.snapshot(viewer)["now_playing"]["capabilities"]

    app, _, key = await opening(tv, alex, False)
    assert tv.now["status"] == "opening" and offered(alex) == offered(tv.owner()) == ["stop"]
    assert offered(jules) == []  # a guest has no controls
    tv.now.update(status="ready", unconfirmed=True)  # accepted, and nothing heard of it since
    assert offered(alex) == ["stop"]
    app.emit(status="playing", item_key=key, capabilities=("pause",))
    await settle(tv)
    assert tv.now["status"] == "playing" and offered(alex) == ["pause"]  # what the app says


async def test_stop_is_offered_once_by_an_app_that_can_stop_while_it_opens(tv):  # noqa: F811
    alex = await trusted(tv)
    await opening(tv, alex, False)
    tv.now["capabilities"] = ["stop", "pause"]
    assert tv.snapshot(alex)["now_playing"]["capabilities"] == ["stop", "pause"]
