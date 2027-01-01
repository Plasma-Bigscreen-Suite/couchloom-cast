"""Scenario 4, photos (docs/TEST-PLAN.md): Immich read-only, through the real receiver."""

import json
import os
import uuid
from pathlib import Path

from couchloom_adapters.testing import fixtures as fx
from couchloom_protocol import schemas


async def connected(world):
    status = await world.ui.call(
        "connections.configure",
        connection="immich",
        values={"url": world.immich.url, "api_key": fx.IMMICH_KEY},
    )
    assert status["state"] == "connected", status
    phone = world.android()
    await phone.pair(world.ui)
    [device] = await world.ui.call("devices.list")
    for key, value in (("private_albums", True), ("interrupt", "play_now")):  # the owner's own phone
        await world.ui.call("devices.set_permission", device_id=device["device_id"], key=key, value=value)
    return phone


async def show(world, phone, selection):
    preview = await phone.post("/resolve", {"input": {"kind": "immich", **selection}})
    assert preview["preview_id"], preview
    body = {
        "command_id": str(uuid.uuid4()),
        "tv_id": world.tv_id,
        "preview_id": preview["preview_id"],
        "candidate": 0,
        "action": "play_now",
    }
    await phone.post("/commands", body)
    return preview


async def test_one_asset_then_an_album_from_photo_four_with_zero_immich_writes(world):
    phone = await connected(world)
    await show(world, phone, {"asset_ids": [fx.RED_BICYCLE]})

    async def photos():
        current = (await world.ui.state()).get("photos") or {}
        return current if current.get("items") else None

    one = await world.until(photos, within=15)
    assert len(one["items"]) == 1
    await show(world, phone, {"asset_ids": [], "album_id": fx.ITALIAN_ALBUM, "start_index": 3, "live": False})

    async def album():
        current = (await world.ui.state()).get("photos") or {}
        return current if len(current.get("items") or []) == 9 else None

    nine = await world.until(album, within=15)
    assert nine.get("index") in (3, None)
    assert '"options": {"duration": 8,' in await photos_text(phone)
    answer = await phone.post("/photos/control", {"action": "options", "options": {"duration": 12}})
    assert json.dumps(answer["options"]).startswith('{"duration": 12,')
    assert '"options": {"duration": 12,' in await photos_text(phone)
    assert [m for m, _ in world.immich.requests if m not in ("GET", "HEAD")] == []  # read-only on the wire


async def photos_text(phone) -> str:
    """The phone's state as it is on the wire: to the Android app up to 0.5.0, 8.0 is not a whole number."""
    url = f"{phone.base}/api/v1/state"
    async with phone.session.get(url, headers=phone.headers("GET")) as response:
        text = await response.text()
    schemas.validate("snapshot", json.loads(text))
    return text


def files() -> set[Path]:
    roots = [Path(os.environ["HOME"]), Path(os.environ["XDG_RUNTIME_DIR"])]
    return {
        p for root in roots for p in root.rglob("*") if p.is_file() and not p.name.endswith((".sock", ".log"))
    }


async def test_a_transfer_canceled_at_42_percent_leaves_no_file(world):
    phone = world.android()
    await phone.pair(world.ui)
    before = files()
    size = 1_000_000
    created = await phone.post("/transfers", {"name": "summer.mp4", "size": size, "mime": "video/mp4"})
    transfer = created.get("transfer_id") or created["transfer"]["transfer_id"]
    chunk = b"\0" * 420_000  # 42 %
    assert await phone.request("PUT", f"/transfers/{transfer}?offset=0", data=chunk)
    assert files() - before  # the partial upload is on disk
    await phone.delete(f"/transfers/{transfer}")
    assert {p for p in files() - before if p.stat().st_size >= len(chunk)} == set()


async def test_a_shared_photo_stays_on_the_tv_until_the_phone_stops_it(world):
    phone = await connected(world)
    body = b"\x89PNG\r\n\x1a\n" + bytes(64)
    created = await phone.post("/transfers", {"name": "summer.png", "size": len(body), "mime": "image/png"})
    transfer = created["transfer_id"]
    assert await phone.request("PUT", f"/transfers/{transfer}?offset=0", data=body)

    async def ready():
        found = (await phone.get("/state"))["transfers"]
        return any(t["transfer_id"] == transfer and t["state"] == "ready" for t in found)

    await world.until(ready)
    preview = await phone.post("/resolve", {"input": {"kind": "transfer", "transfer_id": transfer}})
    command = {
        "command_id": str(uuid.uuid4()),
        "tv_id": world.tv_id,
        "preview_id": preview["preview_id"],
        "candidate": 0,
        "action": "play_now",
    }
    await phone.post("/commands", command)

    async def shown():
        now = (await phone.get("/state"))["now_playing"]
        return now if now and now["status"] == "playing" else None

    now = await world.until(shown, within=15)
    assert now["capabilities"] == ["stop"] and now["duration"] is None and not now["media"].get("live")
    stop = {"command_id": str(uuid.uuid4()), "action": "stop", "item_id": now["item_id"]}
    await phone.post("/control", stop)

    async def gone():
        return (await phone.get("/state"))["now_playing"] is None

    await world.until(gone)
