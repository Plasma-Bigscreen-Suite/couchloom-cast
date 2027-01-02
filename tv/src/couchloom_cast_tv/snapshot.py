"""Applying receiver events to the last owner snapshot (CONTRACT §6, §8).

The TV app keeps no state of its own: it holds the receiver's latest snapshot and applies the
events that follow it. Anything it cannot apply exactly (a gap in revisions, a new session, an
event shape it does not know) makes it ask for a fresh snapshot instead of guessing.
"""

from __future__ import annotations

import copy
from typing import Any

# Events whose `data` is the new value of one top-level key of the snapshot.
REPLACE = {
    "now_playing": "now_playing",
    "queue": "queue",
    "photos": "photos",
    "mirror": "mirror",
    "text_input": "text_input",
    "update": "update",
    "browser": "browser",
    "sound": "sound",
}
# Events whose `data` is an object holding the new value under the same key.
WRAPPED = {
    "surface": "surface",
    "match": "match",
    "recovery": "recovery",
    "devices": "devices",
    "airplay_pin": "airplay_pin",
}
# Events that change nothing the TV shows from the snapshot.
NOTHING = {"revision", "command", "permissions", "revoked", "transfer_progress"}


class NeedsSnapshot(Exception):
    """The event cannot be applied; take a new snapshot."""


def apply_event(snapshot: dict[str, Any], message: dict[str, Any]) -> dict[str, Any]:
    """A new snapshot with `message` applied. Raises NeedsSnapshot on a gap or unknown shape.

    The `history` event only says that history changed; the model asks for the new list."""
    revision = message.get("revision")
    current = snapshot.get("revision")
    if isinstance(revision, int) and isinstance(current, int) and revision != current + 1:
        if revision <= current:
            return snapshot  # already seen (a repeat after reconnect)
        raise NeedsSnapshot(f"revision gap {current} -> {revision}")
    name = message.get("event")
    data = message.get("data")
    result = copy.copy(snapshot)
    if isinstance(revision, int):
        result["revision"] = revision

    if name in NOTHING or name == "history":
        return result
    if name in REPLACE:
        if data is not None and not isinstance(data, dict):
            raise NeedsSnapshot(f"{name}: unexpected data")
        result[REPLACE[name]] = data
        return result
    if name in WRAPPED:
        key = WRAPPED[name]
        if not isinstance(data, dict) or key not in data:
            raise NeedsSnapshot(f"{name}: unexpected data")
        result[key] = data[key]
        return result
    if name == "receiver" and isinstance(data, dict):
        result["receiver"] = {**(snapshot.get("receiver") or {}), **data}
        return result
    if name == "settings" and isinstance(data, dict):
        result["settings"] = {**(snapshot.get("settings") or {}), **data}
        if isinstance(data.get("tv.name"), str) and isinstance(snapshot.get("tv"), dict):
            result["tv"] = {**snapshot["tv"], "name": data["tv.name"]}
        return result
    if name == "pairing_offer" and isinstance(data, dict) and "offer" in data:
        result["pairing"] = {**(snapshot.get("pairing") or {"requests": []}), "offer": data["offer"]}
        return result
    if name == "guest_invite" and isinstance(data, dict):
        result["guest"] = {**(snapshot.get("guest") or {}), **data}
        return result
    if name == "request":
        return _apply_request(result, data)
    if name == "pairing_request":
        return _apply_pairing_request(result, data)
    if name == "transfer" and isinstance(data, dict) and "transfer_id" in data:
        result["transfers"] = _upsert(snapshot.get("transfers") or [], data, "transfer_id")
        return result
    raise NeedsSnapshot(f"cannot apply event {name!r}")


def _apply_request(result: dict[str, Any], data: Any) -> dict[str, Any]:
    """`{request_id, state, request}`: a pending request is upserted, any other state removes it, and is kept
    as `request_answer`: whoever answered, the surface has to know whether that starts something."""
    if not isinstance(data, dict) or "request_id" not in data:
        raise NeedsSnapshot("request: unexpected data")
    items = [r for r in result.get("requests") or [] if r.get("request_id") != data["request_id"]]
    if data.get("state") == "pending":
        full = data.get("request") or {k: v for k, v in data.items() if k != "request"}
        items = _upsert(
            result.get("requests") or [], {**full, "request_id": data["request_id"]}, "request_id"
        )
    else:
        result["request_answer"] = {"request_id": data["request_id"], "state": data.get("state")}
    result["requests"] = items
    return result


def _apply_pairing_request(result: dict[str, Any], data: Any) -> dict[str, Any]:
    """`{pairing_id, state, request}`, as for requests."""
    if not isinstance(data, dict) or "pairing_id" not in data:
        raise NeedsSnapshot("pairing_request: unexpected data")
    pairing = dict(result.get("pairing") or {"offer": None, "requests": []})
    items = [r for r in pairing.get("requests") or [] if r.get("pairing_id") != data["pairing_id"]]
    if data.get("state", "pending") == "pending":
        full = data.get("request") or {k: v for k, v in data.items() if k != "request"}
        items = _upsert(
            pairing.get("requests") or [], {**full, "pairing_id": data["pairing_id"]}, "pairing_id"
        )
    pairing["requests"] = items
    result["pairing"] = pairing
    return result


def _upsert(items: list[dict[str, Any]], item: dict[str, Any], key: str) -> list[dict[str, Any]]:
    out = [dict(x) for x in items]
    for i, existing in enumerate(out):
        if existing.get(key) == item.get(key):
            out[i] = {**existing, **item}
            return out
    out.append(dict(item))
    return out
