"""The shared session-bus connection and its bounded calls, on a private bus."""

import asyncio
import logging

import pytest
from dbus_next.service import ServiceInterface, method

from couchloom_integrations.bus import SessionBus, call, ok
from couchloom_integrations.testing.fakes import connect

NAME = "org.example.Slow"
PATH = "/org/example/Slow"


class Slow(ServiceInterface):
    """Answers ``Wait`` only once ``release`` is set: a peer that hangs."""

    def __init__(self) -> None:
        super().__init__(NAME)
        self.release = asyncio.Event()

    @method()
    async def Wait(self) -> "s":
        await self.release.wait()
        return "late"


async def slow_peer(address):
    peer = await connect(address)
    service = Slow()
    peer.export(PATH, service)
    await peer.request_name(NAME)
    return peer, service


async def test_an_unreachable_bus_is_none(tmp_path, caplog):
    caplog.set_level(logging.INFO, "couchloom_integrations.bus")
    bus = SessionBus(f"unix:path={tmp_path}/missing", connect_timeout_s=1.0)
    assert await bus.get() is None
    assert "No session bus" in caplog.text
    bus.close()  # nothing open: nothing to do


async def test_the_environment_names_the_bus(private_bus, monkeypatch):
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", private_bus.address)
    bus = SessionBus()
    first = await bus.get()
    assert first is not None and first.connected
    assert await bus.get() is first  # one connection per process
    bus.close()


async def test_setup_callbacks_run_on_every_connection_and_a_failing_one_is_contained(private_bus, caplog):
    bus = SessionBus(private_bus.address)
    seen = []

    async def broken(connection):
        raise RuntimeError("export failed")

    async def names(connection):
        seen.append(connection.unique_name)

    bus.on_connect(broken)
    bus.on_connect(names)
    first = await bus.get()
    assert first is not None and seen == [first.unique_name]
    assert "Setting up the session bus failed" in caplog.text
    bus.close()
    assert not first.connected
    second = await bus.get()  # lost: opened again, and set up again
    assert second is not first and seen == [first.unique_name, second.unique_name]
    bus.close()


async def test_a_hanging_peer_times_out(private_bus, caplog):
    caplog.set_level(logging.INFO, "couchloom_integrations.bus")
    peer, service = await slow_peer(private_bus.address)
    bus = await SessionBus(private_bus.address).get()
    reply = await call(bus, NAME, PATH, NAME, "Wait", timeout_s=0.2)
    assert reply is None and "org.example.Slow.Wait on org.example.Slow: TimeoutError" in caplog.text
    service.release.set()
    answered = await call(bus, NAME, PATH, NAME, "Wait")
    assert ok(answered) and answered.body == ["late"]
    peer.disconnect()
    bus.disconnect()


async def test_a_call_in_flight_when_the_bus_goes_away_is_none(private_bus, caplog):
    caplog.set_level(logging.INFO, "couchloom_integrations.bus")
    peer, _ = await slow_peer(private_bus.address)
    session = SessionBus(private_bus.address)
    bus = await session.get()
    pending = asyncio.ensure_future(call(bus, NAME, PATH, NAME, "Wait", timeout_s=10))
    await asyncio.sleep(0)  # the call is on its way
    private_bus.stop()  # the session ends: every connection on it is lost
    assert await asyncio.wait_for(pending, 5) is None
    assert "org.example.Slow.Wait on org.example.Slow" in caplog.text
    with pytest.raises(EOFError):  # dbus-next reports the lost connection as the end of its stream
        await bus.wait_for_disconnect()
    assert await session.get() is None  # lost, and no bus to open again
    peer.disconnect()
