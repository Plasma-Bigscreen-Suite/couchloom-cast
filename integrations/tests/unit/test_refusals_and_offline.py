"""Refusals of the Cast component and how each integration behaves without a session bus.

``SessionBus(None)`` with no ``DBUS_SESSION_BUS_ADDRESS`` (the conftest removes it) never opens a
connection, so nothing here leaves the process.
"""

import json
from pathlib import Path

import pytest
from dbus_next import Message, Variant

from couchloom_integrations import redact
from couchloom_integrations.bus import SessionBus
from couchloom_integrations.focus import SurfaceCoordinator
from couchloom_integrations.glance import GlanceToasts, added_notices, first_name
from couchloom_integrations.home_assistant import (
    REMEMBERED,
    CastCore,
    CastService,
    HomeAssistantConnection,
    HomeAssistantPublisher,
)
from couchloom_integrations.receiver_client import ReceiverError
from couchloom_integrations.remote import RemoteRoomControl
from couchloom_integrations.screensaver import ScreenSaver
from couchloom_integrations.settings import HomeAssistantSettings

FIXTURE = Path(__file__).resolve().parents[3] / "protocol" / "fixtures" / "household.json"


def household():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class Receiver:
    def __init__(self, error=None):
        self.error = error
        self.submitted = []
        self.controlled = []

    async def submit(self, **kwargs):
        if self.error:
            raise self.error
        self.submitted.append(kwargs)
        return {"command_id": kwargs["command_id"], "status": "queued"}

    async def control(self, action):
        if self.error:
            raise self.error
        self.controlled.append(action)
        return {}


def core(receiver=None, **settings):
    made = CastCore(HomeAssistantSettings(**settings), receiver or Receiver())
    made.update(household())
    return made


async def run(made, **request):
    return await made.execute(json.dumps(request))


# The Cast component's refusals


async def test_an_unexpected_failure_is_internal_and_names_nothing():
    made = core(Receiver(RuntimeError("socket /run/user/1000/x broke")), enabled=True)
    reply = await run(made, id="ha-1", command="enqueue", url="https://cast.home.example/a.mp4")
    assert reply == {
        "id": "ha-1",
        "ok": False,
        "error": {"code": "internal", "message": "Couchloom Cast failed to handle the request"},
    }


async def test_only_the_last_replies_are_remembered():
    receiver = Receiver()
    made = core(receiver, enabled=True)
    for number in range(REMEMBERED + 1):
        await run(made, id=f"ha-{number}", command="enqueue", url="https://cast.home.example/a.mp4")
    assert len(receiver.submitted) == REMEMBERED + 1
    # The newest is still answered from memory; the oldest was forgotten and is sent again.
    await run(made, id=f"ha-{REMEMBERED}", command="enqueue", url="https://cast.home.example/a.mp4")
    assert len(receiver.submitted) == REMEMBERED + 1
    await run(made, id="ha-0", command="enqueue", url="https://cast.home.example/a.mp4")
    assert len(receiver.submitted) == REMEMBERED + 2


async def test_get_state_is_never_remembered():
    made = core(enabled=True)
    first = await run(made, id="same", command="get_state")
    made.update({"receiver": {"state": "ready"}})
    assert (await run(made, id="same", command="get_state"))["result"] != first["result"]


@pytest.mark.parametrize("action", ["stop", "seek", "volume_up", None, 3])
async def test_control_names_one_of_four_actions(action):
    receiver = Receiver()
    made = core(receiver, enabled=True, allow_control=True)
    reply = await run(made, id="ha-1", command="control", action=action)
    assert reply["error"] == {
        "code": "invalid_request",
        "message": "action must be play, pause, next or previous",
    }
    assert receiver.controlled == []


async def test_send_names_play_now_or_ask():
    receiver = Receiver()
    reply = await run(
        core(receiver, enabled=True),
        id="ha-1",
        command="send",
        url="https://cast.home.example/a",
        action="queue",
    )
    assert reply["error"]["message"] == "action must be play_now or ask"
    assert receiver.submitted == []


@pytest.mark.parametrize("start", [-1, 172800.5, "10", [1]])
async def test_start_time_is_bounded(start):
    receiver = Receiver()
    made = core(receiver, enabled=True, interrupt="play_now")
    reply = await run(
        made,
        id="ha-1",
        command="send",
        url="https://cast.home.example/a",
        action="play_now",
        start_time=start,
    )
    assert reply["error"]["code"] == "invalid_request" and receiver.submitted == []
    ok = await run(
        made, id="ha-2", command="send", url="https://cast.home.example/a", action="play_now", start_time=90
    )
    assert ok["ok"] and receiver.submitted[0]["start_time"] == 90.0


