"""The TV's sound output for casts (CONTRACT section 15): who takes it when, who has to ask first, and
what happens to the film afterwards. The bridge's side is a fake here; ``integrations/tests`` has the
real calls against a bridge on a private bus."""

from __future__ import annotations

import asyncio
import json
import uuid

import pytest
from couchloom_protocol import schemas
from couchloom_protocol.ports import AirPlaySession, OwnSound, SoundOutput

from couchloom_receiver.util import ApiError

from ..conftest import COAST, YT, FakeClock, cast, fakes_of, guest, make_receiver, pair, settle, trust
from .test_airplay import ScriptedAirPlay, song

CLIP = "https://media.example/clips/harbour.mp4"
FILM = "Stremio TV"


@pytest.fixture
async def tv(paths):
    receiver, _ = make_receiver(paths)
    receiver.registry.add_connection(ScriptedAirPlay())
    await receiver.start()
    await settle(receiver)
    receiver.film_poll = 0.02
    yield receiver
    await receiver.stop()


def bridge(rx):
    return fakes_of(rx).sound


def calls(rx):
    """What the bridge was asked, without the ids: ("take" | "release", resume)."""
    return [(name, resume) for name, _, resume in bridge(rx).log]


def shot(rx, viewer=None):
    snap = json.loads(json.dumps(rx.snapshot(viewer or rx.owner())))
    schemas.SNAPSHOT.validate(snap)
    return snap


def air(rx):
    return rx.registry.connections["airplay"]


async def trusted(rx, name="Alex’s Pixel"):
    return trust(rx, (await pair(rx, name))[0], interrupt="play_now")


def mirror_body(**changes):
    return {"command_id": uuid.uuid4().hex, "audio": True, **changes}


async def until(check):
    async with asyncio.timeout(5):
        while True:
            if value := check():
                return value
            await asyncio.sleep(0.01)


async def asked(rx):
    """The one request on the TV, checked as the TV gets it."""
    await until(lambda: rx.requests)
    (request,) = shot(rx)["requests"]
    assert shot(rx)["surface"] == {"kind": "incoming_cast", "id": request["request_id"]}
    return request


# -- a mirrored phone ----------------------------------------------------------------------------------


async def test_a_trusted_mirror_with_sound_takes_it_first_and_leaves_the_film_paused(tv):
    alex, sound = await trusted(tv), bridge(tv)
    assert isinstance(sound, SoundOutput) and isinstance(fakes_of(tv).players["direct"], OwnSound)
    sound.films = [FILM]
    sound.gate.clear()
    starting = asyncio.create_task(tv.mirror_start(alex, mirror_body()))
    await until(lambda: tv.mirror)
    await asyncio.sleep(0.02)
    assert fakes_of(tv).mirror.started == []  # nothing of the mirror runs before the film let go
    sound.gate.set()
    mirror_id = (await starting)["mirror_id"]
    assert fakes_of(tv).mirror.started == [mirror_id] and not tv.requests
    assert shot(tv)["sound"] == {"output": "free", "apps": [], "message": None}
    assert "sound" not in shot(tv, alex)
    await tv.mirror_stop(alex, mirror_id)
    await settle(tv)
    assert calls(tv) == [("take", False), ("release", False)]
    assert sound.films == [] and shot(tv)["sound"] is None


async def test_the_setting_that_counts_is_the_one_at_the_end(tv):
    alex, sound = await trusted(tv), bridge(tv)
    sound.films = [FILM]
    out = await tv.mirror_start(alex, mirror_body())
    assert (await tv.settings_set("cast.after", "resume")) == {"key": "cast.after", "value": "resume"}
    await tv.mirror_stop(alex, out["mirror_id"])
    await settle(tv)
    assert calls(tv) == [("take", False), ("release", True)] and sound.films == [FILM]
    with pytest.raises(ApiError):
        await tv.settings_set("cast.after", "sometimes")


