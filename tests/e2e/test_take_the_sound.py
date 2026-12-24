"""A film that has the TV's sound to itself, and casts that need it (CONTRACT section 15), through the
real receiver and the bridge's stand-in on a private bus. No sound output is opened anywhere; what
needs a real soundbar is in docs/DEVICE-TESTS.md."""

import asyncio
import uuid

import pytest

from harness.clients import ApiFailure
from test_airplay import PHONE, uxplay  # noqa: F401 - the fixture

MUSIC = "start audio connection, format ALAC 44100/16/2"


@pytest.fixture(autouse=True)
def sound_server(monkeypatch):
    monkeypatch.setenv("COUCHLOOM_E2E_SOUND", "1")


def begins(world):
    return [entry for entry in world.bridge.log if entry[0] == "Begin"]


def holds(world):
    """The interruptions for sound; a mirror's window has a guard of its own besides."""
    return sum(record["reason"] == "sound for a cast" for record in world.bridge.interruptions.values())


async def phone_of(world, *, trusted):
    phone = world.android()
    await phone.pair(world.ui)
    if trusted:
        [device] = await world.ui.call("devices.list")
        await world.ui.call(
            "devices.set_permission", device_id=device["device_id"], key="interrupt", value="play_now"
        )
    return phone


async def request(world):
    async def asked():
        state = await world.ui.state()
        return state if state["requests"] else None

    state = await world.until(asked)
    assert state["surface"]["kind"] == "incoming_cast"
    return state["requests"][0]


async def stop(world):
    item = (await world.ui.state())["now_playing"]["item_id"]
    await world.ui.call("control", action="stop", command_id=str(uuid.uuid4()), item_id=item)


async def ended(world):
    await world.until(lambda: not world.bridge.interruptions)


@pytest.mark.parametrize(("after", "state"), [("keep_paused", "paused"), ("resume", "playing")])
async def test_airplay_music_silences_the_film_and_the_setting_says_what_follows(world, uxplay, after, state):  # noqa: F811
    await world.ui.call("settings.set", key="cast.after", value=after)
    film = world.bridge.film()
    uxplay.say(PHONE, MUSIC)
    await world.until(lambda: not film["audio_open"])
    assert film["state"] == "paused"

    async def said():
        return (await world.ui.state())["sound"]

    assert await world.until(said) == {"output": "free", "apps": [], "message": None}
    await stop(world)
    await ended(world)
    assert film["state"] == state and (await world.ui.state())["sound"] is None


async def test_a_mirrored_phone_with_sound_and_one_without(world):
    phone = await phone_of(world, trusted=True)
    assert (await phone.get("/info"))["capabilities"]["mirror"]["audio"] is True
    film = world.bridge.film()
    started = await phone.post("/mirror", {"command_id": str(uuid.uuid4()), "audio": False})
    assert started["audio"] is False and film["audio_open"] and not begins(world)
    await phone.delete(f"/mirror/{started['mirror_id']}")
    started = await phone.post("/mirror", {"command_id": str(uuid.uuid4()), "audio": True})
    assert started["audio"] is True
    assert not film["audio_open"] and film["state"] == "paused"  # before the phone sends anything
    await phone.delete(f"/mirror/{started['mirror_id']}")
    await ended(world)
    assert film["state"] == "paused"


async def test_a_phone_that_must_ask_leaves_the_film_alone_until_it_is_allowed(world):
    phone = await phone_of(world, trusted=False)
    film = world.bridge.film()

    async def mirror():
        return await phone.post("/mirror", {"command_id": str(uuid.uuid4()), "audio": True})

    starting = asyncio.create_task(mirror())
    asked = await request(world)
    assert asked["will_pause"] == "Stremio TV" and asked["default_action"] == "decline"
    await world.ui.call("request.decide", request_id=asked["request_id"], decision="decline")
    with pytest.raises(ApiFailure) as refused:
        await starting
    assert refused.value.status == 403 and "not allowed at the TV" in str(refused.value)
    assert film["state"] == "playing" and film["audio_open"] and not begins(world)

    starting = asyncio.create_task(mirror())
    asked = await request(world)
    await world.ui.call("request.decide", request_id=asked["request_id"], decision="play_now")
    assert (await starting)["audio"] is True
    assert film["state"] == "paused" and not film["audio_open"]


