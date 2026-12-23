"""AirPlay through the real receiver, with a stand-in ``uxplay`` that prints what a test tells it
to (docs/TEST-PLAN.md): the PIN on the TV, a mirrored screen, music, Stop, and a cast in between.
No Apple device takes part; what needs one is in MATRIX.md."""

import sys

import pytest
from couchloom_integrations.testing import FakeAmbient, FakePortal

STAND_IN = """\
import os, sys, time
if sys.argv[1:] == ["-h"]:
    known = ["UxPlay 1.73.7: a stand-in"]
    known += "-n x", "-hls x", "-m x", "-pin[xxxx]", "-reg x", "-pw x", "-ca x", "-nofreeze x"
    sys.exit(print("\\n".join(known)))
here = os.path.dirname(os.path.abspath(sys.argv[0]))
with open(os.path.join(here, "runs"), "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")
open(os.path.join(here, "say"), "w").close()
print("Initialized server socket(s)", flush=True)
done, receiver = 0, os.getppid()
while os.getppid() == receiver:  # it does not outlive a receiver that a test kills
    with open(os.path.join(here, "say")) as f:
        lines = f.read().split("\\n")[:-1]
    for line in lines[done:]:
        if line == "!crash":
            sys.exit(3)
        print(line, flush=True)
    done = len(lines)
    time.sleep(0.02)
"""
PHONE = "connection request from Sample iPhone (iPhone99,9) with deviceID = 02:00:00:00:00:01"
WATCH = "https://youtu.be/aLpInE1ight"


class Uxplay:
    def __init__(self, world):
        self.world, self.folder = world, world.root / "bin"
        script = self.folder / "uxplay"
        script.write_text(f"#!{sys.executable}\n{STAND_IN}")
        script.chmod(0o700)

    def runs(self):
        path = self.folder / "runs"
        return path.read_text().splitlines() if path.exists() else []

    def say(self, *lines):
        with open(self.folder / "say", "a") as f:
            f.write("".join(line + "\n" for line in lines))

    async def airplay(self):
        return (await self.world.ui.state())["receiver"]["airplay"]

    async def until_running(self, runs):
        async def check():
            return len(self.runs()) == runs and (await self.airplay())["running"]

        await self.world.until(check)


@pytest.fixture
async def uxplay(world):
    stand_in = Uxplay(world)
    await world.ui.call("settings.set", key="airplay.enabled", value=True)
    await stand_in.until_running(1)
    return stand_in


async def test_the_pin_the_mirrored_screen_and_stop_on_the_tv(world, uxplay):
    airplay = await uxplay.airplay()
    assert airplay["access"] == "pin" and "-pin" in uxplay.runs()[0]
    assert airplay["reachable"] is False  # no Avahi here: phones cannot find it, and it says so
    uxplay.say('*** CLIENT MUST NOW ENTER PIN = "0420" AS AIRPLAY PASSWORD')

    async def surface(kind):
        state = await world.ui.state()
        return state if (state["surface"] or {}).get("kind") == kind else None

    state = await world.until(lambda: surface("airplay_pin"))
    assert state["airplay_pin"]["pin"] == "0420"
    uxplay.say(PHONE, "raop_rtp_mirror starting mirroring")
    state = await world.until(lambda: surface("mirror"))
    assert state["airplay_pin"] is None and state["mirror"]["kind"] == "airplay"
    assert state["mirror"]["sender"]["name"] == "Sample iPhone"
    assert (await world.ui.call("update.status"))["busy"]  # no update in the middle of it
    await world.ui.call("mirror.stop", mirror_id=state["mirror"]["mirror_id"])
    state = await world.ui.state()
    assert state["mirror"] is None and state["now_playing"] is None and state["surface"] is None
    await uxplay.until_running(2)  # UxPlay cannot drop one phone: it starts again
    assert "0420" not in world.log() and "Sample iPhone" not in world.log()


async def test_an_iphone_ends_the_screen_saver_and_home_brings_no_app_back(world, uxplay):
    log = []
    ambient = await FakeAmbient(log).start(world.bus.address)
    portal = await FakePortal(log).start(world.bus.address)
    try:
        world.bridge.active_app = "stremio"
        uxplay.say(PHONE, "raop_rtp_mirror starting mirroring")
        await world.until(lambda: log == ["inhibit", "stop"])
        assert not ambient.showing
        await world.ui.call("mirror.stop", restore_focus=False)
        await world.until(lambda: log == ["inhibit", "stop", "release"])
        await world.until(lambda: not world.bridge.interruptions)
        assert (await world.ui.state())["surface"] is None
        assert not [entry for entry in world.bridge.log if entry[0] not in ("Guard", "Begin", "End")]
    finally:
        ambient.stop()
        portal.stop()


async def test_music_shows_what_plays_and_a_cast_takes_its_place(world, uxplay):
    phone = world.android()
    await phone.pair(world.ui)
    uxplay.say(
        PHONE, "start audio connection, format ALAC 44100/16/2",
        "=Audio Metadata=", "Title: North Light", "Artist: Sample", "",
    )  # fmt: skip

    async def playing(title):
        now = (await phone.get("/state"))["now_playing"]
        return now if now and now["media"]["title"] == title else None

    now = await world.until(lambda: playing("North Light"))
    assert now["player"]["id"] == "airplay" and now["capabilities"] == ["stop"]
    sent = await phone.cast(world.tv_id, WATCH, "play_now")
    waiting = await phone.wait_status(sent["command_id"], "awaiting_approval")  # as for any other cast
    assert (await uxplay.airplay())["active"]
    await world.ui.call("request.decide", request_id=waiting["request_id"], decision="play_now")
    await phone.wait_status(sent["command_id"], "playing")
    await uxplay.until_running(2)
    assert (await world.ui.state())["now_playing"]["command_id"] == sent["command_id"]


async def test_access_is_changed_with_a_phone_connected_only_when_forced(world, uxplay):
    uxplay.say(PHONE, "raop_rtp_mirror starting mirroring")

    async def active():
        return (await uxplay.airplay())["active"]

    await world.until(active)
    values = {"access": "password", "password": "sample-pass-1"}
    with pytest.raises(Exception, match="using AirPlay"):
        await world.ui.call("connections.configure", connection="airplay", values=values)
    assert len(uxplay.runs()) == 1
    await world.ui.call("connections.configure", connection="airplay", values=values, force=True)
    await uxplay.until_running(2)
    airplay = await uxplay.airplay()
    assert airplay["access"] == "password" and airplay["password_set"] and not airplay["active"]
    assert "sample-pass-1" not in "".join(uxplay.runs()) + world.log()


async def test_a_program_that_dies_comes_back_and_the_log_tells(world, uxplay):
    health = (await uxplay.airplay())["health"]
    assert (health["version"], health["restarts"], health["last_exit"]) == ("1.73.7", 0, None)
    uxplay.say(PHONE, "GStreamer error (audio): Sample iPhone at 192.168.1.20", "!crash")
    await uxplay.until_running(2)
    health = (await uxplay.airplay())["health"]
    assert health["restarts"] == 1 and health["running_since"]
    assert (health["last_exit"]["reason"], health["last_exit"]["status"]) == ("stopped", 3)
    log = await world.ui.call("airplay.log")
    text = "\n".join(line["text"] for line in log["lines"])
    assert "exit status 3" in text and text.count("UxPlay 1.73.7 started") == 2
    assert "uxplay: GStreamer error (audio): <name> at <address>" in text
    assert "Sample iPhone" not in text + world.log() and "192.168.1.20" not in text + world.log()