async def test_a_mirror_without_sound_leaves_the_sound_alone(tv):
    maya, _ = await pair(tv, "Maya")
    bridge(tv).films = [FILM]
    await tv.mirror_start(maya, mirror_body(audio=False))
    await tv.mirror_stop(maya)
    fakes_of(tv).mirror.sound = False  # this TV cannot play it
    await tv.mirror_start(maya, mirror_body())
    assert tv.mirror["audio"] == "unavailable"
    await tv.mirror_stop(maya)
    await settle(tv)
    assert bridge(tv).log == [] and not tv.requests


async def test_a_mirror_that_does_not_start_gives_the_sound_back(tv):
    alex = await trusted(tv)
    fakes_of(tv).mirror.fail_next = True
    with pytest.raises(ApiError):
        await tv.mirror_start(alex, mirror_body())
    await settle(tv)
    assert calls(tv) == [("take", False), ("release", False)] and tv.mirror is None


async def test_a_mirror_that_breaks_while_it_starts_gives_the_sound_back(tv, monkeypatch):
    alex = await trusted(tv)

    async def breaks(*_, **__):
        raise TimeoutError

    monkeypatch.setattr(fakes_of(tv).mirror, "start", breaks)
    with pytest.raises(TimeoutError):
        await tv.mirror_start(alex, mirror_body())
    await settle(tv)
    assert calls(tv) == [("take", False), ("release", False)] and tv.mirror is None


async def test_a_mirror_stopped_while_the_film_lets_go(tv):
    alex, sound = await trusted(tv), bridge(tv)
    sound.gate.clear()
    starting = asyncio.create_task(tv.mirror_start(alex, mirror_body()))
    await until(lambda: tv.mirror)
    await tv.mirror_stop(alex)
    sound.gate.set()
    with pytest.raises(ApiError) as error:
        await starting
    assert error.value.code == "conflict" and fakes_of(tv).mirror.started == []
    await settle(tv)
    assert calls(tv) == [("take", False), ("release", False)]


@pytest.mark.parametrize(
    ("output", "words"), [("busy", "did not let go"), ("unknown", "cannot say whether it let go")]
)
async def test_a_film_that_keeps_the_sound_does_not_stop_the_cast(tv, caplog, output, words):
    alex, sound = await trusted(tv), bridge(tv)
    sound.films, sound.output = [FILM], output
    await tv.mirror_start(alex, mirror_body())
    assert len(fakes_of(tv).mirror.started) == 1
    state = shot(tv)["sound"]
    assert (state["output"], state["apps"]) == (output, [FILM])
    assert FILM in state["message"] and words in state["message"] and words in caplog.text


async def test_without_a_bridge_or_with_one_that_fails_everything_plays_as_before(tv):
    alex, sound = await trusted(tv), bridge(tv)
    maya, _ = await pair(tv, "Maya")
    sound.bridge = False
    out = await tv.mirror_start(alex, mirror_body())
    assert shot(tv)["sound"] is None
    await tv.mirror_stop(alex, out["mirror_id"])
    sound.broken = True
    out = await tv.mirror_start(maya, mirror_body())  # what plays is not known: nobody is asked
    await tv.mirror_stop(maya, out["mirror_id"])
    sound.broken, sound.bridge = False, True
    await tv.mirror_start(alex, mirror_body())
    sound.broken = True
    await tv.mirror_stop(alex)  # giving it back fails, and the mirror still ends
    await settle(tv)
    assert tv.mirror is None and shot(tv)["sound"] is None
    tv.registry.sound_output = None
    await tv.mirror_start(maya, mirror_body())
    assert tv.mirror is not None and await tv.sound.playing() == ()


# -- who has to ask ------------------------------------------------------------------------------------


