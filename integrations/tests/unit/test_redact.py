"""What Home Assistant may see of a receiver snapshot."""

import copy
import json
from pathlib import Path

from couchloom_integrations.redact import allowed_controls, commands, ha_view, is_private, state_name
from couchloom_integrations.settings import HomeAssistantSettings

FIXTURE = Path(__file__).resolve().parents[3] / "protocol" / "fixtures" / "household.json"
ON = HomeAssistantSettings(enabled=True)


def household():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_disabled_shares_nothing_about_the_room():
    view = ha_view(household(), HomeAssistantSettings(), "0.1.0")
    assert view == {
        "protocol": 1,
        "component": "cast",
        "version": "0.1.0",
        "capabilities": ["get_state"],
        "ready": False,
        "state": "idle",
        "enabled": False,
    }


def test_view_of_the_household_has_state_queue_and_no_personal_data():
    view = ha_view(household(), ON, "0.1.0")
    assert view["state"] == "playing"
    assert view["ready"] is True
    assert view["queue_length"] == 3
    assert view["now_playing"]["title"] == "Alpine Light"
    assert view["now_playing"]["player"] == "vacuumtube"
    assert view["cec"] == {"connected": True, "tv_power": "on", "active_source": True}
    text = json.dumps(view)
    for secret in (
        "Alex",
        "Pixel",
        "Jules",
        "Maya",
        "ALPINELIGHT",
        "c-alpine",
        "i-alpine",
        "fixture:",
        "cast.home",
    ):
        assert secret not in text, secret
    assert "position" not in text


def test_private_session_is_suppressed():
    snapshot = household()
    snapshot["now_playing"] = {"private": True, "status": "playing"}
    view = ha_view(snapshot, ON, "0.1.0")
    assert view["now_playing"] == {"private": True, "status": "playing"}
    assert view["controls"] == []
    assert view["volume_mode"] == "none"


def test_private_media_flag_is_suppressed_too():
    snapshot = household()
    snapshot["now_playing"]["media"]["private"] = True
    view = ha_view(snapshot, ON, "0.1.0")
    assert "Alpine" not in json.dumps(view)


def test_titles_can_be_withheld():
    view = ha_view(household(), HomeAssistantSettings(enabled=True, share_titles=False), "0.1.0")
    assert "title" not in view["now_playing"] and "source" not in view["now_playing"]


def test_position_changes_do_not_change_the_view():
    first = household()
    later = copy.deepcopy(first)
    later["now_playing"]["position"] = 900.0
    later["now_playing"]["position_at"] = "2026-12-21T20:45:00Z"
    later["revision"] = 999
    assert ha_view(first, ON, "1") == ha_view(later, ON, "1")


def test_states():
    assert state_name({}) == "idle"
    assert state_name({"receiver": {"state": "starting"}}) == "starting"
    assert state_name({"receiver": {"state": "ready"}, "now_playing": {"status": "ended"}}) == "idle"
    assert state_name({"receiver": {"state": "ready"}, "now_playing": {"status": "ready"}}) == "ready"


def test_controls_follow_permissions_and_capabilities():
    snapshot = household()  # capabilities play, pause, seek, stop
    assert allowed_controls(snapshot, ON) == []
    assert allowed_controls(snapshot, HomeAssistantSettings(enabled=True, allow_stop=True)) == ["stop"]
    both = HomeAssistantSettings(enabled=True, allow_stop=True, allow_control=True)
    assert allowed_controls(snapshot, both) == ["play", "pause", "stop"]


def test_commands_follow_settings():
    assert commands(HomeAssistantSettings()) == ["get_state"]
    assert commands(ON) == ["get_state", "send", "enqueue"]
    assert commands(HomeAssistantSettings(enabled=True, interrupt="block", allow_queue=False)) == [
        "get_state"
    ]


def test_is_private():
    assert is_private({"private": True})
    assert is_private({"media": {"private": True}})
    assert not is_private({"media": {}})
    assert not is_private(None)
