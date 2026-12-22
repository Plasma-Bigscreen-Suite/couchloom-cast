"""RoomControl against a fake Couchloom Remote on a private bus."""

import pytest

from couchloom_integrations.bus import SessionBus
from couchloom_integrations.remote import RemoteRoomControl
from couchloom_integrations.testing import FakeRemote, RealBusRefused
from couchloom_integrations.testing.fakes import Tv


async def room(private_bus, tv=None, navigation=True, **options):
    fake = await FakeRemote(tv or Tv(), navigation=navigation).start(private_bus.address)
    control = RemoteRoomControl(SessionBus(private_bus.address), settle_s=0.3, poll_s=0.05, **options)
    return fake, control


async def test_fakes_refuse_a_bus_that_is_not_private(private_bus):
    with pytest.raises(RealBusRefused):
        await FakeRemote().start("unix:path=/run/user/1000/bus")


async def test_state_is_read_from_the_properties(private_bus):
    fake, control = await room(private_bus, Tv(power="standby", source="other"))
    state = await control.state()
    assert (state.cec_connected, state.tv_power, state.active_source) == (True, "standby", False)
    assert state.volume.mode == "step" and state.volume.level is None
    assert state.volume.target == "TV or audio system"
    fake.stop()


async def test_configured_volume_target_name_wins(private_bus):
    fake, control = await room(private_bus, volume_target="Living Room speaker")
    assert (await control.state()).volume.target == "Living Room speaker"
    fake.stop()


async def test_cec_disconnected_wakes_nothing(private_bus):
    fake, control = await room(private_bus, Tv(connected=False, power="unknown", source="unknown"))
    result = await control.wake_and_select()
    assert not result.ok and result.problem.code == "player_unreachable"
    assert "CEC" in result.problem.message
    assert fake.tv.calls == []
    state = await control.state()
    assert not state.cec_connected and state.volume.mode == "none"
    assert (await control.volume("volume_up")).problem.code == "player_unreachable"
    assert fake.tv.calls == []
    fake.stop()


async def test_already_on_and_active_is_a_no_op(private_bus):
    fake, control = await room(private_bus, Tv(power="on", source="self"))
    assert (await control.wake_and_select()).ok
    assert fake.tv.calls == []
    fake.stop()


async def test_standby_wakes_and_switches_once(private_bus):
    fake, control = await room(private_bus, Tv(power="standby", source="other"))
    assert (await control.wake_and_select()).ok
    assert fake.tv.calls == ["PowerOn", "MakeActiveSource"]
    fake.stop()


async def test_on_but_other_input_only_switches(private_bus):
    fake, control = await room(private_bus, Tv(power="on", source="other"))
    assert (await control.wake_and_select()).ok
    assert fake.tv.calls == ["MakeActiveSource"]
    fake.stop()


async def test_retries_are_bounded(private_bus):
    fake, control = await room(
        private_bus, Tv(power="standby", source="other", wakes=False, switches=False), attempts=3
    )
    result = await control.wake_and_select()
    assert not result.ok and result.problem.code == "timeout"
    assert fake.tv.calls == ["PowerOn", "MakeActiveSource"] * 3
    fake.stop()


async def test_step_only_volume(private_bus):
    fake, control = await room(private_bus)
    for action in ("volume_up", "volume_down", "mute"):
        assert (await control.volume(action)).ok
    assert fake.tv.calls == ["VolumeUp", "VolumeDown", "Mute"]
    for action in ("volume_set", "unmute", "anything"):
        result = await control.volume(action, 0.5)
        assert result.problem.code == "unsupported"
    assert fake.tv.calls == ["VolumeUp", "VolumeDown", "Mute"]
    fake.stop()


async def test_power_off_only_when_not_in_standby(private_bus):
    fake, control = await room(private_bus, Tv(power="standby"))
    assert (await control.power_off()).ok and fake.tv.calls == []
    fake.tv.power = "on"
    assert (await control.power_off()).ok and fake.tv.calls == ["Standby"]
    fake.stop()


async def test_key_allow_list(private_bus):
    fake, control = await room(private_bus)
    for key in ("up", "down", "left", "right", "ok", "back", "home"):
        assert (await control.key(key)).ok
    for key in ("power", "KEY_POWER", "volume_up", "", "ok; rm -rf /", "tx 10:36"):
        assert (await control.key(key)).problem.code == "unsupported"
    assert fake.tv.calls == [f"Press {k}" for k in ("up", "down", "left", "right", "ok", "back", "home")]
    assert not any(call.startswith("SendCec") for call in fake.tv.calls)
    fake.stop()


