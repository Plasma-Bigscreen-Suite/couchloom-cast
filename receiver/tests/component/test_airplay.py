"""AirPlay in the receiver: the access setting, the PIN on the TV, and an iPhone's session as part of
what plays, against a scripted AirPlay connection."""

from __future__ import annotations

import json
import uuid
from dataclasses import replace

import pytest
from couchloom_protocol import schemas
from couchloom_protocol.fixtures import fixture_dir, load_fixture
from couchloom_protocol.ports import (
    AirPlayHealth,
    AirPlayReceiver,
    AirPlaySession,
    AirPlayState,
    ServiceStatus,
)

from couchloom_receiver.config import Settings
from couchloom_receiver.util import ApiError

from ..conftest import COAST, YT, cast, fakes_of, guest, make_receiver, pair, settle, trust
from .test_local_extras import FakeCoordinator

PNG = b"\x89PNG\r\n\x1a\n-cover"


class ScriptedAirPlay:
    """Stands in for the media plugin's connection; ``say`` is news from the program."""

    id = "airplay"

    def __init__(self, bundled: bool = True) -> None:
        self.bundled = bundled
        self.configured: list[dict[str, str]] = []
        self.state = AirPlayState(available=True)
        self.password: str | None = None
        self.ended = self.closed = 0
        self.broken = False
        self.listeners: list = []

    def airplay_state(self) -> AirPlayState:
        return self.state

    def password_set(self) -> bool:
        return self.password is not None

    def subscribe(self, listener):
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener)

    def say(self, **changes) -> None:
        self.state = replace(self.state, **changes)
        for listener in list(self.listeners):
            listener(self.state)

    async def end_session(self) -> None:
        self.ended += 1
        self.say(session=None, pin=None)

    async def close(self) -> None:
        self.closed += 1

    async def status(self) -> ServiceStatus:
        return ServiceStatus(self.id, "AirPlay", "connected" if self.state.visible else "off")

    test = disconnect = status

    async def configure(self, values) -> ServiceStatus:
        if self.broken:
            raise OSError
        self.configured.append(dict(values))
        self.password = values.get("password", self.password)
        on = values["enabled"] == "true"
        self.say(running=on, visible=on, session=self.state.session if on else None)
        return await self.status()

    def describe(self):
        return {"fields": []}


def screen(**changes) -> AirPlaySession:
    return AirPlaySession(**{"session_id": "a-1", "kind": "screen", "device": "Sample iPhone", **changes})


def song(**changes) -> AirPlaySession:
    return screen(**{"session_id": "a-2", "kind": "audio", **changes})


@pytest.fixture
async def tv(paths):
    receiver, _ = make_receiver(paths)
    receiver.registry.add_connection(ScriptedAirPlay())
    await receiver.start()
    await settle(receiver)
    receiver.settings.set("history.enabled", True)
    yield receiver
    await receiver.stop()


def air(rx) -> ScriptedAirPlay:
    return rx.registry.connections["airplay"]


def shot(rx, viewer=None) -> dict:
    snap = json.loads(json.dumps(rx.snapshot(viewer or rx.owner())))
    schemas.SNAPSHOT.validate(snap)
    return snap


async def trusted(rx):
    alex, _ = await pair(rx)
    return trust(rx, alex, interrupt="play_now")


def stop_body(rx, action="stop"):
    return {"command_id": uuid.uuid4().hex, "item_id": rx.now["item_id"], "action": action}


# -- settings and state --------------------------------------------------------------------------------


async def test_it_works_without_setting_anything_up(tv):
    assert isinstance(air(tv), AirPlayReceiver)
    assert air(tv).configured == [{"enabled": "true", "access": "pin"}]
    assert shot(tv)["receiver"]["airplay"] == {
        "enabled": True,
        "reachable": True,
        "name": "Living Room TV",
        "access": "pin",
        "available": True,
        "running": True,
        "reason": None,
        "password_set": False,
        "active": False,
    }
    info = tv.info()
    schemas.INFO.validate(info)
    assert info["airplay"]["running"] and not {"active", "password_set"} & set(info["airplay"])
    visitor, _ = await guest(tv)
    assert shot(tv, visitor)["receiver"]["airplay"] == {"enabled": False, "reachable": False, "name": None}
    air(tv).say(visible=False, reason="port_in_use")
    state = shot(tv)["receiver"]["airplay"]
    assert not state["reachable"] and state["reason"] == "port_in_use"


