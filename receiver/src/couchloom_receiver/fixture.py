"""Load a sample snapshot from ``protocol/fixtures`` into a running receiver (test mode only).

Devices from the fixture get fixed, documented test tokens (``fixture-token-<device_id>``),
guests ``fixture-guest-<guest_id>``, the guest invite ``fixture-invite-not-a-secret`` and the
pairing offer ``fixture-offer-not-a-secret``: sample values that only exist with
``COUCHLOOM_CAST_TEST=1``. The fake players are scripted to show what the fixture shows.
"""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import unquote

from couchloom_protocol.constants import normalize_code
from couchloom_protocol.media import media_key
from couchloom_protocol.ports import AirPlayHealth, AirPlayState, PlaybackState, TransferInfo, Volume

from .guests import Invite
from .pairing import Offer, PairingRequest
from .principal import device_permissions
from .util import digest, parse_iso

FIXTURE_INVITE = "fixture-invite-not-a-secret"
FIXTURE_OFFER = "fixture-offer-not-a-secret"


def fixture_device_token(device_id: str) -> str:
    return f"fixture-token-{device_id}"


def fixture_guest_token(guest_id: str) -> str:
    return f"fixture-guest-{guest_id}"


def _require_test_mode() -> None:
    if os.environ.get("COUCHLOOM_CAST_TEST") != "1":
        raise PermissionError("Fixtures load only with COUCHLOOM_CAST_TEST=1")


