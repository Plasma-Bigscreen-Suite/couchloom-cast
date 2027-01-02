"""Per-viewer redaction of receiver state (CONTRACT §6).

Guests get titles and first names only; devices without ``private_albums`` never see photo
albums they did not send; private sessions show as ``{"private": true}`` to everyone but the
owner (the TV itself) and their sender; publishers (Home Assistant) get no ids.
"""

from __future__ import annotations

from typing import Any

from .principal import Principal
from .util import first_name, iso

PHOTO_TYPES = ("immich_assets", "immich_album")
NO_VOLUME = {"mode": "none", "level": None, "muted": None, "target": None}


def is_own(item: dict[str, Any], viewer: Principal) -> bool:
    return not viewer.publisher and item.get("sender_key") == viewer.key


def hidden(item: dict[str, Any], viewer: Principal) -> bool:
    if viewer.is_owner or is_own(item, viewer):
        return False
    if item.get("private"):
        return True
    return item["media"]["type"] in PHOTO_TYPES and (
        viewer.role == "guest" or not viewer.perm("private_albums")
    )


def view_sender(sender: dict[str, Any], viewer: Principal, own: bool) -> dict[str, Any]:
    if viewer.is_owner or own:
        return dict(sender)
    out = {"id": None, "name": first_name(sender.get("name")), "role": sender.get("role", "device")}
    if viewer.role == "device" and not viewer.publisher:
        out["name"] = sender.get("name")
        if sender.get("device"):
            out["device"] = sender["device"]
    return out


def queue_can(item: dict[str, Any], viewer: Principal) -> list[str]:
    own = is_own(item, viewer)
    if viewer.publisher:
        return []
    if viewer.role == "guest":
        return ["remove"] if own and item["status"] == "queued" else []
    trusted = viewer.is_owner or viewer.perm("interrupt") == "play_now"
    if not (trusted or own):
        return []
    can = ["move", "remove"]
    if item["status"] == "failed":
        can.append("retry")
    return can


def still_opening(item: dict[str, Any]) -> bool:
    """Its app has not shown it yet, or only accepted it."""
    return item["status"] == "opening" or bool(item.get("unconfirmed"))


def view_capabilities(item: dict[str, Any], viewer: Principal) -> list[str]:
    if viewer.role == "guest":
        return []
    can = list(item.get("capabilities", []))
    if still_opening(item) and "stop" not in can:
        can.append("stop")  # the receiver sees to it, whatever the app can do by then
    return can


def view_item(item: dict[str, Any], viewer: Principal, *, playing: bool = False) -> dict[str, Any]:
    if hidden(item, viewer):
        return {"private": True} if playing else {"private": True, "item_id": None}
    own = is_own(item, viewer)
    out: dict[str, Any] = {
        "item_id": item["item_id"],
        "command_id": item["command_id"] if (viewer.is_owner or own) else None,
        "status": item["status"],
        "media": dict(item["media"]),
        "player": dict(item["player"]),
        "sender": view_sender(item["sender"], viewer, own),
        "detail": item.get("detail"),
    }
    if viewer.publisher:
        out["item_id"] = None if not playing else out["item_id"]
    if playing:
        live = item["media"].get("live")
        out.update(
            {
                "position": item.get("position"),
                "position_at": item.get("position_at"),
                "duration": item.get("duration", item["media"].get("duration")),
                "rate": item.get("rate", 1.0),
                "capabilities": view_capabilities(item, viewer),
                "volume": dict(item.get("volume") or NO_VOLUME)
                if viewer.role != "guest"
                else dict(NO_VOLUME),
                "live": bool(live),
            }
        )
        if item.get("background"):
            out["background"] = True
        if viewer.is_owner and item.get("under_mirror"):  # it goes on when the mirror ends
            out["under_mirror"] = True
    else:
        out["added_at"] = item.get("added_at")
        out["can"] = queue_can(item, viewer)
    return out


def view_request(request: dict[str, Any], viewer: Principal) -> dict[str, Any] | None:
    own = request.get("sender_key") == viewer.key
    if not (viewer.is_owner or own):
        return None
    out = {k: v for k, v in request.items() if k not in ("sender_key", "timer")}
    out["sender"] = view_sender(request["sender"], viewer, own)
    return out


def view_photos(photos: dict[str, Any] | None, viewer: Principal) -> dict[str, Any] | None:
    if photos is None:
        return None
    if not (viewer.is_owner or photos.get("sender_key") == viewer.key) and (
        viewer.role == "guest" or not viewer.perm("private_albums") or viewer.publisher
    ):
        return {"private": True}
    return {k: v for k, v in photos.items() if k not in ("sender_key", "media_type", "item_id")}


def view_mirror(mirror: dict[str, Any] | None, viewer: Principal) -> dict[str, Any] | None:
    if mirror is None:
        return None
    own = mirror.get("sender_key") == viewer.key
    out = {k: v for k, v in mirror.items() if k not in ("sender_key", "command_id", "sounds")}
    if not viewer.is_owner:  # about the TV's own windows
        for key in ("resuming", "focused", "chosen"):
            out.pop(key, None)
    out["sender"] = view_sender(mirror["sender"], viewer, own)
    if viewer.publisher:
        out["mirror_id"] = "mirror"
    return out


def view_you(viewer: Principal) -> dict[str, Any]:
    out = {
        "role": viewer.role,
        "id": None if viewer.publisher else viewer.id,
        "name": viewer.name,
        "permissions": {} if viewer.is_owner else dict(viewer.permissions),
        "private_session": viewer.private_session,
    }
    if viewer.role == "guest":
        out["permissions"] = {}
        out["expires_at"] = iso(viewer.expires)
    return out
