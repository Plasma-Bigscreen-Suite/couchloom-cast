"""What Home Assistant may know of a receiver snapshot: a small, fixed, redacted view.

Home Assistant keeps entity attributes in its recorder history for days, so the view has only
what an automation needs: availability, the receiver state, the status and kind of what plays,
how many items wait, and which controls Home Assistant may use. Never: sender names or devices,
media references, artwork, positions, command or item ids, request details, photo albums,
transfer names, mirror senders, the browser origin, anything of a private session.

Position is left out on purpose too: a changing position would change the state on every read
and make the bridge push a state frame each time (contracts section 1: ``StateChanged`` is not
for playback progress).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .settings import HomeAssistantSettings

ACTIVE = ("opening", "ready", "playing", "paused")
CONTROLS = ("play", "pause", "next", "previous")  # what Home Assistant may be allowed besides stop
STATES = ("idle", "starting", "degraded", "opening", "ready", "playing", "paused")
TITLE_LIMIT = 200


def is_private(item: Any) -> bool:
    if not isinstance(item, Mapping):
        return False
    if item.get("private") is True:
        return True
    media = item.get("media")
    return isinstance(media, Mapping) and media.get("private") is True


def _text(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    cleaned = "".join(ch for ch in value if ch.isprintable()).strip()
    return cleaned[:TITLE_LIMIT] or None


def now_playing_view(now: Any, settings: HomeAssistantSettings) -> dict[str, Any] | None:
    if not isinstance(now, Mapping) or now.get("status") not in ACTIVE:
        return None
    if is_private(now):
        return {"private": True, "status": now.get("status")}
    media = now.get("media") if isinstance(now.get("media"), Mapping) else {}
    player = now.get("player") if isinstance(now.get("player"), Mapping) else {}
    view: dict[str, Any] = {
        "private": False,
        "status": now["status"],
        "media_type": media.get("type"),
        "player": player.get("id"),
        "live": bool(media.get("live", False)),
        "duration": now.get("duration") if isinstance(now.get("duration"), int | float) else None,
        "sender_role": (now.get("sender") or {}).get("role")
        if isinstance(now.get("sender"), Mapping)
        else None,
    }
    if settings.share_titles:
        view["title"] = _text(media.get("title"))
        view["source"] = _text(media.get("source"))
    return view


def state_name(snapshot: Mapping[str, Any]) -> str:
    receiver = snapshot.get("receiver") if isinstance(snapshot.get("receiver"), Mapping) else {}
    receiver_state = receiver.get("state")
    if receiver_state in ("starting", "degraded"):
        return receiver_state
    now = snapshot.get("now_playing")
    if isinstance(now, Mapping) and now.get("status") in ACTIVE:
        return now["status"]
    return "idle"


def allowed_controls(snapshot: Mapping[str, Any], settings: HomeAssistantSettings) -> list[str]:
    now = snapshot.get("now_playing")
    if not settings.enabled or not isinstance(now, Mapping) or now.get("status") not in ACTIVE:
        return []
    if is_private(now):
        return []
    offered = set(now.get("capabilities") or ())
    controls = [c for c in CONTROLS if settings.allow_control and c in offered]
    if settings.allow_stop and "stop" in offered:
        controls.append("stop")
    return controls


def commands(settings: HomeAssistantSettings) -> list[str]:
    """The ``Execute`` commands Home Assistant may send now (the component's ``capabilities``)."""
    found = ["get_state"]
    if not settings.enabled:
        return found
    if settings.interrupt != "block":
        found.append("send")
    if settings.allow_queue:
        found.append("enqueue")
    if settings.allow_stop:
        found.append("stop")
    if settings.allow_control:
        found.append("control")
    return found


def ha_view(snapshot: Mapping[str, Any], settings: HomeAssistantSettings, version: str) -> dict[str, Any]:
    """The component's ``get_state`` result (contracts section 1 plus the Cast keys)."""
    base: dict[str, Any] = {
        "protocol": 1,
        "component": "cast",
        "version": version,
        "capabilities": commands(settings),
    }
    if not settings.enabled:
        # Nothing about the room is shared until the owner turns Home Assistant on (T13).
        return {**base, "ready": False, "state": "idle", "enabled": False}
    receiver = snapshot.get("receiver") if isinstance(snapshot.get("receiver"), Mapping) else {}
    cec = receiver.get("cec") if isinstance(receiver.get("cec"), Mapping) else {}
    queue = snapshot.get("queue") if isinstance(snapshot.get("queue"), Mapping) else {}
    items = queue.get("items") if isinstance(queue.get("items"), list) else []
    now = snapshot.get("now_playing")
    volume = now.get("volume") if isinstance(now, Mapping) and isinstance(now.get("volume"), Mapping) else {}
    return {
        **base,
        "ready": receiver.get("state") == "ready",
        "state": state_name(snapshot),
        "enabled": True,
        "now_playing": now_playing_view(now, settings),
        "queue_length": len(items),
        "queue_paused": queue.get("paused_reason") is not None,
        "controls": allowed_controls(snapshot, settings),
        "volume_mode": volume.get("mode", "none") if not is_private(now) else "none",
        "cec": {
            "connected": bool(cec.get("connected", False)),
            "tv_power": cec.get("tv_power", "unknown"),
            "active_source": bool(cec.get("active_source", False)),
        },
        "pending_requests": len(snapshot.get("requests") or []),
    }