async def test_a_choice_made_before_stays(paths):
    paths.create()
    stored = paths.config_dir / "settings.json"
    stored.write_text(json.dumps({"airplay.enabled": False}))  # from before there was a program
    receiver, _ = make_receiver(paths)
    receiver.registry.add_connection(ScriptedAirPlay())
    await receiver.start()
    await settle(receiver)
    assert receiver.settings["airplay.enabled"] is True
    await receiver.settings_set("airplay.enabled", False)
    assert air(receiver).configured[-1]["enabled"] == "false"
    assert shot(receiver)["receiver"]["airplay"]["reason"] is None
    assert receiver.info()["airplay"]["name"] is None
    await receiver.stop()
    assert air(receiver).closed == 1 and not air(receiver).listeners
    again, _ = make_receiver(paths)
    again.registry.add_connection(ScriptedAirPlay())
    await again.start()
    await settle(again)
    assert again.settings["airplay.enabled"] is False  # turned off by a person: stays off
    await again.stop()
    stored.write_text("[]")
    assert Settings(stored).stored == set()


async def test_not_bundled_stays_off(paths):
    receiver, _ = make_receiver(paths)
    receiver.registry.add_connection(ScriptedAirPlay(bundled=False))
    await receiver.start()
    await settle(receiver)
    assert air(receiver).configured == [{"enabled": "false", "access": "pin"}]
    await receiver.stop()


async def test_changing_the_access(tv):
    await tv.settings_set("airplay.access", "anyone")
    assert air(tv).configured[-1] == {"enabled": "true", "access": "anyone"}
    out = await tv.connection_call("airplay", "configure", {"access": "password", "password": "Sofa-12!"})
    assert out["state"] == "connected" and tv.settings["airplay.access"] == "password"
    assert air(tv).configured[-1]["password"] == "Sofa-12!"
    snap = shot(tv)
    assert snap["receiver"]["airplay"]["password_set"] and "Sofa-12!" not in json.dumps(snap)
    for values in ({"access": "everyone"}, {"password": "short"}):
        with pytest.raises(ApiError) as error:
            await tv.connection_call("airplay", "configure", values)
        assert error.value.code == "invalid_request"
    await tv.connection_call("airplay", "disconnect")
    assert tv.settings["airplay.enabled"] is False
    air(tv).broken = True
    with pytest.raises(ApiError) as error:
        await tv.connection_call("airplay", "configure", {"enabled": "true"})
    assert error.value.code == "unavailable"


async def test_a_change_asks_before_disconnecting_someone(tv):
    air(tv).say(session=screen())
    for change in (
        lambda **force: tv.settings_set("airplay.access", "anyone", **force),
        lambda **force: tv.connection_call("airplay", "configure", {"enabled": "false"}, **force),
    ):
        before = len(air(tv).configured)
        with pytest.raises(ApiError) as error:
            await change()
        assert error.value.code == "conflict" and len(air(tv).configured) == before
        await change(force=True)
        assert len(air(tv).configured) == before + 1
    await tv.settings_set("airplay.enabled", False)  # nothing changes: nothing to ask


async def test_a_new_name_waits_for_the_phone_to_leave(tv, rx):
    await tv.settings_set("tv.name", "Den TV")
    await settle(tv)
    before = len(air(tv).configured)
    air(tv).say(session=screen())
    await tv.settings_set("tv.name", "Sofa TV")
    await settle(tv)
    assert len(air(tv).configured) == before
    air(tv).say(session=None)
    await settle(tv)
    assert len(air(tv).configured) == before + 1
    await rx.settings_set("tv.name", "Other TV")  # a connection without sessions
    del rx.registry.connections["airplay"]  # and none at all
    await rx.settings_set("airplay.enabled", True)
    assert rx.snapshot(rx.owner())["receiver"]["airplay"]["enabled"] is True


# -- the PIN -------------------------------------------------------------------------------------------


async def test_the_pin_is_shown_to_the_tv_only(tv):
    alex = await trusted(tv)
    air(tv).say(pin="0420")
    snap = shot(tv)
    assert snap["airplay_pin"]["pin"] == "0420" and "expires" not in snap["airplay_pin"]
    assert snap["surface"] == {"kind": "airplay_pin", "id": snap["airplay_pin"]["pin_id"]}
    assert "0420" not in json.dumps(tv.snapshot(alex))
    tv.airplay.close_pin("ap-other")
    assert shot(tv)["airplay_pin"] is not None
    air(tv).say(pin=None, session=screen())
    snap = shot(tv)
    assert snap["airplay_pin"] is None and snap["surface"]["kind"] == "mirror"


