"""Test doubles for every port, and test-only local UI commands. Loaded only with COUCHLOOM_CAST_TEST=1."""

from __future__ import annotations

from typing import Any

from couchloom_protocol.ports import PhotoItem, Problem

from ..core import Receiver, Subscriber
from ..util import ApiError
from .fakes import (
    FakeAssistant,
    FakeConnection,
    FakeMirrorReceiver,
    FakePhotoSource,
    FakePlayer,
    FakePublisher,
    FakeResolver,
    FakeRoomControl,
    Fakes,
    FakeTransferStore,
    install_fakes,
)

__all__ = [
    "FakeAssistant",
    "FakeConnection",
    "FakeMirrorReceiver",
    "FakePhotoSource",
    "FakePlayer",
    "FakePublisher",
    "FakeResolver",
    "FakeRoomControl",
    "FakeTransferStore",
    "Fakes",
    "install_fakes",
    "ui_hooks",
]


def ui_hooks(receiver: Receiver, fakes: Fakes) -> dict[str, Any]:
    """``test.*`` commands on the local UI socket, to script the fakes from another process."""

    def player(d: dict[str, Any]) -> FakePlayer:
        found = fakes.players.get(d.get("player_id", ""))
        if found is None:
            raise ApiError("not_found", "Unknown fake player")
        return found

    async def t_player(sub: Subscriber, d: dict[str, Any]) -> Any:
        p = player(d)
        action = d.get("action")
        if action == "end":
            p.end(d.get("item_key"))
        elif action == "emit":
            p.emit(
                **{
                    k: v
                    for k, v in (d.get("state") or {}).items()
                    if k in ("status", "position", "duration", "rate", "item_key")
                }
            )
        elif action == "fail_next":
            p.fail_next = Problem(
                d.get("code", "sign_in_required"),
                d.get("message", "This page needs a sign-in"),
                tuple(d.get("alternatives", ("find_in_stremio", "mirror"))),
            )
        elif action == "uncertain_next":
            p.uncertain_next = True
            p.uncertain_acted = bool(d.get("acted", True))
        elif action == "set":
            for key in ("installed", "reachable", "open_delay"):
                if key in d:
                    setattr(p, key, d[key])
        else:
            raise ApiError("invalid_request", "Unknown fake player action")
        return {"ok": True}

    async def t_opens(sub: Subscriber, d: dict[str, Any]) -> Any:
        p = player(d)
        return {
            "opens": [
                {
                    "command_id": o.command_id,
                    "type": o.media.type,
                    "ref": dict(o.media.ref),
                    "start_time": o.start_time,
                }
                for o in p.opens
            ],
            "duplicates": list(p.duplicate_opens),
            "controls": [list(c) for c in p.controls],
        }

    async def t_room(sub: Subscriber, d: dict[str, Any]) -> Any:
        for key in ("cec_connected", "tv_power", "active_source", "text_active"):
            if key in d:
                setattr(fakes.room, key, d[key])
        return {"wakes": fakes.room.wakes, "keys": list(fakes.room.keys), "texts": list(fakes.room.texts)}

    async def t_mirror_live(sub: Subscriber, d: dict[str, Any]) -> Any:
        await fakes.mirror.go_live(d.get("mirror_id", ""))
        return {"ok": True}

    async def t_photos_add(sub: Subscriber, d: dict[str, Any]) -> Any:
        fakes.photos.add(
            d.get("album_id", "al-italian-summer"),
            PhotoItem(d.get("asset_id", "a-new"), d.get("kind", "photo")),
        )
        return {"ok": True}

    async def t_sweep(sub: Subscriber, d: dict[str, Any]) -> Any:
        receiver.sweep()
        await receiver.idle()
        return {"revision": receiver.revision}

    async def t_idle(sub: Subscriber, d: dict[str, Any]) -> Any:
        await receiver.idle()
        return {"revision": receiver.revision}

    return {
        "test.player": t_player,
        "test.opens": t_opens,
        "test.room": t_room,
        "test.mirror_live": t_mirror_live,
        "test.photos_add": t_photos_add,
        "test.sweep": t_sweep,
        "test.idle": t_idle,
    }
