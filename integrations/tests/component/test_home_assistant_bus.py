"""The Cast component on a private bus, read the way the patched bridge reads components."""

import asyncio
import copy
import json
from pathlib import Path

from couchloom_integrations.bus import SessionBus
from couchloom_integrations.home_assistant import (
    CastCore,
    CastService,
    HomeAssistantConnection,
    HomeAssistantPublisher,
)
from couchloom_integrations.settings import HomeAssistantSettings
from couchloom_integrations.testing import FakeBridge

FIXTURE = Path(__file__).resolve().parents[3] / "protocol" / "fixtures" / "household.json"


class Receiver:
    def __init__(self):
        self.submitted = []
        self.controlled = []

    async def submit(self, **kwargs):
        self.submitted.append(kwargs)
        return {"command_id": kwargs["command_id"], "status": "queued"}

    async def control(self, action):
        self.controlled.append(action)
        return {}


def household():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


async def settle(condition, within=2.0):
    for _ in range(int(within / 0.02)):
        if condition():
            return True
        await asyncio.sleep(0.02)
    return condition()


async def setup(private_bus, tmp_path, **settings):
    receiver = Receiver()
    service = CastService(
        SessionBus(private_bus.address), CastCore(HomeAssistantSettings(**settings), receiver)
    )
    publisher = HomeAssistantPublisher(service)
    bridge = await FakeBridge().start(private_bus.address)
    connection = HomeAssistantConnection(service, tmp_path / "config")
    return receiver, service, publisher, bridge, connection


async def test_bridge_sees_the_component_and_its_redacted_state(private_bus, tmp_path):
    _, service, publisher, bridge, _ = await setup(private_bus, tmp_path, enabled=True)
    await publisher.publish(household())
    assert service.owned
    state = await bridge.refresh_cast()
    assert state["component"] == "cast" and state["state"] == "playing" and state["queue_length"] == 3
    assert "Alex" not in json.dumps(state)
    bridge.stop()


async def test_private_session_reaches_home_assistant_without_metadata(private_bus, tmp_path):
    _, _, publisher, bridge, _ = await setup(private_bus, tmp_path, enabled=True)
    snapshot = household()
    snapshot["now_playing"] = {"private": True, "status": "playing"}
    await publisher.publish(snapshot)
    state = await bridge.refresh_cast()
    assert state["now_playing"] == {"private": True, "status": "playing"}
    assert "Alpine" not in json.dumps(bridge.components)
    bridge.stop()


async def test_no_feedback_loop(private_bus, tmp_path):
    receiver, _, publisher, bridge, _ = await setup(private_bus, tmp_path, enabled=True, allow_stop=True)
    snapshot = household()
    await publisher.publish(snapshot)
    # The first state is signalled once. The bridge reads it when the name appears and after the
    # signal: at most twice.
    assert await settle(lambda: bridge.state_changed == 1 and bridge.reads >= 1)
    await asyncio.sleep(0.2)
    reads, signals = bridge.reads, bridge.state_changed
    assert signals == 1 and reads <= 2
    # The same state again, and positions moving: nothing is signalled, nothing is re-read.
    for position in (735.0, 736.0, 737.0):
        later = copy.deepcopy(snapshot)
        later["now_playing"]["position"] = position
        await publisher.publish(later)
    await asyncio.sleep(0.2)
    assert (bridge.reads, bridge.state_changed) == (reads, signals)
    # Home Assistant stops: one command reaches the receiver; publishing the result signals once.
    reply = await bridge.cast("stop", id="ha-1")
    assert reply["ok"] and receiver.controlled == ["stop"]
    stopped = copy.deepcopy(snapshot)
    stopped["now_playing"] = None
    await publisher.publish(stopped)
    assert await settle(lambda: bridge.state_changed == signals + 1 and bridge.reads == reads + 1)
    await asyncio.sleep(0.3)
    assert bridge.state_changed == signals + 1
    assert bridge.reads == reads + 1
    assert receiver.controlled == ["stop"]  # reading state never commands anything
    assert receiver.submitted == []
    bridge.stop()


