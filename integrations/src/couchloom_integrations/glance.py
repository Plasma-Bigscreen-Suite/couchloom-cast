"""Glance for the passive notices only: "Added to queue by Jules" and similar.

Glance (contracts section 2) shows one overlay at a time; a passive overlay takes no keyboard and
has an empty input region, so it never disturbs the application in front. That fits a notice. It
does not fit a decision: Glance's content types are a closed list (camera, image, video,
notification, sensor, experience), none of them has buttons, and an interactive Glance surface
belongs to Glance. Decisions (T05 incoming cast, T17 pairing, T08, T20, T12) are the TV app's own
focusable window, coordinated by ``focus.py``.

The notices are derived from successive receiver snapshots, so the receiver needs no extra port:
a ``StatePublisher`` that compares the queue with the previous one. Private items, items of a
pending request (T05 shows those) and the first snapshot after start are never announced. When
Glance is absent, locked or busy the notice is dropped, never queued for later.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Mapping
from typing import Any

from .bus import SessionBus, call, ok
from .redact import is_private

log = logging.getLogger(__name__)

NAME = "org.bigscreen.Glance"
PATH = "/org/bigscreen/Glance"
INTERFACE = "org.bigscreen.Glance"
KEY = "couchloom-cast.queue"  # one notice at a time: a newer one replaces the shown one in place
DURATION_S = 6
PRIORITY = 40  # below Glance's default 50: a camera or a timer from Home Assistant wins
ICON = "media-playlist-append"
TITLE_LIMIT = 200
MESSAGE_LIMIT = 500


def _clean(text: Any, limit: int) -> str | None:
    if not isinstance(text, str):
        return None
    cleaned = " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())
    return cleaned[:limit] or None


def first_name(sender: Any) -> str | None:
    if not isinstance(sender, Mapping):
        return None
    name = _clean(sender.get("name"), 64)
    return name.split(" ")[0] if name else None


def added_notices(previous: Mapping[str, Any] | None, current: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The ``notification`` contents for queue items that are new in ``current``."""
    if previous is None:
        return []

    def items(snapshot: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        queue = snapshot.get("queue") if isinstance(snapshot.get("queue"), Mapping) else {}
        found = queue.get("items") if isinstance(queue.get("items"), list) else []
        return [item for item in found if isinstance(item, Mapping)]

    def asked(snapshot: Mapping[str, Any]) -> set[Any]:
        requests = snapshot.get("requests") or []
        return {request.get("command_id") for request in requests if isinstance(request, Mapping)}

    # An item whose request was still open in the previous snapshot was held back there, so it is
    # still new now: the owner's answer can reach the queue one snapshot before the request goes.
    held = asked(previous)
    before = {item.get("item_id") for item in items(previous) if item.get("command_id") not in held}
    asking = asked(current)
    notices = []
    for item in items(current):
        if item.get("item_id") in before or is_private(item) or item.get("command_id") in asking:
            continue
        media = item.get("media") if isinstance(item.get("media"), Mapping) else {}
        who = first_name(item.get("sender"))
        title = f"Added to queue by {who}" if who else "Added to queue"
        content: dict[str, Any] = {"type": "notification", "title": _clean(title, TITLE_LIMIT), "icon": ICON}
        message = _clean(media.get("title"), MESSAGE_LIMIT)
        if message:
            content["message"] = message
        notices.append(content)
    return notices


class GlanceToasts:
    """``StatePublisher`` that shows a passive Glance notice for each newly queued item."""

    def __init__(self, bus: SessionBus) -> None:
        self.bus = bus
        self._previous: Mapping[str, Any] | None = None
        self.shown: list[dict[str, Any]] = []  # what was accepted by Glance, for tests and diagnostics

    async def publish(self, snapshot: Mapping[str, Any]) -> None:
        notices = added_notices(self._previous, snapshot)
        self._previous = snapshot
        if not notices:
            return
        bus = await self.bus.get()
        if bus is None:
            return
        state = await self._execute(bus, {"command": "get_state"})
        if state is None or "show" not in (state.get("capabilities") or []):
            return
        # Several at once (a whole album queued): one notice for the last, the rest folded in.
        content = dict(notices[-1])
        if len(notices) > 1:
            content["title"] = _clean(f"{len(notices)} items added to the queue", TITLE_LIMIT)
            content.pop("message", None)
        request = {
            "command": "show",
            "content": content,
            "presentation": "passive",
            "position": "top_right",
            "duration": DURATION_S,
            "priority": PRIORITY,
            "key": KEY,
        }
        result = await self._execute(bus, request)
        if result is not None:
            self.shown.append(content)

    async def _execute(self, bus, request: dict[str, Any]) -> dict[str, Any] | None:
        body = json.dumps({"id": str(uuid.uuid4()), **request})
        reply = await call(bus, NAME, PATH, INTERFACE, "Execute", "s", [body])
        if not ok(reply):
            return None
        try:
            answer = json.loads(reply.body[0])  # type: ignore[union-attr]
        except (ValueError, IndexError):
            return None
        if not isinstance(answer, dict) or not answer.get("ok"):
            code = ((answer or {}).get("error") or {}).get("code") if isinstance(answer, dict) else None
            log.info("Glance refused a notice: %s", code)  # locked, busy ...: dropped, never retried
            return None
        result = answer.get("result")
        return result if isinstance(result, dict) else {}
