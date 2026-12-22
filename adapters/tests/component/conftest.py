"""Component level: real sockets on loopback and, where D-Bus is involved, a private dbus-daemon."""

import os

import pytest


@pytest.fixture
def private_bus(monkeypatch):
    """A private session bus for this test only; the machine's own bus is never reachable."""
    from couchloom_integrations.testing import PrivateBus

    if not PrivateBus.available():
        if os.environ.get("CI"):
            pytest.fail("dbus-daemon is required in CI")
        pytest.skip("needs dbus-daemon")
    with PrivateBus() as bus:
        monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", bus.address)
        yield bus