async def test_the_pin_goes_after_two_minutes(tv):
    air(tv).say(pin="0420")
    tv.airplay.sweep(tv.clock.time() + 119)
    assert tv.airplay.pin is not None
    tv.airplay.sweep(tv.clock.time() + 121)
    assert tv.airplay.pin is None and shot(tv)["surface"] is None
    air(tv).say(reason=None)  # the same PIN is not shown again
    assert tv.airplay.pin is None


# -- a picture -----------------------------------------------------------------------------------------


async def test_mirroring_interrupts_and_what_played_goes_on(tv):
    alex = await trusted(tv)
    await tv.settings_set("cast.after", "resume")
    await cast(tv, alex, YT)
    await settle(tv)
    player = fakes_of(tv).players["vacuumtube"]
    air(tv).say(session=screen())
    await settle(tv)
    snap = shot(tv)
    now, mirror = snap["now_playing"], snap["mirror"]
    assert now["player"]["id"] == "airplay" and now["media"]["title"] == "Screen mirroring"
    assert now["status"] == "playing" and now["capabilities"] == ["stop"] and now["live"]
    assert (mirror["kind"], mirror["content"], mirror["state"]) == ("airplay", "screen", "live")
    assert mirror["sender"]["name"] == "Sample iPhone" and snap["surface"]["kind"] == "mirror"
    assert player.controls[-1][0] == "pause" and snap["queue"]["items"][0]["media"]["title"] == "Alpine Light"
    assert tv.busy_reason() == "mirroring"
    air(tv).say(session=screen(kind="video", device=None))
    snap = shot(tv)
    assert snap["mirror"]["content"] == "video" and snap["now_playing"]["item_id"] == now["item_id"]
    assert snap["now_playing"]["media"]["title"] == "Video from an app"
    air(tv).say(session=screen(kind="video", paused=True))
    assert shot(tv)["now_playing"]["status"] == "paused"
    air(tv).say(session=None)
    await settle(tv)
    snap = shot(tv)
    assert snap["mirror"] is None and snap["surface"] is None
    assert snap["now_playing"]["media"]["title"] == "Alpine Light" and len(player.opens) == 2
    assert not [r for r in tv.history_list(tv.owner())["items"] if r["player"] == "AirPlay"]


async def test_any_paired_phone_stops_it(tv):
    alex, _ = await pair(tv)
    air(tv).say(session=screen(device=None))
    assert tv.mirror["sender"]["name"] == "AirPlay"
    air(tv).say(session=screen())  # its name comes a moment later
    assert tv.mirror["sender"]["name"] == tv.now["sender"]["name"] == "Sample iPhone"
    await tv.mirror_stop(alex, "a-1")
    await settle(tv)
    assert tv.now is None and tv.mirror is None and air(tv).ended == 1
    air(tv).say(session=screen(session_id="a-3"))
    await tv.control(alex, stop_body(tv))
    await settle(tv)
    assert tv.now is None and tv.mirror is None and air(tv).ended == 2 and tv.paused_reason == "stopped"
    air(tv).say(session=screen(session_id="a-4"))
    for action, code in (("pause", "unsupported"), ("volume_set", "unsupported")):
        with pytest.raises(ApiError) as error:
            await tv.control(alex, stop_body(tv, action))
        assert error.value.code == code
    assert (await tv.airplay.control("pause", None, None)).problem.code == "unsupported"
    await tv.queue_skip(trust(tv, alex, interrupt="play_now"))
    await settle(tv)
    assert tv.now is None and air(tv).ended == 3


async def test_home_leaves_the_app_before_where_it_is(tv):
    """`restore_focus: false` from the TV app means the same for an iPhone as for a phone."""
    coordinator = FakeCoordinator()
    tv.registry.set_surface_coordinator(coordinator)
    for n, restore in enumerate((True, False)):
        air(tv).say(session=screen(session_id=f"a-{n}"))
        await settle(tv)
        # a mirror like any other for the bridge, the focus and the screen saver
        assert coordinator.calls[-1][:2] == ("opening", "mirror")
        await tv.mirror_stop(tv.owner(), f"a-{n}", restore_focus=restore)
        await settle(tv)
        assert coordinator.calls[-1][:2] == ("closed", "mirror") and coordinator.calls[-1][3] is restore
        assert tv.mirror is None and air(tv).ended == n + 1