async def test_a_phone_that_must_ask_mirrors_after_the_tv_allows_it(tv):
    maya, _ = await pair(tv, "Maya")
    bridge(tv).films = [FILM]
    body = mirror_body()
    starting = asyncio.create_task(tv.mirror_start(maya, body))
    request = await asked(tv)
    assert request["will_pause"] == FILM and request["default_action"] == "decline"
    assert request["media"]["type"] == "mirror" and request["command_id"] == body["command_id"]
    assert shot(tv, maya)["requests"][0]["request_id"] == request["request_id"]
    assert bridge(tv).log == [] and tv.mirror is None
    with pytest.raises(ApiError) as error:
        await tv.mirror_start(maya, mirror_body())
    assert error.value.code == "conflict"  # one question at a time
    with pytest.raises(ApiError) as error:
        tv.decide_request(tv.owner(), request["request_id"], "queue")
    assert error.value.code == "invalid_request" and tv.requests
    answer = tv.decide_request(tv.owner(), request["request_id"], "play_now")
    schemas.COMMAND_RESULT.validate(answer)
    assert (await starting)["audio"] is True
    assert calls(tv) == [("take", False)] and shot(tv)["requests"] == []


async def test_a_refused_or_unanswered_mirror_leaves_the_film_alone(paths):
    receiver, _ = make_receiver(paths, mirror_ask_timeout=20.0)
    receiver.clock = receiver.pairing.clock = clock = FakeClock()
    await receiver.start()
    maya, _ = await pair(receiver, "Maya")
    bridge(receiver).films = [FILM]

    async def refused():
        starting = asyncio.create_task(receiver.mirror_start(maya, mirror_body()))
        request = await asked(receiver)
        return starting, request["request_id"]

    starting, request_id = await refused()
    receiver.decide_request(receiver.owner(), request_id, "decline")
    with pytest.raises(ApiError) as error:
        await starting
    assert error.value.code == "forbidden" and "not allowed" in str(error.value)
    starting, _ = await refused()
    clock.advance(21)
    with pytest.raises(ApiError) as error:
        await starting
    assert error.value.code == "expired" and "Nobody" in str(error.value)
    starting, _ = await refused()
    stopping = asyncio.create_task(receiver.stop())
    with pytest.raises(ApiError):
        await starting
    await stopping
    assert bridge(receiver).log == [] and bridge(receiver).films == [FILM]
    assert receiver.mirror is None and fakes_of(receiver).mirror.started == []


async def test_the_question_goes_when_the_phone_does(tv):
    maya, _ = await pair(tv, "Maya")
    bridge(tv).films = [FILM]
    socket, _ = tv.subscribe(maya, "ws")
    starting = asyncio.create_task(tv.mirror_start(maya, mirror_body()))
    await asked(tv)
    tv.unsubscribe(socket)
    with pytest.raises(ApiError):
        await starting
    assert not tv.requests and shot(tv)["surface"] is None
    starting = asyncio.create_task(tv.mirror_start(maya, mirror_body()))
    request = await asked(tv)
    starting.cancel()  # its request to the TV was cut off: the answer has nobody to go to
    await asyncio.wait({starting})
    tv.decide_request(tv.owner(), request["request_id"], "play_now")
    await settle(tv)
    assert tv.mirror is None and bridge(tv).log == []


async def test_nothing_plays_so_nobody_is_asked(tv):
    maya, _ = await pair(tv, "Maya")
    await tv.mirror_start(maya, mirror_body())
    assert not tv.requests and calls(tv) == [("take", False)]


async def test_a_mirror_over_a_cast_asks_too(tv):
    alex, (maya, _) = await trusted(tv), await pair(tv, "Maya")
    await cast(tv, alex, YT)
    await settle(tv)
    starting = asyncio.create_task(tv.mirror_start(maya, mirror_body()))
    request = await asked(tv)
    assert request["will_pause"] == "Alpine Light"
    tv.decide_request(tv.owner(), request["request_id"], "decline")
    with pytest.raises(ApiError):
        await starting
    assert tv.now["status"] == "playing"