async def test_a_guests_cast_asks_although_nobody_cast_the_film(world):
    film = world.bridge.film()
    await world.allow_browsers()
    jules = world.browser()
    await jules.join(world.ui, "Jules")
    link = world.sites.url("/alpine.mp4")
    sent = await jules.cast(world.tv_id, link, "play_now")
    asked = await request(world)
    assert asked["will_pause"] == "Stremio TV" and asked["sender"]["name"] == "Jules"
    await world.ui.call("request.decide", request_id=asked["request_id"], decision="decline")
    assert (await jules.wait_status(sent["command_id"], "declined"))["status"] == "declined"
    assert film["state"] == "playing" and film["audio_open"] and not begins(world)
    sent = await jules.cast(world.tv_id, link, "play_now")
    asked = await request(world)
    await world.ui.call("request.decide", request_id=asked["request_id"], decision="play_now")
    await jules.wait_status(sent["command_id"], "playing")
    assert (await world.ui.state())["now_playing"]["player"]["id"] == "direct"
    assert film["state"] == "paused" and not film["audio_open"]


async def test_open_airplay_asks_and_lets_the_phone_in_the_second_time(world, uxplay):  # noqa: F811
    await world.ui.call("settings.set", key="airplay.access", value="anyone")
    await uxplay.until_running(2)
    film = world.bridge.film()
    uxplay.say(PHONE, MUSIC)
    asked = await request(world)
    assert asked["media"]["title"] == "AirPlay" and "connect again" in asked["note"]
    await uxplay.until_running(3)  # the phone is off the TV while the TV asks
    assert film["state"] == "playing" and film["audio_open"] and not begins(world)
    await world.ui.call("request.decide", request_id=asked["request_id"], decision="play_now")
    uxplay.say(PHONE, MUSIC)
    await world.until(lambda: not film["audio_open"])
    assert (await world.ui.state())["now_playing"]["player"]["id"] == "airplay"


@pytest.mark.parametrize("after", ["keep_paused", "resume"])
async def test_a_receiver_that_dies_leaves_the_film_as_the_setting_says(world, uxplay, after):  # noqa: F811
    await world.ui.call("settings.set", key="cast.after", value=after)
    film = world.bridge.film()
    uxplay.say(PHONE, MUSIC)
    await world.until(lambda: not film["audio_open"])
    world.process.kill()  # the receiver this test started
    await ended(world)
    assert film["state"] == ("paused" if after == "keep_paused" else "playing")


@pytest.mark.parametrize("options", [{"release_audio"}, None], ids=["v0.14.0", "v0.13.1"])
async def test_an_older_bridge_still_leaves_the_film_paused(world, uxplay, options):  # noqa: F811
    world.bridge.begin_options = options
    film = world.bridge.film()
    uxplay.say(PHONE, MUSIC)
    await world.until(lambda: film["state"] == "paused")

    async def sound():
        return (await world.ui.state())["sound"]

    state = await world.until(sound)
    assert state["output"] == ("free" if options else "unknown")
    await stop(world)
    await ended(world)
    assert film["state"] == "paused"


async def test_a_film_that_does_not_let_go_is_reported(world, uxplay):  # noqa: F811
    world.bridge.film(closes=False)
    uxplay.say(PHONE, MUSIC)

    async def sound():
        return (await world.ui.state())["sound"]

    state = await world.until(sound)
    assert state["output"] == "busy" and state["apps"] == ["Stremio TV"]
    assert "did not let go" in state["message"] and "did not let go" in world.log()
    assert (await world.ui.state())["now_playing"]["player"]["id"] == "airplay"  # it plays all the same


async def test_two_casts_with_sound_keep_the_film_paused_until_both_are_over(world, uxplay):  # noqa: F811
    await world.ui.call("settings.set", key="cast.after", value="resume")
    phone = await phone_of(world, trusted=True)
    film = world.bridge.film()
    uxplay.say(PHONE, MUSIC)
    await world.until(lambda: holds(world) == 1)
    started = await phone.post("/mirror", {"command_id": str(uuid.uuid4()), "audio": True})
    assert holds(world) == 2
    await stop(world)
    await world.until(lambda: holds(world) == 1)
    assert film["state"] == "paused"
    await phone.delete(f"/mirror/{started['mirror_id']}")
    await ended(world)
    assert film["state"] == "playing"
