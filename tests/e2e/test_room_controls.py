"""Scenario 6, room controls and trust (docs/TEST-PLAN.md), through the real receiver.

The TV's power and input go through the fake Couchloom Remote on the private bus (never raw CEC);
Home Assistant sees Couchloom Cast through the fake Bigscreen Bridge as the ``cast`` component.
"""

import asyncio
import ssl

import aiohttp
import pytest
from couchloom_adapters.testing import fixtures as fx

from harness.clients import ApiFailure


async def paired(world, *, wake=False):
    phone = world.android()
    await phone.pair(world.ui)
    if wake:
        [device] = await world.ui.call("devices.list")
        await world.ui.call("devices.set_permission", device_id=device["device_id"], key="wake", value=True)
    return phone


def cec(world):
    return [c for c in world.remote.tv.calls if not c.startswith("Press")]


async def test_waking_the_tv_selects_its_input_and_is_a_no_op_when_already_there(world):
    world.remote.tv.power, world.remote.tv.source = "standby", "other"
    phone = await paired(world, wake=True)
    await phone.post("/remote/power", {"on": True})
    assert cec(world) == ["PowerOn", "MakeActiveSource"]
    await phone.post("/remote/power", {"on": True})  # already on and selected: nothing sent
    assert cec(world) == ["PowerOn", "MakeActiveSource"]
    assert not [c for c in world.remote.tv.calls if c.startswith("SendCec")]


async def test_waking_needs_the_permission_and_a_connected_adapter(world):
    phone = await paired(world)
    with pytest.raises(ApiFailure) as denied:
        await phone.post("/remote/power", {"on": True})
    assert denied.value.status == 403
    [device] = await world.ui.call("devices.list")
    await world.ui.call("devices.set_permission", device_id=device["device_id"], key="wake", value=True)
    world.remote.tv.connected = False
    with pytest.raises(ApiFailure) as unplugged:
        await phone.post("/remote/power", {"on": True})
    assert unplugged.value.code == "unavailable"
    assert cec(world) == []  # nothing is sent to an adapter that is not there


async def test_keys_are_the_closed_set_and_guests_have_none(world):
    phone = await paired(world)
    for key in ("up", "down", "left", "right", "ok", "back", "home"):
        await phone.post("/remote", {"key": key})
    await world.until(lambda: len([c for c in world.remote.tv.calls if c.startswith("Press")]) == 7)
    with pytest.raises(ApiFailure) as other:
        await phone.post("/remote", {"key": "KEY_POWER"})
    assert other.value.status == 400
    await world.allow_browsers()
    jules = world.browser()
    await jules.join(world.ui, "Jules")
    with pytest.raises(ApiFailure) as guest:
        await jules.post("/remote", {"key": "ok"})
    assert guest.value.status == 403
    with pytest.raises(ApiFailure):
        await phone.post("/remote/text", {"text": "hello"})  # no focused, authorized text field


async def test_home_assistant_sees_a_redacted_cast_and_may_only_do_what_the_owner_allows(world):
    phone = await paired(world)
    configured = await world.ui.call(
        "connections.configure", connection="home_assistant", values={"enabled": "true", "allow_stop": "true"}
    )
    assert configured["state"] == "connected", configured
    sent = await phone.cast(world.tv_id, fx.ALPINE_LINK, "play_now")
    await phone.wait_status(sent["command_id"], "playing", within=30)

    def view():
        state = world.bridge.components.get("cast") or {}
        return state if (state.get("now_playing") or {}).get("status") == "playing" else None

    state = await world.until(view, within=10)
    assert state["component"] == "cast" and state["enabled"] is True
    assert state["now_playing"]["title"] == fx.ALPINE_TITLE and state["now_playing"]["player"] == "vacuumtube"
    flat = repr(state)
    for secret in (sent["command_id"], phone.token, "Alex", world.tv_id, fx.ALPINE_ID):
        assert secret not in flat
    assert "stop" in state["capabilities"] and "control" not in state["capabilities"]
    assert "pause" not in state["controls"]

    # No feedback loop: playback progress changes no state and causes no read.
    reads = world.bridge.reads
    await asyncio.sleep(1.5)
    assert world.bridge.reads == reads

    refused = await world.bridge.cast("control", action="pause")
    assert refused["ok"] is False and refused["error"]["code"] == "unsupported"
    stopped = await world.bridge.cast("stop")
    assert stopped["ok"], stopped
    await world.until(lambda: world.apps.vacuumtube.media.get("state") == "idle")


async def test_a_private_session_shows_nothing_to_home_assistant(world):
    phone = await paired(world)
    await world.ui.call("connections.configure", connection="home_assistant", values={"enabled": "true"})
    await phone.put("/session/private", {"private": True})
    sent = await phone.cast(world.tv_id, fx.ALPINE_LINK, "play_now")
    await phone.wait_status(sent["command_id"], "playing", within=30)

    # The receiver publishes nothing of a private session: Home Assistant sees at most that one
    # plays, never what or for whom.
    await asyncio.sleep(2.0)
    seen = world.bridge.components["cast"]
    now = seen.get("now_playing")
    assert now is None or set(now) <= {"private", "status"}, seen
    for detail in (fx.ALPINE_TITLE, "vacuumtube", "Alex", sent["command_id"]):
        assert detail not in repr(seen)


async def test_history_can_be_deleted_and_revoked_credentials_stop_working(world):
    phone = await paired(world)
    await world.ui.call("settings.set", key="history.enabled", value=True)  # off until the owner turns it on
    sent = await phone.cast(world.tv_id, fx.ALPINE_LINK, "play_now")
    await phone.wait_status(sent["command_id"], "playing", within=30)

    async def history():
        return (await phone.get("/history")).get("items") or []

    rows = await world.until(history, within=10)
    assert rows[0]["media"]["title"] == fx.ALPINE_TITLE
    await phone.delete(f"/history/{rows[0]['history_id']}")
    assert all(
        r["history_id"] != rows[0]["history_id"] for r in (await phone.get("/history")).get("items") or []
    )

    [device] = await world.ui.call("devices.list")
    await world.ui.call("devices.revoke", device_id=device["device_id"])
    with pytest.raises(ApiFailure) as revoked:
        await phone.get("/state")
    assert revoked.value.status == 401


async def test_certificate_renewal_keeps_the_pin_and_a_new_identity_needs_pairing_again(world):
    phone = await paired(world)
    await world.ui.call("identity.renew")
    await phone.close()
    phone.session = None  # a new connection sees the renewed certificate
    assert (await phone.get("/session"))["role"] == "device"
    await world.ui.call("identity.rotate")
    await phone.close()
    phone.session = None
    with pytest.raises((ssl.SSLError, aiohttp.ClientError)):
        await phone.get("/session")