@pytest.mark.parametrize(
    ("code", "mapped"), [("conflict", "busy"), ("timeout", "timeout"), ("odd", "unavailable")]
)
async def test_a_refused_control_keeps_a_closed_code(code, mapped):
    made = core(Receiver(ReceiverError(code, "Nothing is playing")), enabled=True, allow_stop=True)
    reply = await run(made, id="ha-1", command="stop")
    assert reply["error"] == {"code": mapped, "message": "Nothing is playing"}


# Without a session bus


def offline_service(**settings):
    return CastService(SessionBus(None), CastCore(HomeAssistantSettings(**settings), Receiver()))


async def test_home_assistant_without_a_session_bus(tmp_path):
    service = offline_service(enabled=True)
    connection = HomeAssistantConnection(service, tmp_path)
    status = await connection.test()
    assert (status.state, status.detail) == ("error", "No session bus")
    assert service.owned is False
    service.changed()  # not owned: nothing to signal, and no error
    await HomeAssistantPublisher(service).publish(household())
    assert service.core.view["state"] == "playing"


async def test_configure_refuses_unknown_and_invalid_values(tmp_path):
    connection = HomeAssistantConnection(offline_service(), tmp_path)
    for values in ({"token": "x"}, {"enabled": "maybe"}, {"interrupt": "always"}):
        status = await connection.configure(values)
        assert status.state == "error" and status.detail
    assert not (tmp_path / "home-assistant.json").exists()
    assert connection.settings == HomeAssistantSettings()


async def test_saving_the_same_settings_signals_nothing(tmp_path):
    service = offline_service()
    signalled = []
    service.changed = lambda: signalled.append(True)
    connection = HomeAssistantConnection(service, tmp_path)
    assert (await connection.configure({"allow_stop": "false"})).state == "off"
    assert signalled == [] and (tmp_path / "home-assistant.json").exists()
    await connection.configure({"enabled": "true"})
    assert signalled == [True]


async def test_surfaces_without_a_session_bus():
    surfaces = SurfaceCoordinator(SessionBus(None))
    ticket = await surfaces.opening("incoming_cast")
    assert (ticket.guard_id, ticket.previous_app) == (None, None)
    await surfaces.closed(ticket)
    assert ticket.closed
    await surfaces.close_all()


async def test_the_screen_saver_without_a_session_bus():
    saver = ScreenSaver(SessionBus(None))
    assert await saver.hold_off() is None
    await saver.release(None)
    await saver.release("/request/of/a/bus/that/went")


async def test_glance_without_a_session_bus():
    toasts = GlanceToasts(SessionBus(None))
    await toasts.publish({"queue": {"items": []}})
    await toasts.publish({"queue": {"items": [{"item_id": "i-1", "media": {"title": "Alpine Light"}}]}})
    assert toasts.shown == []


async def test_remote_keys_without_a_session_bus():
    result = await RemoteRoomControl(SessionBus(None)).key("ok")
    assert result.problem.code == "unsupported"
    assert result.problem.message == "Couchloom Remote has no navigation interface"


class VanishingBus(SessionBus):
    """Hands out one connection, then none: the session ends between reading and acting."""

    def __init__(self, properties):
        super().__init__(None)
        self.connections = [Connection(properties)]

    async def get(self):
        return self.connections.pop(0) if self.connections else None


class Connection:
    def __init__(self, properties):
        self.properties = properties

    async def call(self, message):
        body = {name: Variant(signature, value) for name, (signature, value) in self.properties.items()}
        message.serial = 1  # a real bus numbers the call when it sends it
        return Message.new_method_return(message, "a{sv}", [body])


async def test_remote_reads_then_the_session_is_gone():
    bus = VanishingBus(
        {"CecConnected": ("b", True), "TvPower": ("s", "standby"), "ActiveSource": ("s", "other")}
    )
    result = await RemoteRoomControl(bus).wake_and_select()
    assert result.problem.code == "player_unreachable"
    assert result.problem.message == "Couchloom Remote did not accept PowerOn"


# Small helpers


def test_first_name_needs_a_sender_object():
    assert first_name("Jules") is None
    assert first_name(None) is None
    assert first_name({"name": "Jules Verne"}) == "Jules"
    assert first_name({"name": "\x07"}) is None


@pytest.mark.parametrize("title", ["", "   ", 7, None])
def test_blank_or_missing_titles_are_left_out(title):
    snapshot = household()
    snapshot["now_playing"]["media"]["title"] = title
    view = redact.ha_view(snapshot, HomeAssistantSettings(enabled=True), "0.1.0")
    assert view["now_playing"]["title"] is None


def test_settings_must_be_booleans():
    with pytest.raises(ValueError, match="allow_stop must be true or false"):
        HomeAssistantSettings(allow_stop="yes").validate()


def test_a_notice_without_a_readable_title_has_no_message():
    current = {"queue": {"items": [{"item_id": "i-1", "media": {"title": 5}, "sender": "Jules"}]}}
    assert added_notices({"queue": {"items": []}}, current) == [
        {"type": "notification", "title": "Added to queue", "icon": "media-playlist-append"}
    ]