async def test_enqueue_over_the_bus_and_retry_is_deduplicated(private_bus, tmp_path):
    receiver, _, publisher, bridge, _ = await setup(private_bus, tmp_path, enabled=True)
    await publisher.publish(household())
    first = await bridge.cast("enqueue", id="ha-2", url="https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    again = await bridge.cast("enqueue", id="ha-2", url="https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert first == again and first["ok"]
    assert len(receiver.submitted) == 1 and receiver.submitted[0]["action"] == "queue"
    bridge.stop()


async def test_connection_status_and_configure(private_bus, tmp_path):
    _, service, publisher, bridge, connection = await setup(private_bus, tmp_path)
    assert (await connection.status()).state == "off"
    await publisher.publish(household())
    status = await connection.configure({"enabled": "true"})
    await bridge.refresh_cast()
    status = await connection.test()
    assert status.state == "connected", status
    bridge.clients = 0
    assert (await connection.status()).state == "error"
    assert (tmp_path / "config" / "home-assistant.json").exists()
    assert "secret" not in json.dumps(connection.describe()).lower() or connection.describe()["secrets"] == []
    assert (await connection.disconnect()).state == "off"
    assert service.core.view["enabled"] is False
    bridge.stop()


async def test_connection_without_bridge(private_bus, tmp_path):
    service = CastService(
        SessionBus(private_bus.address), CastCore(HomeAssistantSettings(enabled=True), Receiver())
    )
    connection = HomeAssistantConnection(service, tmp_path)
    status = await connection.test()
    assert status.state == "error" and "Bridge" in status.detail


async def test_unpatched_bridge_is_reported(private_bus, tmp_path):
    service = CastService(
        SessionBus(private_bus.address), CastCore(HomeAssistantSettings(enabled=True), Receiver())
    )
    bridge = await FakeBridge(patched=False).start(private_bus.address)
    status = await HomeAssistantConnection(service, tmp_path).test()
    assert status.state == "unsupported"
    bridge.stop()


async def test_a_second_receiver_does_not_take_the_name(private_bus, tmp_path, caplog):
    _, first, publisher, bridge, _ = await setup(private_bus, tmp_path, enabled=True)
    await publisher.publish(household())
    assert first.owned
    second = CastService(
        SessionBus(private_bus.address), CastCore(HomeAssistantSettings(enabled=True), Receiver())
    )
    assert await second.ensure() is False
    assert "org.bigscreen.Cast is taken" in caplog.text
    second.changed()  # not the owner: signals nothing
    assert (await bridge.refresh_cast())["state"] == "playing"  # still the first one answers
    bridge.stop()


async def test_a_bridge_started_later_reads_the_component_at_once(private_bus, tmp_path):
    service = CastService(
        SessionBus(private_bus.address), CastCore(HomeAssistantSettings(enabled=True), Receiver())
    )
    await HomeAssistantPublisher(service).publish(household())
    bridge = await FakeBridge().start(private_bus.address)
    assert bridge.reads == 1 and bridge.components["cast"]["state"] == "playing"
    bridge.stop()


async def test_an_unreadable_bridge_status_is_an_error(private_bus, tmp_path):
    from dbus_next.service import ServiceInterface, method

    from couchloom_integrations.testing.fakes import connect

    class Garbled(ServiceInterface):
        def __init__(self):
            super().__init__("org.bigscreen.Bridge.Status")

        @method()
        def Status(self) -> "s":
            return "{not json"

    peer = await connect(private_bus.address)
    peer.export("/org/bigscreen/Bridge", Garbled())
    await peer.request_name("org.bigscreen.Bridge")
    service = CastService(
        SessionBus(private_bus.address), CastCore(HomeAssistantSettings(enabled=True), Receiver())
    )
    status = await HomeAssistantConnection(service, tmp_path).status()
    assert (status.state, status.detail) == ("error", "Bigscreen Bridge sent an unreadable status")
    peer.disconnect()
