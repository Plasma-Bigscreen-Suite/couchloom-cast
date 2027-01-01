"""Glance notices and the surface coordinator against fakes on a private bus."""

import pytest
from dbus_next.service import ServiceInterface, method

from couchloom_integrations.bus import SessionBus
from couchloom_integrations.focus import SurfaceCoordinator, with_surface
from couchloom_integrations.glance import KEY, GlanceToasts
from couchloom_integrations.home_assistant import CastCore, CastService
from couchloom_integrations.settings import HomeAssistantSettings
from couchloom_integrations.testing import FakeAmbient, FakeBridge, FakeGlance, FakePortal
from couchloom_integrations.testing.fakes import connect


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


async def test_several_new_items_fold_into_one_notice(private_bus):
    glance = await FakeGlance().start(private_bus.address)
    toasts = GlanceToasts(SessionBus(private_bus.address))
    await toasts.publish(queue("Violet Hour"))
    await toasts.publish(queue("Violet Hour", "Coast by Rail", "Alpine Light", "Harbour Lights"))
    assert [shown["content"] for shown in glance.shown] == [
        {"type": "notification", "title": "3 items added to the queue", "icon": "media-playlist-append"}
    ]
    assert toasts.shown == [glance.shown[0]["content"]]
    glance.stop()


class OddGlance(ServiceInterface):
    def __init__(self, answer):
        super().__init__("org.bigscreen.Glance")
        self.answer = answer
        self.requests = []

    @method()
    def Execute(self, request: "s") -> "s":
        self.requests.append(request)
        return self.answer


class OddStatus(ServiceInterface):
    def __init__(self, answer):
        super().__init__("org.bigscreen.Bridge.Status")
        self.answer = answer

    @method()
    def Status(self) -> "s":
        return self.answer


async def own(private_bus, path, name, interface):
    peer = await connect(private_bus.address)
    peer.export(path, interface)
    await peer.request_name(name)
    return peer


@pytest.mark.parametrize("answer", ["not json", "[1, 2]", '{"ok": false}', '{"ok": true, "result": []}'])
async def test_an_unreadable_or_refusing_glance_shows_nothing(private_bus, answer):
    glance = OddGlance(answer)
    peer = await own(private_bus, "/org/bigscreen/Glance", "org.bigscreen.Glance", glance)
    toasts = GlanceToasts(SessionBus(private_bus.address))
    await toasts.publish(queue())
    await toasts.publish(queue("Alpine Light"))
    assert toasts.shown == []
    assert len(glance.requests) == 1 and '"get_state"' in glance.requests[0]  # never asked to show
    peer.disconnect()


@pytest.mark.parametrize("answer", ["not json", "[]", '{"snapshot": {"active_app": 7}}'])
async def test_an_unreadable_bridge_status_names_no_previous_app(private_bus, answer):
    peer = await own(private_bus, "/org/bigscreen/Bridge", "org.bigscreen.Bridge", OddStatus(answer))
    surfaces = SurfaceCoordinator(SessionBus(private_bus.address))
    ticket = await surfaces.opening("match")
    assert (ticket.guard_id, ticket.previous_app) == (None, None)
    peer.disconnect()


async def test_bridge_gone_before_the_surface_closes(private_bus, caplog):
    bridge = await FakeBridge(active_app="flimmer").start(private_bus.address)
    surfaces = await coordinator(private_bus)
    ticket = await surfaces.opening("mirror")
    bridge.stop()
    caplog.set_level("INFO", "couchloom_integrations.focus")
    await surfaces.closed(ticket)
    assert "Could not give the focus back to flimmer" in caplog.text
    assert bridge.log == [("Guard", "cast", "surface mirror")]


async def test_close_all_ends_every_guard_without_moving_the_focus(private_bus):
    bridge = await FakeBridge(active_app="couchside").start(private_bus.address)
    surfaces = await coordinator(private_bus)
    first = await surfaces.opening("incoming_cast")
    second = await surfaces.opening("pairing_request")
    await surfaces.close_all()
    assert bridge.log[2:] == [("End", first.guard_id), ("End", second.guard_id)]
    assert bridge.interruptions == {} and first.closed and second.closed
    await surfaces.close_all()  # nothing open any more
    assert len(bridge.log) == 4
    bridge.stop()


async def test_a_mirror_ends_ambient_and_holds_the_screen_saver_off_until_it_closes(private_bus):
    log = []
    ambient = await FakeAmbient(log).start(private_bus.address)
    portal = await FakePortal(log).start(private_bus.address)
    bridge = await FakeBridge(active_app="stremio").start(private_bus.address)
    surfaces = await coordinator(private_bus)
    ticket = await surfaces.opening("mirror")
    await ticket.awake
    assert log == ["inhibit", "stop"] and not ambient.showing  # held first, so it cannot come back
    assert list(portal.held.values()) == [8]
    await surfaces.closed(ticket, restore_focus=False)
    assert log == ["inhibit", "stop", "release"] and portal.held == {}
    assert [entry[0] for entry in bridge.log] == ["Guard", "End"]
    for fake in (ambient, portal, bridge):
        fake.stop()


async def test_other_surfaces_leave_the_screen_saver_alone(private_bus):
    ambient = await FakeAmbient().start(private_bus.address)
    portal = await FakePortal().start(private_bus.address)
    surfaces = await coordinator(private_bus)
    await surfaces.closed(await surfaces.opening("pairing_request"))
    assert ambient.showing and ambient.log == portal.log == []
    ambient.stop()
    portal.stop()


async def test_a_mirror_without_a_bridge_lets_go_at_shutdown(private_bus):
    portal = await FakePortal().start(private_bus.address)
    surfaces = await coordinator(private_bus)
    ticket = await surfaces.opening("mirror")
    await surfaces.close_all()  # also while the inhibition is still being asked for
    assert portal.log == ["inhibit", "release"] and ticket.closed
    portal.stop()


async def test_a_mirror_without_portal_and_ambient_opens_all_the_same(private_bus, caplog):
    caplog.set_level("INFO", "couchloom_integrations.screensaver")
    surfaces = await coordinator(private_bus)
    ticket = await surfaces.opening("mirror")
    assert await ticket.awake is None
    assert "does not hold the screen saver off" in caplog.text and "could not be asked" in caplog.text
    await surfaces.closed(ticket)


async def test_what_is_in_front(private_bus):
    surfaces = await coordinator(private_bus)
    assert await surfaces.in_front() is None  # no bridge
    bridge = await FakeBridge(active_app="stremio").start(private_bus.address)
    assert await surfaces.in_front() == "app"
    bridge.active_app = None
    assert await surfaces.in_front() == "home"
    for name, state in (("glance", "interactive"), ("ambient", "active"), ("assist", "listening")):
        bridge.components = {name: {"state": state}}
        assert await surfaces.in_front() == "panel"
    bridge.components = {"glance": {"state": "passive"}, "ambient": {"state": "idle"}, "assist": None}
    assert await surfaces.in_front() == "home"  # a notice takes no keyboard
    bridge.available = False  # KWin does not say
    assert await surfaces.in_front() is None
    bridge.stop()
    assert await SurfaceCoordinator(SessionBus("unix:path=/nowhere")).in_front() is None
