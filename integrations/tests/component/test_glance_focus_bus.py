"""Glance notices and the surface coordinator against fakes on a private bus."""

import pytest

from couchloom_integrations.bus import SessionBus
from couchloom_integrations.focus import SurfaceCoordinator, with_surface
from couchloom_integrations.glance import KEY, GlanceToasts
from couchloom_integrations.home_assistant import CastCore, CastService
from couchloom_integrations.settings import HomeAssistantSettings
from couchloom_integrations.testing import FakeBridge, FakeGlance


def queue(*titles, requests=()):
    items = [
        {"item_id": t, "command_id": "c-" + t, "media": {"title": t}, "sender": {"name": "Jules"}}
        for t in titles
    ]
    return {"queue": {"items": items}, "requests": list(requests)}


async def test_new_queue_item_shows_one_passive_notice(private_bus):
    glance = await FakeGlance().start(private_bus.address)
    toasts = GlanceToasts(SessionBus(private_bus.address))
    await toasts.publish(queue("Violet Hour"))
    await toasts.publish(queue("Violet Hour", "Coast by Rail"))
    assert len(glance.shown) == 1
    shown = glance.shown[0]
    assert shown["presentation"] == "passive" and shown["key"] == KEY
    assert shown["content"] == {
        "type": "notification",
        "title": "Added to queue by Jules",
        "icon": "media-playlist-append",
        "message": "Coast by Rail",
    }
    await toasts.publish(queue("Violet Hour", "Coast by Rail"))
    assert len(glance.shown) == 1
    glance.stop()


async def test_locked_or_absent_glance_drops_the_notice(private_bus):
    glance = await FakeGlance(locked=True).start(private_bus.address)
    toasts = GlanceToasts(SessionBus(private_bus.address))
    await toasts.publish(queue())
    await toasts.publish(queue("A"))
    assert glance.shown == [] and toasts.shown == []
    glance.stop()
    await toasts.publish(queue("A", "B"))  # nobody owns the name: nothing happens, no error
    assert toasts.shown == []


async def coordinator(private_bus):
    bus = SessionBus(private_bus.address)
    cast = CastService(bus, CastCore(HomeAssistantSettings(), receiver=None))
    return SurfaceCoordinator(bus, ensure_owner=cast.ensure)


async def test_guard_then_focus_back_then_end(private_bus):
    bridge = await FakeBridge(active_app="stremio").start(private_bus.address)
    surfaces = await coordinator(private_bus)
    ticket = await surfaces.opening("incoming_cast")
    assert ticket.guard_id and ticket.previous_app == "stremio"
    assert bridge.log == [("Guard", "cast", "surface incoming_cast")]
    bridge.active_app = None  # the TV app's window is in front now
    await surfaces.closed(ticket)
    await surfaces.closed(ticket)  # a second close does nothing
    assert bridge.log[1:] == [("Control", "focus", "stremio"), ("End", ticket.guard_id)]
    assert bridge.active_app == "stremio" and bridge.interruptions == {}
    bridge.stop()


async def test_play_now_keeps_the_new_app_in_front(private_bus):
    bridge = await FakeBridge(active_app="stremio").start(private_bus.address)
    surfaces = await coordinator(private_bus)

    async def decide():
        return "play_now"

    assert await with_surface(surfaces, "incoming_cast", decide, restore_focus=False) == "play_now"
    assert [entry[0] for entry in bridge.log] == ["Guard", "End"]
    bridge.stop()


async def test_unpatched_bridge_still_gets_focus_back(private_bus):
    bridge = await FakeBridge(patched=False, active_app="vacuumtube").start(private_bus.address)
    surfaces = await coordinator(private_bus)
    ticket = await surfaces.opening("pairing_request")
    assert ticket.guard_id is None
    await surfaces.closed(ticket)
    assert bridge.log == [("Control", "focus", "vacuumtube")]
    bridge.stop()


async def test_no_bridge_no_problem(private_bus):
    surfaces = await coordinator(private_bus)
    ticket = await surfaces.opening("recovery")
    assert ticket.guard_id is None and ticket.previous_app is None
    await surfaces.closed(ticket)


async def test_unknown_surface_is_refused(private_bus):
    surfaces = await coordinator(private_bus)
    with pytest.raises(ValueError):
        await surfaces.opening("anything")
