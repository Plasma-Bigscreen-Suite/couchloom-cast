"""The test helpers other packages rely on: the private dbus-daemon and the suite fakes on it.

Each fake is driven over the bus the way the real client of that service talks to it, so a fake
that drifts from the interface it stands for fails here, not in a scenario far away.
"""

import json
import os
import stat

import pytest
from dbus_next import Message, MessageType
from dbus_next.service import ServiceInterface, method

from couchloom_integrations.testing import FakeBridge, FakeGlance, FakeRemote, PrivateBus, start_fakes
from couchloom_integrations.testing.fakes import BRIDGE, GLANCE, REMOTE, Tv, connect
from couchloom_integrations.testing.private_bus import is_private


async def raw(bus, destination, path, interface, member, signature="", body=None):
    return await bus.call(
        Message(
            destination=destination,
            path=path,
            interface=interface,
            member=member,
            signature=signature,
            body=body or [],
        )
    )


# The fake Couchloom Remote


async def test_a_name_is_owned_once(private_bus):
    first = await FakeRemote().start(private_bus.address)
    with pytest.raises(RuntimeError, match=r"org\.bigscreen\.Remote is already owned"):
        await FakeRemote().start(private_bus.address)
    first.stop()
    first.stop()  # stopping twice is harmless


async def test_remote_records_raw_frames_and_refuses_unknown_keys(private_bus):
    fake = await FakeRemote().start(private_bus.address)
    client = await connect(private_bus.address)
    reply = await raw(client, *REMOTE, "org.bigscreen.Remote", "SendCec", "s", ["10:36"])
    assert reply.message_type == MessageType.METHOD_RETURN and fake.tv.calls == ["SendCec 10:36"]
    reply = await raw(client, *REMOTE, "org.bigscreen.Remote.Navigation", "Press", "s", ["power"])
    assert reply.error_name == "org.bigscreen.Remote.Error.InvalidKey"
    assert fake.tv.calls == ["SendCec 10:36"]
    client.disconnect()
    fake.stop()


async def test_remote_without_cec_changes_nothing(private_bus):
    fake = await FakeRemote(Tv(connected=False, power="standby", source="other")).start(private_bus.address)
    client = await connect(private_bus.address)
    for member in ("PowerOn", "MakeActiveSource", "Standby"):
        reply = await raw(client, *REMOTE, "org.bigscreen.Remote", member)
        assert reply.message_type == MessageType.METHOD_RETURN
    assert (fake.tv.power, fake.tv.source) == ("standby", "other")
    assert fake.tv.calls == ["PowerOn", "MakeActiveSource", "Standby"]
    client.disconnect()
    fake.stop()


# The fake Bigscreen Bridge


async def test_bridge_interruptions_need_a_known_owner_on_the_bus(private_bus):
    bridge = await FakeBridge().start(private_bus.address)
    client = await connect(private_bus.address)
    interruptions = "org.bigscreen.Bridge.Interruptions"
    reply = await raw(client, *BRIDGE, interruptions, "Begin", "ss", ["camera", "doorbell"])
    assert reply.error_name == "org.bigscreen.Bridge.Error.InvalidOwner"
    reply = await raw(client, *BRIDGE, interruptions, "Begin", "ss", ["glance", "doorbell"])
    assert reply.error_name == "org.bigscreen.Bridge.Error.UnknownOwner"
    glance = await FakeGlance().start(private_bus.address)
    reply = await raw(client, *BRIDGE, interruptions, "Begin", "ss", ["glance", "doorbell"])
    assert reply.body == ["i1"]
    listed = json.loads((await raw(client, *BRIDGE, interruptions, "List")).body[0])
    assert listed == [{"id": "i1", "owner": "glance", "reason": "doorbell", "pause": True, "players": []}]
    assert bridge.log == [("Begin", "glance", "doorbell")]
    glance.stop()
    client.disconnect()
    bridge.stop()


async def test_bridge_control_understands_focus_only_unless_apps_answer(private_bus):
    bridge = await FakeBridge(active_app=None).start(private_bus.address)
    client = await connect(private_bus.address)
    control = "org.bigscreen.Bridge.Control"

    async def execute(request):
        reply = await raw(client, *BRIDGE, control, "Execute", "s", [json.dumps(request)])
        return json.loads(reply.body[0])

    assert (await execute({"id": "r1", "command": "play", "app": "stremio"}))["error"][
        "code"
    ] == "unsupported"
    assert (await execute({"id": "r2", "command": "focus", "app": "stremio"}))["ok"]
    assert bridge.active_app == "stremio"

    # a pause for an app that has no player here is an app's own command, and holds nothing back
    assert (await execute({"id": "r2b", "command": "pause", "app": "flimmer"}))["error"][
        "code"
    ] == "unsupported"

    answers = []

    async def apps(request):
        data = json.loads(request)
        answers.append(data["command"])
        return json.dumps({"id": data["id"], "ok": data["app"] != "flimmer", "result": {}})

    bridge.apps = apps
    assert (await execute({"id": "r3", "command": "focus", "app": "vacuumtube"}))["ok"]
    assert not (await execute({"id": "r4", "command": "focus", "app": "flimmer"}))["ok"]
    assert (await execute({"id": "r5", "command": "seek", "app": "vacuumtube"}))["ok"]
    assert answers == ["focus", "focus", "seek"] and bridge.active_app == "vacuumtube"
    client.disconnect()
    bridge.stop()