async def test_nothing_is_claimed_about_an_airplay_picture(tv):
    air(tv).say(session=screen())
    mirror = shot(tv)["mirror"]
    assert mirror["width"] is None and not {"audio", "stalled", "window"} & set(mirror)
    with pytest.raises(ApiError) as error:
        await tv.mirror_stats(tv.owner(), "a-1")
    assert error.value.code == "unavailable"


async def test_news_of_a_stopped_session_is_ignored(tv):
    source = air(tv)

    async def slow():
        source.ended += 1

    source.end_session = slow
    source.say(session=screen())
    await tv.mirror_stop(tv.owner(), "a-1")
    source.say(session=screen(paused=True))
    assert tv.now is None and tv.mirror is None
    source.say(session=None)
    source.say(session=screen(session_id="a-5"))
    assert tv.now["player"]["id"] == "airplay"


async def test_a_cast_asks_or_takes_over(tv):
    alex, _ = await pair(tv)
    air(tv).say(session=screen())
    asked = await cast(tv, alex, YT)
    assert asked["status"] == "awaiting_approval"
    assert next(iter(tv.requests.values()))["will_pause"] == "Screen mirroring"
    tv.decide_request(tv.owner(), asked["request_id"], "play_now")
    await settle(tv)
    snap = shot(tv)
    assert snap["now_playing"]["media"]["title"] == "Alpine Light" and snap["mirror"] is None
    assert snap["queue"]["items"] == [] and air(tv).ended == 1  # AirPlay never goes to the queue


async def test_the_first_to_mirror_keeps_the_screen(tv):
    alex, _ = await pair(tv)
    started = await tv.mirror_start(alex, {"command_id": uuid.uuid4().hex})
    air(tv).say(session=screen())
    await settle(tv)
    assert tv.mirror["mirror_id"] == started["mirror_id"] and air(tv).ended == 1 and tv.now is None
    await tv.mirror_stop(alex, started["mirror_id"])
    air(tv).say(session=screen())
    with pytest.raises(ApiError) as error:
        await tv.mirror_start(alex, {"command_id": uuid.uuid4().hex})
    assert error.value.code == "conflict"


# -- music ---------------------------------------------------------------------------------------------


async def test_music_with_details_and_history(tv):
    alex = await trusted(tv)
    air(tv).say(session=song())
    now = shot(tv)["now_playing"]
    assert now["media"]["title"] == "AirPlay audio" and now["media"]["type"] == "music_track"
    playing = song(
        title="North Light", artist="Sample Band", album="Coast", artwork=PNG, position=10.0, duration=200.0
    )
    air(tv).say(session=playing)
    now = shot(tv)["now_playing"]
    assert (now["media"]["title"], now["media"]["subtitle"]) == ("North Light", "Sample Band · Coast")
    assert (now["position"], now["duration"], now["rate"]) == (10.0, 200.0, 1.0)
    assert shot(tv)["mirror"] is None and tv.busy_reason() == "playing"
    opaque = now["media"]["artwork"].rsplit("/", 1)[1]
    assert await tv.art_fetch(alex, opaque) == (PNG, "image/png")
    assert all(row[1] != "airplay" for row in tv.art.export())
    revision = tv.revision
    air(tv).say(session=replace(playing, position=10.4))  # as expected: nobody needs to hear it
    assert tv.revision == revision
    air(tv).say(session=replace(playing, position=60.0))
    assert shot(tv)["now_playing"]["position"] == 60.0
    air(tv).say(session=replace(playing, position=60.0, paused=True))
    assert shot(tv)["now_playing"]["rate"] == 0.0
    second = song(title="Harbour", artwork=b"\xff\xd8\xffjpeg")
    air(tv).say(session=second)
    rows = tv.history_list(tv.owner())["items"]
    assert [r["title"] for r in rows] == ["Harbour", "North Light"] and rows[0]["player"] == "AirPlay"
    with pytest.raises(ApiError) as error:
        await tv.history_replay(tv.owner(), rows[0]["history_id"])
    assert "from the iPhone" in str(error.value)
    tv.art.cache.clear()
    with pytest.raises(ApiError) as error:
        await tv.art_fetch(alex, opaque)
    assert error.value.code == "not_found"
    await cast(tv, alex, COAST)
    await settle(tv)
    assert shot(tv)["now_playing"]["media"]["title"] == "Coast by Rail" and not tv.queue