async def test_a_cast_over_a_film_that_nobody_cast_asks(tv):
    """Only what was cast counted as playing before, so a film started with the remote was cut off."""
    maya, _ = await pair(tv, "Maya")
    jules, _ = await guest(tv)
    bridge(tv).films = [FILM]
    for sender in (maya, jules):
        sent = await cast(tv, sender, CLIP, action="ask")
        assert sent["status"] == "awaiting_approval"
        assert (await asked(tv))["will_pause"] == FILM
        tv.decide_request(tv.owner(), sent["request_id"], "decline")
        assert tv.command_status(sender, sent["command_id"])["status"] == "declined"
    await settle(tv)
    assert bridge(tv).log == [] and tv.now is None
    sent = await cast(tv, maya, CLIP)
    tv.decide_request(tv.owner(), sent["request_id"], "play_now")
    await settle(tv)
    assert tv.now["player"]["id"] == "direct" and calls(tv) == [("take", False)]


async def test_a_queued_item_does_not_cut_the_film_off(tv):
    """`queue` asks nobody, so on an idle TV it would be the way around the question."""
    jules, _ = await guest(tv)
    sound = bridge(tv)
    sound.films = [FILM]
    await cast(tv, jules, CLIP, action="queue")
    await until(lambda: tv.paused_reason)
    await asyncio.sleep(0.1)  # it looks again and again
    assert shot(tv)["queue"]["paused_reason"] == "tv_in_use" and tv.now is None and sound.log == []
    sound.films = []
    await until(lambda: tv.now)
    assert tv.now["sender"]["name"] == "Jules" and tv.paused_reason is None


async def test_a_trusted_phone_starts_the_waiting_queue(tv):
    alex, (jules, _) = await trusted(tv), await guest(tv)
    bridge(tv).films = [FILM]
    await cast(tv, jules, CLIP, action="queue")
    await until(lambda: tv.paused_reason)
    await tv.queue_skip(alex)
    await until(lambda: tv.now)
    assert calls(tv) == [("take", False)]


async def test_the_queue_goes_on_after_a_cast_without_asking(tv):
    """The app of the cast that ended may already play its next video."""
    maya, _ = await pair(tv, "Maya")
    await cast(tv, maya, YT)
    await settle(tv)
    await cast(tv, maya, COAST, action="queue")
    bridge(tv).films = ["VacuumTube"]
    fakes_of(tv).players["vacuumtube"].end()
    await until(lambda: tv.now and tv.now["media"]["title"] == "Coast by Rail")


# -- what the receiver plays itself --------------------------------------------------------------------


async def test_our_own_player_holds_the_sound_until_no_cast_plays(tv):
    alex, sound = await trusted(tv), bridge(tv)
    direct = fakes_of(tv).players["direct"]
    tv.settings.set("cast.after", "resume")
    sound.films = [FILM]
    sound.gate.clear()
    await cast(tv, alex, CLIP)
    await asyncio.sleep(0.05)
    assert direct.opens == []  # the film lets go before the player starts
    sound.gate.set()
    await until(lambda: direct.opens)
    await settle(tv)
    await cast(tv, alex, CLIP.replace("harbour", "garden"), action="queue")
    direct.end()
    await until(lambda: len(direct.opens) == 2)
    await settle(tv)
    # the next one takes it before the first lets go: the film does not start in between
    assert calls(tv) == [("take", True), ("take", True), ("release", True)]
    assert sound.films == [] and sound.paused == [FILM]
    direct.end()
    await settle(tv)
    assert sound.films == [FILM] and tv.now is None


async def test_the_other_apps_take_the_sound_with_the_screen(tv):
    alex = await trusted(tv)
    await cast(tv, alex, YT)
    await settle(tv)
    assert tv.now["player"]["id"] == "vacuumtube" and bridge(tv).log == []


async def test_an_open_that_fails_gives_the_sound_back(tv):
    alex, direct = await trusted(tv), fakes_of(tv).players["direct"]
    await cast(tv, alex, "https://media.example/clips/expired.mp4")
    await settle(tv)
    assert calls(tv) == [("take", False), ("release", False)] and tv.now is None
    direct.uncertain_next, direct.uncertain_acted = True, False
    await cast(tv, alex, CLIP)
    await until(lambda: tv.uncertain)
    await asyncio.sleep(0.05)
    assert len(calls(tv)) == 3  # it may play in a moment: the sound stays taken