def apply_fixture(receiver: Any, data: dict[str, Any]) -> None:
    _require_test_mode()
    now = receiver.clock.time()
    far = now + 3600
    art = receiver.art

    def media(m: dict[str, Any]) -> dict[str, Any]:
        out = dict(m)
        artwork = out.get("artwork")
        if isinstance(artwork, str) and artwork.startswith("fixture:"):
            out["artwork"] = art.register("fixture", artwork.removeprefix("fixture:"))
        return out

    receiver.identity.tv_id = data["tv"]["id"]
    receiver.session_id = data["session_id"]
    settings = dict(data.get("settings") or {})
    if not settings:
        rec = data.get("receiver", {})
        settings = {
            "tv.name": data["tv"]["name"],
            "browser.origin": rec.get("browser_origin"),
            "airplay.enabled": rec.get("airplay", {}).get("enabled", False),
            "history.enabled": bool(data.get("history")),
            "setup.done": True,
            "cec.wake_and_switch": rec.get("cec", {}).get("connected", False),
        }
    for key, value in settings.items():
        receiver.settings.set(key, value)
    fakes = getattr(receiver, "fakes", None)
    if fakes is not None:
        cec = data.get("receiver", {}).get("cec", {})
        fakes.room.cec_connected = cec.get("connected", False)
        fakes.room.tv_power = cec.get("tv_power", "unknown")
        fakes.room.active_source = cec.get("active_source", False)
        if settings.get("airplay.enabled"):
            fakes.connections["airplay"].state = "connected"
            health = data["receiver"]["airplay"].get("health") if "receiver" in data else None
            if health is not None:  # a TV whose AirPlay program is watched (CONTRACT section 14)
                last = health["last_exit"] or {}
                receiver.airplay.state = AirPlayState(
                    available=True,
                    running=health["running_since"] is not None,
                    visible=True,
                    health=AirPlayHealth(
                        version=health["version"],
                        running_since=parse_iso(health["running_since"]),
                        restarts=health["restarts"],
                        last_exit_at=parse_iso(last.get("at")),
                        last_exit_reason=last.get("reason"),
                        last_exit_status=last.get("status"),
                    ),
                )
        receiver.connection_states.update({k: c.state for k, c in fakes.connections.items()})
        receiver.room = {
            "connected": fakes.room.cec_connected,
            "tv_power": fakes.room.tv_power,
            "active_source": fakes.room.active_source,
        }

    # -- devices and guests -------------------------------------------------------------------------
    devices = {d["device_id"]: d for d in data.get("devices") or []}
    senders = []
    for item in [
        data.get("now_playing") or {},
        *data.get("queue", {}).get("items", []),
        *data.get("requests", []),
    ]:
        if item.get("sender"):
            senders.append(item["sender"])
    for sender in senders:
        if sender.get("role") == "device" and sender.get("id") and sender["id"] not in devices:
            devices[sender["id"]] = {
                "device_id": sender["id"],
                "name": sender.get("name"),
                "device_name": sender.get("device") or sender.get("name"),
                "platform": "android",
            }
    for device in devices.values():
        record = {
            "device_id": device["device_id"],
            "name": device.get("name") or device["device_id"],
            "device_name": device.get("device_name"),
            "platform": device.get("platform", "android"),
            "transport": "browser" if device.get("platform") == "web" else "native",
            "paired_at": now,
            "last_seen": now,
            "permissions": device_permissions(device.get("permissions")),
            "private_session": False,
            "identity_generation": receiver.identity.generation,
        }
        receiver.store.save_device(record, digest(fixture_device_token(device["device_id"])))
    invite = (data.get("guest") or {}).get("invite")
    guest_senders = {s["id"]: s for s in senders if s.get("role") == "guest" and s.get("id")}
    for session in (data.get("guest") or {}).get("sessions", []):
        guest_senders.setdefault(session["guest_id"], {"id": session["guest_id"], "name": session["name"]})
    if invite or guest_senders:
        expires = max(parse_iso(invite["expires_at"]) if invite else 0, far)
        receiver.guests.invite = Invite(FIXTURE_INVITE, digest(FIXTURE_INVITE), now, expires, 1)
        receiver.store.put(
            "guest_invite",
            {"token_hash": digest(FIXTURE_INVITE), "created": now, "expires": expires, "generation": 1},
        )
        for guest_id, sender in guest_senders.items():
            receiver.store.save_guest(
                {
                    "guest_id": guest_id,
                    "name": sender.get("name") or "Guest",
                    "joined": now,
                    "expires": expires,
                    "last_seen": now + 3600 * 24,
                    "generation": 1,
                    "private_session": False,
                },
                digest(fixture_guest_token(guest_id)),
            )

    def sender_key(sender: dict[str, Any]) -> str:
        return f"{sender.get('role', 'device')}:{sender.get('id')}"

    def make_item(entry: dict[str, Any], status: str) -> dict[str, Any]:
        item = {
            "item_id": entry["item_id"],
            "command_id": entry["command_id"],
            "status": status,
            "media": media(entry["media"]),
            "player": dict(entry["player"]),
            "sender": dict(entry["sender"]),
            "sender_key": sender_key(entry["sender"]),
            "added_at": entry.get("added_at"),
            "start_time": None,
            "private": False,
            "detail": entry.get("detail"),
            "wake": False,
            "attempt": 0,
        }
        return item

    def make_cmd(item: dict[str, Any], status: str, effective: str, **extra: Any) -> dict[str, Any]:
        cmd = {
            "command_id": item["command_id"],
            "tv_id": data["tv"]["id"],
            "sender_key": item["sender_key"],
            "sender": item["sender"],
            "action": effective,
            "effective": effective,
            "status": status,
            "item_id": item["item_id"],
            "request_id": None,
            "detail": None,
            "private": False,
            "created": now,
            "opened": status not in ("queued", "awaiting_approval"),
            "item": item,
            "candidates": None,
            "expires": None,
        }
        cmd.update(extra)
        receiver.store.insert_command(item["command_id"], "fixture", item["sender_key"], cmd, now)
        return cmd

    # -- now playing --------------------------------------------------------------------------------
    current = data.get("now_playing")
    if current and not current.get("private"):
        item = make_item(current, current["status"])
        key = media_key(item["media"]["type"], item["media"]["ref"])
        item.update(
            {
                "item_key": key,
                "position": current.get("position"),
                "position_at": current.get("position_at"),
                "duration": current.get("duration"),
                "rate": current.get("rate", 1.0),
                "capabilities": list(current.get("capabilities", [])),
                "volume": current.get("volume"),
                "detail": current.get("detail"),
            }
        )
        receiver.now = item
        make_cmd(item, current["status"], "play_now")
        player = fakes.players.get(item["player"]["id"]) if fakes else None
        if player is not None:
            vol = current.get("volume") or {}
            player.current = PlaybackState(
                status=current["status"],
                item_key=key,
                position=current.get("position"),
                duration=current.get("duration"),
                rate=current.get("rate", 1.0),
                capabilities=tuple(current.get("capabilities", [])),
                volume=Volume(vol.get("mode", "none"), vol.get("level"), vol.get("muted"), vol.get("target")),
                title=item["media"].get("title"),
            )
            player.capabilities = tuple(current.get("capabilities", player.capabilities))

    # -- queue, requests ----------------------------------------------------------------------------
    for entry in data.get("queue", {}).get("items", []):
        if entry.get("private"):
            continue
        item = make_item(entry, "queued")
        receiver.queue.append(item)
        make_cmd(item, "queued", "queue")
        if item["media"]["type"] == "file" and fakes is not None:
            transfer_id = item["media"]["ref"]["transfer_id"]
            fakes.transfers.root.mkdir(parents=True, exist_ok=True)
            path = fakes.transfers.root / f"{transfer_id}.part"
            path.write_bytes(b"fixture")
            info = TransferInfo(
                transfer_id, item["media"].get("title") or "file", 7, 7, "ready", "video/mp4", path
            )
            fakes.transfers.items[transfer_id] = info
            receiver.transfers[transfer_id] = {
                "owner": item["sender_key"],
                "info": receiver._transfer_wire(info),
                "path": path,
                "mime": "video/mp4",
            }
    for entry in data.get("requests", []):
        item = make_item(
            {
                **entry,
                "item_id": "i-" + entry["request_id"],
                "player": entry.get("player") or {"id": "vacuumtube", "name": "VacuumTube"},
            },
            "queued",
        )
        cmd = make_cmd(item, "awaiting_approval", "ask", request_id=entry["request_id"], expires=far)
        request = receiver._request_from(cmd, item)
        request["created_at"] = entry.get("created_at")
        receiver.requests[entry["request_id"]] = request
        receiver.surfaces.append({"kind": "incoming_cast", "id": entry["request_id"]})

    # -- pairing ------------------------------------------------------------------------------------
    pairing = data.get("pairing") or {}
    offer = pairing.get("offer")
    if offer:
        code = normalize_code(offer["code"]) or "7KQ4MXD2"
        receiver.pairing.offer = Offer(code, digest(FIXTURE_OFFER), now, far, FIXTURE_OFFER)
    for entry in pairing.get("requests", []):
        request = PairingRequest(
            pairing_id=entry["pairing_id"],
            device_name=entry["device_name"],
            platform=entry["platform"],
            confirm_code=entry["confirm_code"],
            transport="native",
            created=now,
            expires=far,
        )
        receiver.pairing.requests[request.pairing_id] = request
        receiver.surfaces.append({"kind": "pairing_request", "id": request.pairing_id})

    # -- photos, mirror, match, recovery, history ---------------------------------------------------
    photos = data.get("photos")
    if photos and not photos.get("private"):
        receiver.photos = {
            "album": dict(photos["album"]) if photos.get("album") else None,
            "items": [
                dict(
                    i,
                    thumb=art.register("fixture", i["thumb"].removeprefix("fixture:"))
                    if str(i.get("thumb", "")).startswith("fixture:")
                    else art.register("immich", i["asset_id"], "photos"),
                )
                for i in photos["items"]
            ],
            "index": photos["index"],
            "playing": False,
            "options": dict(photos["options"]),
            "sender_key": receiver.now["sender_key"] if receiver.now else "owner:local",
            "media_type": receiver.now["media"]["type"] if receiver.now else "immich_album",
            "item_id": receiver.now["item_id"] if receiver.now else None,
        }
    mirror = data.get("mirror")
    if mirror:
        receiver.mirror = dict(mirror, sender_key=sender_key(mirror["sender"]), command_id=None)
        receiver.surfaces.append({"kind": "mirror", "id": mirror["mirror_id"]})
    match = data.get("match")
    if match:
        candidates = [
            {
                "media": media(c["media"]),
                "start_time": None,
                "players": ["stremio"],
                "names": {"stremio": "Stremio TV"},
                "default": "stremio",
            }
            for c in match["candidates"]
        ]
        item = make_item(
            {
                "item_id": "i-" + match["command_id"],
                "command_id": match["command_id"],
                "media": candidates[0]["media"],
                "player": match.get("player") or {"id": "stremio", "name": "Stremio TV"},
                "sender": match["sender"],
            },
            "queued",
        )
        make_cmd(
            item,
            "awaiting_approval",
            "match",
            candidates=candidates,
            expires=far,
            detail={"code": "choose_match", "message": "Choose the right title on the TV"},
        )
        receiver.match = {
            "command_id": match["command_id"],
            "sender": match["sender"],
            "sender_key": item["sender_key"],
            "kind": match.get("kind", "movie"),
            "expires": far,
            "reason": match.get("reason", "We found more than one match."),
            "item": item,
        }
        receiver.surfaces.append({"kind": "match", "id": match["command_id"]})
    recovery = data.get("recovery")
    if recovery:
        receiver.recovery = dict(recovery, media=media(recovery["media"]))
        receiver.surfaces.append({"kind": "recovery", "id": recovery["recovery_id"]})
    history = data.get("history")
    if history:
        receiver.fixture_history = [
            dict(
                row,
                at=row["at"] if row["at"].endswith("Z") else row["at"] + "Z",
                artwork=art.register("fixture", unquote(row["artwork"]).removeprefix("fixture:"))
                if str(row.get("artwork", "")).startswith("fixture:")
                else None,
            )
            for row in history
        ]
    receiver.revision = int(data.get("revision", 0))
    receiver.queue_revision = receiver.revision
    receiver._persist()
