"""Test helpers: a private ``dbus-daemon`` and fakes that speak the real suite interfaces on it.

The fakes refuse to run on any bus but a ``PrivateBus`` of this process: they own well-known names
(``org.bigscreen.Remote``, ``org.bigscreen.Bridge``, ``org.bigscreen.Glance``, ``org.bigscreen.Assist``)
that, on the real session bus of a television, belong to services that switch the TV's power and inputs
or listen to people.
"""

from .fake_assist import FakeAssist, Script
from .fakes import FakeAmbient, FakeBridge, FakeGlance, FakePortal, FakeRemote, start_fakes
from .private_bus import PrivateBus, RealBusRefused

__all__ = [
    "FakeAmbient",
    "FakeAssist",
    "FakeBridge",
    "FakeGlance",
    "FakePortal",
    "FakeRemote",
    "PrivateBus",
    "RealBusRefused",
    "Script",
    "start_fakes",
]