async def test_an_open_that_nobody_confirms_gives_the_sound_back(tv, monkeypatch):
    monkeypatch.setattr("couchloom_receiver.core.RECONCILE_DELAYS", (0.0, 0.02))
    alex, direct = await trusted(tv), fakes_of(tv).players["direct"]
    direct.uncertain_next, direct.uncertain_acted = True, False
    sent = await cast(tv, alex, CLIP)
    await until(lambda: tv.command_status(alex, sent["command_id"])["status"] == "failed")
    await settle(tv)
    assert calls(tv) == [("take", False), ("release", False)]


async def test_a_cast_that_was_interrupted_stays_paused_until_someone_starts_it(tv):
    alex = await trusted(tv)
    await cast(tv, alex, YT)
    await settle(tv)
    air(tv).say(session=song())
    await settle(tv)
    await cast(tv, alex, CLIP)  # ends AirPlay; what that interrupted still waits
    await settle(tv)
    fakes_of(tv).players["direct"].end()
    await settle(tv)
    assert tv.now is None and shot(tv)["queue"]["paused_reason"] == "stopped"
    assert tv.queue[0]["media"]["title"] == "Alpine Light"
    await tv.queue_skip(alex)
    await settle(tv)
    assert tv.now["media"]["title"] == "Alpine Light"


async def test_skip_goes_on_with_what_was_interrupted(tv):
    alex = await trusted(tv)
    await cast(tv, alex, YT)
    await settle(tv)
    air(tv).say(session=song())
    await settle(tv)
    await tv.queue_skip(alex)  # a person asks for the next one: that is not "after a cast"
    await settle(tv)
    assert tv.now["media"]["title"] == "Alpine Light"


async def test_shutdown_gives_the_sound_back_after_the_players_closed(paths):
    receiver, fakes = make_receiver(paths)
    await receiver.start()
    alex = await trusted(receiver)
    await receiver.mirror_start(alex, mirror_body())
    await cast(receiver, alex, CLIP)
    await settle(receiver)
    order = []
    fakes.players["direct"].close = lambda: _note(order, "closed")
    release = fakes.sound.release

    async def noted(hold, *, resume):
        order.append("released")
        await release(hold, resume=resume)

    fakes.sound.release = noted
    await receiver.stop()
    assert order == ["closed", "released", "released"] and fakes.sound.held == []


async def _note(order, word):
    order.append(word)


# -- AirPlay -------------------------------------------------------------------------------------------


async def test_airplay_sound_takes_the_output_although_it_opens_no_window(tv):
    bridge(tv).films = [FILM]
    air(tv).say(device="Sample iPhone")
    await settle(tv)
    assert bridge(tv).log == []  # connected, and nothing plays yet
    air(tv).say(session=song())
    await settle(tv)
    assert calls(tv) == [("take", False)] and shot(tv)["surface"] is None
    air(tv).say(session=None, device=None)  # it left, or the AirPlay program died
    await settle(tv)
    assert calls(tv) == [("take", False), ("release", False)] and bridge(tv).films == []


async def test_airplay_that_ends_while_the_film_lets_go(tv):
    bridge(tv).gate.clear()
    air(tv).say(session=song())
    await asyncio.sleep(0.02)
    air(tv).say(session=None)
    bridge(tv).gate.set()
    await settle(tv)
    assert calls(tv) == [("take", False), ("release", False)] and shot(tv)["sound"] is None


async def test_airplay_and_a_mirror_hold_the_sound_each_for_itself(tv):
    alex, sound = await trusted(tv), bridge(tv)
    tv.settings.set("cast.after", "resume")
    sound.films = [FILM]
    air(tv).say(session=song())
    await settle(tv)
    sound.films, sound.output = [FILM], "busy"  # someone started it again, and it does not let go
    await tv.mirror_start(alex, mirror_body())
    assert len(sound.held) == 2 and shot(tv)["sound"]["output"] == "busy"
    air(tv).say(session=None)
    await settle(tv)
    assert sound.films == [] and shot(tv)["sound"]["output"] == "busy"
    await tv.mirror_stop(alex)
    await settle(tv)
    assert sound.held == [] and FILM in sound.films


