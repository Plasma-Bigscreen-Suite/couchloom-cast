"""``register(registry)``: the entry point the receiver loads (group ``couchloom_cast.plugins``).

Registers, all on the one session-bus connection of this process:

- ``RoomControl``: Couchloom Remote (``remote.RemoteRoomControl``);
- ``StatePublisher``: the Home Assistant view on ``org.bigscreen.Cast`` (``home_assistant``) and
  the Glance queue notices (``glance``);
- ``Connection`` ``home_assistant`` for T13;
- the TV's assistant for paired phones (``assist``), when the registry offers ``set_assistant``;
- the sound output (``sound``), when the registry offers ``set_sound_output``;
- the surface coordinator (``focus``), when the receiver's registry offers
  ``set_surface_coordinator`` (an additive request, see ``integrations/README.md``); it is also
  reachable as ``registry.couchloom_integrations.surfaces`` until then.

Nothing connects at registration: the bus is opened on first use, so a receiver without a
session bus (a test, a headless start) loads this plugin and simply has no room control.
"""

from __future__ import annotations

import contextlib
import logging
import os
from dataclasses import dataclass
from typing import Any

from . import settings as settings_store
from .assist import Assistant
from .bus import SessionBus
from .focus import SurfaceCoordinator
from .glance import GlanceToasts
from .home_assistant import CastCore, CastService, HomeAssistantConnection, HomeAssistantPublisher
from .receiver_client import UiSocketReceiver
from .remote import RemoteRoomControl
from .sound import SoundOutput

log = logging.getLogger(__name__)


@dataclass
class Integrations:
    bus: SessionBus
    room: RemoteRoomControl
    cast: CastService
    home_assistant: HomeAssistantConnection
    toasts: GlanceToasts
    surfaces: SurfaceCoordinator
    sound: SoundOutput
    assistant: Assistant


def build(
    config_dir, *, bus_address: str | None = None, receiver: UiSocketReceiver | None = None
) -> Integrations:
    bus = SessionBus(bus_address)
    core = CastCore(settings_store.load(config_dir), receiver or UiSocketReceiver())
    cast = CastService(bus, core)
    return Integrations(
        bus=bus,
        room=RemoteRoomControl(bus, volume_target=os.environ.get("COUCHLOOM_CAST_VOLUME_TARGET") or None),
        cast=cast,
        home_assistant=HomeAssistantConnection(cast, config_dir),
        toasts=GlanceToasts(bus),
        surfaces=SurfaceCoordinator(bus, ensure_owner=cast.ensure),
        sound=SoundOutput(bus, ensure_owner=cast.ensure),
        assistant=Assistant(bus, ensure_owner=cast.ensure),
    )


def register(registry: Any) -> None:
    built = build(registry.config_dir)
    registry.set_room_control(built.room)
    registry.add_publisher(HomeAssistantPublisher(built.cast))
    registry.add_publisher(built.toasts)
    registry.add_connection(built.home_assistant)
    setter = getattr(registry, "set_surface_coordinator", None)
    if callable(setter):
        setter(built.surfaces)
    setter = getattr(registry, "set_sound_output", None)
    if callable(setter):
        setter(built.sound)
    setter = getattr(registry, "set_assistant", None)
    if callable(setter):
        setter(built.assistant)
    with contextlib.suppress(AttributeError):  # a registry with __slots__
        registry.couchloom_integrations = built