class Cast(ServiceInterface):
    """A Cast component whose ``get_state`` answer the test chooses."""

    def __init__(self, answer):
        super().__init__("org.bigscreen.Cast")
        self.answer = answer

    @method()
    def Execute(self, request: "s") -> "s":
        return json.dumps({"id": json.loads(request)["id"], **self.answer})


async def test_bridge_component_reads(private_bus):
    bridge = await FakeBridge().start(private_bus.address)
    # No component on the bus: a forwarded command fails and nothing is listed.
    with pytest.raises(RuntimeError, match="ServiceUnknown"):
        await bridge.cast("get_state")
    assert await bridge.refresh_cast() is None and "cast" not in bridge.components
    component = await connect(private_bus.address)
    cast = Cast({"ok": True, "result": {"component": "cast", "state": "idle"}})
    component.export("/org/bigscreen/Cast", cast)
    await component.request_name("org.bigscreen.Cast")
    assert await bridge.refresh_cast() == {"component": "cast", "state": "idle"}
    cast.answer = {"ok": False, "error": {"code": "busy", "message": "x"}}
    assert await bridge.refresh_cast() == {"component": "cast", "state": "idle"}  # the last good one
    component.disconnect()
    assert await bridge.refresh_cast() is None
    bridge.stop()


# The fake Glance


async def test_glance_shows_passive_notices_and_refuses_the_rest(private_bus):
    glance = await FakeGlance().start(private_bus.address)
    client = await connect(private_bus.address)

    async def execute(request):
        reply = await raw(client, *GLANCE, "org.bigscreen.Glance", "Execute", "s", [json.dumps(request)])
        return json.loads(reply.body[0])

    assert (await execute({"id": "g1", "command": "get_state"}))["result"]["state"] == "idle"
    assert (await execute({"id": "g2", "command": "show", "content": {}}))["result"] == {"overlay_id": "o1"}
    assert (await execute({"id": "g3", "command": "get_state"}))["result"]["state"] == "passive"
    assert (await execute({"id": "g4", "command": "dismiss"}))["error"]["code"] == "unsupported"
    state = await raw(
        client, *GLANCE, "org.freedesktop.DBus.Properties", "Get", "ss", ["org.bigscreen.Glance", "State"]
    )
    assert state.body[0].value == "passive"
    client.disconnect()
    glance.stop()


async def test_start_fakes_starts_the_chosen_ones(private_bus):
    remote, bridge, glance = await start_fakes(private_bus.address)
    assert remote.bus and bridge.bus and glance.bus
    for fake in (remote, bridge, glance):
        fake.stop()
    assert await start_fakes(private_bus.address, remote=False, bridge=False, glance=False) == (
        None,
        None,
        None,
    )


# The private dbus-daemon


def stand_in(folder, script):
    folder.mkdir()
    daemon = folder / "dbus-daemon"
    daemon.write_text("#!/bin/sh\n" + script, encoding="utf-8")
    daemon.chmod(daemon.stat().st_mode | stat.S_IXUSR)
    return folder


def test_without_dbus_daemon(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert PrivateBus.available() is False
    with pytest.raises(FileNotFoundError, match="dbus-daemon is not installed"):
        PrivateBus().start()
    PrivateBus().stop()  # never started: nothing to stop


def test_a_daemon_that_does_not_start(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", f"{stand_in(tmp_path / 'bin', 'echo failed to bind')}:{os.environ['PATH']}")
    bus = PrivateBus()
    with pytest.raises(RuntimeError, match="did not start"):
        bus.start()
    assert bus.process is None and bus.folder is None and bus.address is None


def test_a_daemon_that_ignores_sigterm_is_killed(tmp_path, monkeypatch):
    script = "trap '' TERM\necho unix:path=/nonexistent/bus\nwhile :; do sleep 0.1; done\n"
    monkeypatch.setenv("PATH", f"{stand_in(tmp_path / 'bin', script)}:{os.environ['PATH']}")
    bus = PrivateBus()
    bus.stop_timeout_s = 0.3
    bus.start()
    process = bus.process
    assert is_private("unix:path=/nonexistent/bus")
    bus.stop()
    assert process.returncode == -9  # SIGKILL after the grace period
    assert not is_private("unix:path=/nonexistent/bus") and bus.folder is None


def test_the_real_daemon_gives_an_address_for_children(private_bus):
    assert private_bus.env() == {"DBUS_SESSION_BUS_ADDRESS": private_bus.address}
    assert private_bus.address.startswith("unix:") and is_private(private_bus.address)