async def test_what_airplay_interrupted_stays_paused(tv):
    alex = await trusted(tv)
    await cast(tv, alex, YT)
    await settle(tv)
    air(tv).say(session=song())
    await settle(tv)
    air(tv).say(session=None)
    await settle(tv)
    assert tv.now is None and tv.paused_reason == "stopped" and len(tv.queue) == 1


async def open_to_anyone(rx):
    await rx.settings_set("airplay.access", "anyone")
    await settle(rx)


async def test_open_airplay_asks_before_it_interrupts(tv):
    """Nobody at the TV let this phone in, so it is a guest: stopped as soon as it is connected."""
    await open_to_anyone(tv)
    bridge(tv).films = [FILM]
    air(tv).say(device="Sample iPhone")
    request = await asked(tv)
    assert air(tv).ended == 1 and request["will_pause"] == FILM
    assert request["sender"]["role"] == "guest" and "connect again" in request["note"]
    air(tv).say(session=song())  # what still arrives until it is gone is ignored
    assert tv.now is None
    air(tv).say(session=None, device=None)
    air(tv).say(device="Sample iPhone")  # the phone tries again by itself: one question is enough
    await settle(tv)
    assert len(tv.requests) == 1 and air(tv).ended == 2
    air(tv).say(device=None)
    tv.decide_request(tv.owner(), request["request_id"], "play_now")
    await settle(tv)
    assert bridge(tv).log == [] and bridge(tv).films == [FILM]  # until it is there again
    air(tv).say(device="Sample iPhone")
    air(tv).say(session=song())
    await settle(tv)
    assert tv.now["player"]["id"] == "airplay" and calls(tv) == [("take", False)]


async def test_open_airplay_asks_before_it_takes_the_tv_from_a_mirror(tv):
    alex = await trusted(tv)
    await open_to_anyone(tv)
    await tv.mirror_start(alex, mirror_body())
    air(tv).say(device="Sample iPhone")
    assert (await asked(tv))["will_pause"] == "a phone’s screen"
    assert air(tv).ended == 1 and tv.mirror["kind"] == "webrtc"


async def test_open_airplay_that_is_refused_leaves_the_cast_alone(tv):
    alex = await trusted(tv)
    await open_to_anyone(tv)
    await cast(tv, alex, YT)
    await settle(tv)
    air(tv).say(session=AirPlaySession("a-9", "screen"))  # no name, and already a picture
    request = await asked(tv)
    assert request["sender"]["name"] == "AirPlay" and request["will_pause"] == "Alpine Light"
    tv.decide_request(tv.owner(), request["request_id"], "decline")
    await settle(tv)
    air(tv).say(session=AirPlaySession("a-10", "screen"))
    await settle(tv)
    assert not tv.requests and air(tv).ended == 2  # refused for a while, without asking again
    assert tv.now["media"]["title"] == "Alpine Light" and tv.mirror is None and bridge(tv).log == []


async def test_open_airplay_on_a_free_tv_just_plays(tv, monkeypatch):
    await open_to_anyone(tv)
    air(tv).say(device="Sample iPhone")
    air(tv).say(session=song())
    assert tv.now is None  # what plays is being looked up
    await settle(tv)
    assert tv.now["player"]["id"] == "airplay" and not tv.requests
    air(tv).say(session=None, device=None)
    await settle(tv)
    air(tv).say(device="Sample iPhone")
    air(tv).say(device=None)  # gone before the answer
    await settle(tv)
    assert tv.now is None
    tv.registry.sound_output = None
    air(tv).say(session=song())
    assert tv.now["player"]["id"] == "airplay"
