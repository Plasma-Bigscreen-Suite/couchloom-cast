"""Taking the sound output for a cast, against the bridge's interface on a private bus: today's
bridge, the two older kinds, and none."""

import json

import pytest

from couchloom_integrations import sound
from couchloom_integrations.bus import SessionBus
from couchloom_integrations.home_assistant import CastCore, CastService
from couchloom_integrations.settings import HomeAssistantSettings
from couchloom_integrations.sound import SoundOutput
from couchloom_integrations.testing import FakeBridge

OLDER = {"release_audio"}  # bridge v0.14.0
NEW = {"release_audio": True, "resume": False}


@pytest.fixture
async def bridge(private_bus):
    fake = await FakeBridge().start(private_bus.address)
    yield fake
    fake.stop()


@pytest.fixture
def output(private_bus):
    bus = SessionBus(private_bus.address)
    yield SoundOutput(bus, CastService(bus, CastCore(HomeAssistantSettings(), receiver=None)).ensure)
    bus.close()


def said(bridge, *members):
    return [entry for entry in bridge.log if entry[0] in members]


async def test_the_film_lets_go_and_stays_paused(bridge, output):
    film = bridge.film()
    assert await output.playing() == ("Stremio TV",)
    hold = await output.take(resume=False)
    assert (hold.output, hold.apps) == ("free", ())
    assert film["state"] == "paused" and film["audio_open"] is False
    assert bridge.log == [("Begin", "cast", "sound for a cast", NEW)]
    await output.release(hold, resume=False)
    assert film["state"] == "paused" and bridge.interruptions == {}
    assert bridge.log[1:] == [("End", hold.hold_id, {"resume": False})]


async def test_the_setting_at_the_end_wins(bridge, output):
    film = bridge.film()
    await output.release(await output.take(resume=False), resume=True)
    assert film["state"] == "playing"
    await output.release(await output.take(resume=True), resume=False)
    assert film["state"] == "paused"


async def test_a_crash_leaves_the_film_as_the_setting_said(bridge, output):
    for resume, state in ((False, "paused"), (True, "playing")):
        film = bridge.film()
        await output.take(resume=resume)
        output.bus.close()  # the receiver is gone, and its name with it
        async with sound.asyncio.timeout(5):
            while bridge.interruptions:
                await sound.asyncio.sleep(0.01)
        assert film["state"] == state


@pytest.mark.parametrize(("closes", "output_is"), [(False, "busy"), (None, "unknown")])
async def test_an_app_that_does_not_say_it_let_go(bridge, output, closes, output_is):
    bridge.film(closes=closes)
    hold = await output.take(resume=False)
    assert (hold.output, hold.apps) == (output_is, ("Stremio TV",))


async def test_one_that_still_holds_it_outweighs_one_that_cannot_tell(bridge, output):
    bridge.film(closes=None)
    bridge.film("vacuumtube", "VacuumTube", closes=False)
    bridge.film(None, "Sample player", closes=None)
    hold = await output.take(resume=False)
    assert hold.output == "busy" and hold.apps == ("Stremio TV", "VacuumTube", "Sample player")


async def test_a_paused_film_that_kept_the_output_open_lets_go_too(bridge, output):
    film = bridge.film()
    film["state"] = "paused"
    assert await output.playing() == ()
    hold = await output.take(resume=True)
    assert hold.output == "free" and film["audio_open"] is False
    await output.release(hold, resume=True)
    assert film["state"] == "paused"  # it did not play before: nothing starts it


async def test_a_bridge_without_resume_on_begin(bridge, output):
    """v0.14.0: the film is paused once more by command, so nothing resumes it after a crash."""
    bridge.begin_options = OLDER
    film = bridge.film()
    bridge.film(None, "Sample player", closes=None)  # no app to command: a gap the contract names
    hold = await output.take(resume=False)
    assert hold.options and hold.left_paused
    assert bridge.log == [
        ("Begin", "cast", "sound for a cast", {"release_audio": True}),
        ("Control", "pause", "stremio"),
    ]
    await output.release(hold, resume=True)  # changed meanwhile, but the film was taken back
    assert film["state"] == "paused" and bridge.log[-1] == ("End", hold.hold_id, {"resume": True})


async def test_a_bridge_without_resume_on_begin_when_the_film_may_go_on(bridge, output):
    bridge.begin_options = OLDER
    film = bridge.film()
    hold = await output.take(resume=True)
    assert not said(bridge, "Control") and not hold.left_paused
    await output.release(hold, resume=True)
    assert film["state"] == "playing"


async def test_a_bridge_without_options(bridge, output):
    """v0.13.1 and older: nothing confirms that the output is free."""
    bridge.begin_options = None
    film = bridge.film()
    hold = await output.take(resume=False)
    assert (hold.output, hold.apps, hold.options) == ("unknown", ("Stremio TV",), False)
    assert bridge.log == [("Begin", "cast", "sound for a cast"), ("Control", "pause", "stremio")]
    await output.release(hold, resume=False)
    assert film["state"] == "paused" and bridge.log[2:] == [("End", hold.hold_id)]


async def test_a_bridge_without_options_and_a_setting_that_changed(bridge, output):
    bridge.begin_options = None
    film = bridge.film()
    hold = await output.take(resume=True)
    assert not said(bridge, "Control")
    await output.release(hold, resume=False)  # its plain End would resume the film
    assert film["state"] == "paused"
    assert said(bridge, "Control", "End") == [("Control", "pause", "stremio"), ("End", hold.hold_id)]
    hold = await output.take(resume=True)
    assert (hold.output, hold.apps) == ("unknown", ())  # nothing played, and it cannot say more
    await output.release(hold, resume=False)
    assert len(said(bridge, "Control")) == 1


async def test_a_bridge_that_refuses_or_answers_nonsense(bridge, output, caplog):
    caplog.set_level("INFO")
    bridge.owners = ("glance",)
    assert await output.take(resume=False) is None
    assert "refused" in caplog.text
    bridge.begin_options = None
    assert await output.take(resume=False) is None  # nor the plain one
    bridge.owners, bridge.begin_options = ("cast",), {"release_audio", "resume"}
    for answer in ("not json", "[]", json.dumps({"players": []})):
        bridge.answer = answer
        assert await output.take(resume=False) is None


async def test_two_casts_hold_the_film_until_the_last_one_ends(bridge, output):
    film = bridge.film()
    first, second = await output.take(resume=True), await output.take(resume=True)
    await output.release(first, resume=True)
    assert film["state"] == "paused"
    await output.release(second, resume=True)
    assert film["state"] == "playing"
    first, second = await output.take(resume=True), await output.take(resume=True)
    await output.release(first, resume=False)  # one that says so is enough
    await output.release(second, resume=True)
    await output.release(second, resume=True)  # ended already: nothing happens
    assert film["state"] == "paused"


async def test_no_bridge_and_no_bus(output, monkeypatch):
    assert await output.playing() == () and await output.take(resume=False) is None
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    alone = SoundOutput(SessionBus())
    assert await alone.playing() == () and await alone.take(resume=False) is None
    await alone.release(sound.SoundHold("i1", "free"), resume=False)