async def test_a_private_session_keeps_airplay_out_of_history(tv):
    alex, _ = await pair(tv)
    tv.set_private(alex, True)
    air(tv).say(session=song(title="North Light"))
    assert tv.history_list(tv.owner())["items"] == []


async def test_from_music_to_the_whole_screen(tv):
    air(tv).say(session=song(title="North Light"))
    first = tv.now
    air(tv).say(session=screen(session_id="a-2"))
    assert tv.now is not first and tv.now["media"]["type"] == "mirror" and tv.queue == []
    assert tv.command_status(tv.owner(), first["command_id"])["status"] == "ended"


async def test_a_restart_does_not_bring_it_back(paths):
    receiver, _ = make_receiver(paths)
    receiver.registry.add_connection(ScriptedAirPlay())
    await receiver.start()
    air(receiver).say(session=screen())
    command = receiver.now["command_id"]
    receiver.airplay.close = _nothing  # as when the machine loses power
    receiver.mirror = None
    await receiver.stop()
    again, _ = make_receiver(paths)
    await again.start()
    await settle(again)
    assert again.now is None and again.command_status(again.owner(), command)["status"] == "ended"
    await again.stop()


async def _nothing() -> None:
    return None


# -- how its program has been doing ----------------------------------------------------------------


async def test_the_owner_sees_how_the_program_does(tv):
    assert "health" not in shot(tv)["receiver"]["airplay"]  # this one did not say so far
    air(tv).say(health=AirPlayHealth(version="1.73.7", running_since=1_798_000_000.0))
    health = shot(tv)["receiver"]["airplay"]["health"]
    assert health == {
        "version": "1.73.7",
        "running_since": "2026-12-23T04:26:40Z",
        "checked_at": None,
        "restarts": 0,
        "last_exit": None,
    }
    events = []
    emit = tv._emit
    tv._emit = lambda name, *a, **k: (events.append(name), emit(name, *a, **k))
    air(tv).checked_at = 1_798_000_030.0  # a look that found it working is no news for everyone
    assert shot(tv)["receiver"]["airplay"]["health"]["checked_at"] == "2026-12-23T04:27:10Z"
    assert not events
    ended = AirPlayHealth("1.73.7", None, 3, 1_798_000_040.0, "not_answering", -15)
    air(tv).say(running=False, reason="failing", health=ended)
    state = shot(tv)["receiver"]["airplay"]
    assert "receiver" in events and state["reason"] == "failing" and state["health"]["restarts"] == 3
    assert state["health"]["last_exit"] == {
        "at": "2026-12-23T04:27:20Z",
        "reason": "not_answering",
        "status": -15,
    }
    schemas.INFO.validate(tv.info())
    assert "health" not in tv.info()["airplay"]  # not for someone who has not signed in


async def test_the_log_is_read_over_the_connection(tv):
    with pytest.raises(ApiError) as refused:
        tv.airplay.log()
    assert refused.value.code == "unavailable"
    air(tv).airplay_log = lambda: {"lines": [(1_798_000_000.0, "UxPlay 1.73.7 started")], "left_out": 4}
    log = tv.airplay.log()
    schemas.validate("airplay_log", log)
    assert log["lines"] == [{"at": "2026-12-23T04:26:40Z", "text": "UxPlay 1.73.7 started"}]


async def test_a_sample_household_can_say_how_airplay_does(paths):
    """What the TV app's tests start the receiver with (``--fixture``)."""
    household = load_fixture("household-owner")
    sample = fixture_dir() / "responses" / "airplay-health.json"
    health = json.loads(sample.read_text(encoding="utf-8"))["value"]
    household["receiver"]["airplay"]["health"] = health
    rx, _ = make_receiver(paths)
    await rx.start()
    try:
        rx.load_fixture(household)
        view = rx.airplay.view()
        assert view["running"] and view["reachable"]
        assert view["health"] == {**health, "checked_at": None}  # nothing looks after a sample
        household["receiver"]["airplay"]["health"] = {**health, "running_since": None, "last_exit": None}
        rx.load_fixture(household)
        view = rx.airplay.view()
        assert not view["running"] and view["health"]["last_exit"] is None
    finally:
        await rx.stop()