async def test_keys_need_the_navigation_interface(private_bus):
    fake, control = await room(private_bus, navigation=False)
    result = await control.key("ok")
    assert result.problem.code == "unsupported"
    assert fake.tv.calls == []
    assert (await control.state()).volume.target is None  # an unpatched Remote has no VolumeTarget
    fake.stop()


async def test_text_is_never_typed_without_a_focused_field(private_bus):
    fake, control = await room(private_bus)
    assert await control.text_entry_active() is False
    assert (await control.text("hello")).problem.code == "unsupported"
    assert fake.tv.calls == []
    fake.stop()


async def test_no_remote_on_the_bus(private_bus):
    control = RemoteRoomControl(SessionBus(private_bus.address))
    state = await control.state()
    assert not state.cec_connected and state.volume.mode == "none"
    assert (await control.wake_and_select()).problem.code == "player_unreachable"
    assert (await control.key("ok")).problem.code == "unsupported"


async def test_no_session_bus_at_all():
    control = RemoteRoomControl(SessionBus(None))
    assert (await control.state()).tv_power == "unknown"
    assert not (await control.wake_and_select()).ok


@pytest.mark.parametrize(
    ("tv", "message"),
    [
        (Tv(power="standby", source="other", refuses=("PowerOn",)), "did not accept PowerOn"),
        (Tv(power="on", source="other", refuses=("MakeActiveSource",)), "did not accept MakeActiveSource"),
    ],
)
async def test_a_refused_wake_step_stops_there(private_bus, tv, message):
    fake, control = await room(private_bus, tv)
    result = await control.wake_and_select()
    assert result.problem.code == "player_unreachable" and message in result.problem.message
    assert fake.tv.calls == [message.split()[-1]]  # nothing after the refused step
    fake.stop()


async def test_remote_going_away_while_waking(private_bus):
    tv = Tv(power="standby", source="other")

    def vanish(member):
        if member == "MakeActiveSource":
            tv.readable = False

    tv.on_call = vanish
    fake, control = await room(private_bus, tv)
    result = await control.wake_and_select()
    assert (result.problem.code, result.problem.message) == (
        "player_unreachable",
        "Couchloom Remote went away",
    )
    fake.stop()


async def test_cec_lost_while_waking(private_bus):
    tv = Tv(power="standby", source="other")

    def unplug(member):
        if member == "MakeActiveSource":
            tv.connected = False

    tv.on_call = unplug
    fake, control = await room(private_bus, tv)
    result = await control.wake_and_select()
    assert result.problem.message == "HDMI-CEC was disconnected"
    assert fake.tv.calls == ["PowerOn", "MakeActiveSource"]  # no retry without CEC
    fake.stop()


async def test_power_off_failures(private_bus):
    fake, control = await room(private_bus, Tv(power="on", refuses=("Standby",)))
    result = await control.power_off()
    assert result.problem.message == "Couchloom Remote did not accept Standby"
    fake.tv.connected = False
    assert (await control.power_off()).problem.message == "HDMI-CEC is not connected"
    fake.stop()
    assert (await control.power_off()).problem.message == "Couchloom Remote is not running"
    assert fake.tv.calls == ["Standby"]


async def test_volume_failures(private_bus):
    fake, control = await room(private_bus, Tv(refuses=("Mute",)))
    assert (await control.volume("mute")).problem.message == "Couchloom Remote did not accept Mute"
    fake.stop()
    assert (await control.volume("volume_up")).problem.message == "Couchloom Remote is not running"


async def test_keys_follow_what_remote_offers(private_bus):
    fake, control = await room(private_bus, Tv(keys=["up", "down"], refuses=("Press",)))
    result = await control.key("home")
    assert result.problem.message == "Couchloom Remote does not offer this key"
    result = await control.key("up")
    assert (result.problem.code, result.problem.message) == (
        "player_unreachable",
        "Couchloom Remote did not accept the key",
    )
    assert fake.tv.calls == ["Press up"]
    fake.stop()


async def test_a_tv_that_switches_on_the_last_attempt(private_bus):
    tv = Tv(power="on", source="other", switches=False)

    def third_time_lucky(member):
        tv.switches = tv.calls.count("MakeActiveSource") == 3

    tv.on_call = third_time_lucky
    fake, control = await room(private_bus, tv, attempts=3)
    assert (await control.wake_and_select()).ok
    assert fake.tv.calls == ["MakeActiveSource"] * 3
    fake.stop()
