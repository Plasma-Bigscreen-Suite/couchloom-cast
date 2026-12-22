"""Roles, permissions and the per-viewer redaction of receiver state."""

from __future__ import annotations

import pytest

from couchloom_receiver.principal import (
    Principal,
    allowed_actions,
    device_permissions,
    integration,
    owner,
    publisher,
)
from couchloom_receiver.util import ApiError
from couchloom_receiver.views import (
    hidden,
    queue_can,
    view_item,
    view_mirror,
    view_photos,
    view_request,
    view_you,
)


def device(name: str = "Alex Example", **permissions) -> Principal:
    return Principal("device", "d-1", name, device_permissions(permissions), device_name="Pixel 9")


def guest_principal() -> Principal:
    return Principal("guest", "g-1", "Jules Example", {}, transport="browser", expires=1_800_000_000.0)


def item(sender_key: str = "device:d-1", media_type: str = "youtube_video", **extra) -> dict:
    return {
        "item_id": "i-1",
        "command_id": "c-1",
        "status": "queued",
        "media": {"type": media_type, "ref": {}, "title": "Alpine Light", "duration": 2707.0},
        "player": {"id": "vacuumtube", "name": "VacuumTube"},
        "sender": {"id": "d-1", "name": "Alex Example", "role": "device", "device": "Pixel 9"},
        "sender_key": sender_key,
        "added_at": "2026-12-21T20:00:00Z",
        **extra,
    }


def test_roles_and_permissions():
    tv = owner("Living Room TV")
    assert tv.is_owner and tv.perm("interrupt") == "play_now" and tv.perm("history") is True
    phone = device(interrupt="ask")
    assert phone.key == "device:d-1" and phone.perm("interrupt") == "ask"
    phone.require_role("owner", "device")
    with pytest.raises(ApiError, match="Guests cannot do that"):
        guest_principal().require_role("owner", "device")
    with pytest.raises(ApiError, match="Not allowed") as refused:
        integration("home_assistant").require_role("owner", "device")
    assert refused.value.code == "forbidden"
    with pytest.raises(ApiError, match="no remote"):
        Principal("device", "d-2", "Maya", {}).require("remote", "no remote")
    assert phone.sender() == {"id": "d-1", "name": "Alex Example", "role": "device", "device": "Pixel 9"}
    assert "device" not in tv.sender()


def test_stored_permissions_keep_only_known_keys():
    stored = {"wake": True, "retired_permission": "yes"}
    permissions = device_permissions(stored)
    assert permissions["wake"] is True and "retired_permission" not in permissions
    assert device_permissions(None) == device_permissions({})


def test_allowed_actions_follow_the_rule():
    assert allowed_actions(owner(), "block") == ["play_now", "queue"]
    assert allowed_actions(device(interrupt="play_now"), "block") == ["play_now", "queue"]
    assert allowed_actions(device(interrupt="ask"), "block") == ["ask", "queue"]
    assert allowed_actions(device(interrupt="queue_only"), "block") == ["queue"]
    assert allowed_actions(device(interrupt="block"), "ask") == []
    assert allowed_actions(guest_principal(), "ask") == ["ask", "queue"]
    assert allowed_actions(integration("home_assistant"), "block") == ["play_now", "queue"]


def test_integration_and_publisher_have_no_extra_rights():
    ha = integration("home_assistant")
    assert ha.name == "Home Assistant" and ha.perm("wake") is False and ha.perm("history") is False
    pub = publisher()
    assert pub.publisher and pub.perm("interrupt") == "block"


def test_private_and_photo_items_are_hidden_from_others():
    alex = device()
    maya = Principal("device", "d-2", "Maya", device_permissions({}))
    private = item(private=True)
    assert not hidden(private, owner()) and not hidden(private, alex) and hidden(private, maya)
    photos = item(media_type="immich_album")
    assert hidden(photos, maya) and hidden(photos, guest_principal())
    assert not hidden(
        photos, Principal("device", "d-2", "Maya", device_permissions({"private_albums": True}))
    )
    assert view_item(private, maya) == {"private": True, "item_id": None}
    assert view_item(private, maya, playing=True) == {"private": True}


def test_items_show_names_by_role():
    queued = item()
    as_guest = view_item(queued, guest_principal())
    assert as_guest["sender"] == {"id": None, "name": "Alex", "role": "device"}
    assert as_guest["command_id"] is None and as_guest["can"] == []
    as_device = view_item(queued, Principal("device", "d-2", "Maya", device_permissions({})))
    assert as_device["sender"]["name"] == "Alex Example" and as_device["sender"]["device"] == "Pixel 9"
    assert view_item(queued, device())["command_id"] == "c-1"
    as_publisher = view_item(queued, publisher())
    assert as_publisher["item_id"] is None and as_publisher["sender"]["name"] == "Alex"
    playing = view_item(dict(queued, volume=None, capabilities=["pause"]), guest_principal(), playing=True)
    assert playing["capabilities"] == [] and playing["volume"]["mode"] == "none"
    assert playing["duration"] == 2707.0 and playing["live"] is False


def test_queue_actions_per_viewer():
    mine = item()
    assert queue_can(mine, publisher()) == []
    assert queue_can(dict(mine, status="failed"), device()) == ["move", "remove", "retry"]
    assert queue_can(mine, Principal("device", "d-2", "Maya", device_permissions({"interrupt": "ask"}))) == []
    guest_item = item(sender_key="guest:g-1")
    assert queue_can(guest_item, guest_principal()) == ["remove"]
    assert queue_can(dict(guest_item, status="failed"), guest_principal()) == []


def test_requests_photos_mirror_and_you():
    request = {
        "request_id": "r-1",
        "sender_key": "guest:g-1",
        "sender": {"name": "Jules Example"},
        "timer": 1,
    }
    assert view_request(request, device()) is None
    own = view_request(request, guest_principal())
    assert own is not None and "timer" not in own and "sender_key" not in own
    photos = {"items": [], "sender_key": "device:d-1", "media_type": "immich_album", "item_id": "i-1"}
    assert view_photos(None, owner()) is None
    assert view_photos(photos, guest_principal()) == {"private": True}
    assert view_photos(photos, publisher()) == {"private": True}
    assert view_photos(photos, device()) == {"items": []}
    mirror = {
        "mirror_id": "m-1",
        "sender": {"id": "d-1", "name": "Alex Example", "role": "device"},
        "sender_key": "device:d-1",
        "command_id": "c-9",
        "state": "live",
    }
    assert view_mirror(None, owner()) is None
    for_publisher = view_mirror(mirror, publisher())
    assert for_publisher is not None
    assert for_publisher["mirror_id"] == "mirror" and for_publisher["sender"]["id"] is None
    assert "command_id" not in for_publisher
    assert view_mirror(mirror, device())["mirror_id"] == "m-1"
    you = view_you(guest_principal())
    assert you["permissions"] == {} and you["expires_at"] == "2027-01-15T08:00:00Z"
    assert view_you(publisher())["id"] is None and view_you(owner())["permissions"] == {}
