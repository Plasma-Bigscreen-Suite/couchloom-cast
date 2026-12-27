"""Skip and Stop with the receiver's own player (docs/TEST-PLAN.md): it says that an item ended while
it is still being asked to stop, and the queue goes on, or waits, as the person asked."""

import uuid

import pytest


async def playing(world, sent):
    async def there():
        now = (await world.ui.state())["now_playing"]
        return now if now and now["command_id"] == sent["command_id"] and now["status"] == "playing" else None

    return await world.until(there)


async def two_items(world, following):
    """What plays now, and what is next: a cast it interrupted, or one that was queued."""
    phone = world.android()
    await phone.pair(world.ui)
    [device] = await world.ui.call("devices.list")
    await world.ui.call(
        "devices.set_permission", device_id=device["device_id"], key="interrupt", value="play_now"
    )
    link = world.sites.url("/alpine.mp4")
    first = await phone.cast(world.tv_id, link, "play_now")
    await playing(world, first)
    action = "play_now" if following == "interrupted" else "queue"
    second = await phone.cast(world.tv_id, link, action)
    now, waiting = (second, first) if following == "interrupted" else (first, second)
    return phone, await playing(world, now), waiting


@pytest.mark.parametrize("following", ["interrupted", "queued"])
async def test_skip_goes_on_with_the_next_item(world, following):
    phone, _now, waiting = await two_items(world, following)
    await phone.post("/queue/skip")
    await playing(world, waiting)
    queue = (await phone.get("/state"))["queue"]
    assert queue["items"] == [] and queue["paused_reason"] is None


@pytest.mark.parametrize("following", ["interrupted", "queued"])
async def test_stop_leaves_the_next_item_waiting(world, following):
    phone, now, waiting = await two_items(world, following)
    await phone.post(
        "/control", {"command_id": str(uuid.uuid4()), "action": "stop", "item_id": now["item_id"]}
    )
    state = await phone.get("/state")
    assert state["now_playing"] is None and state["queue"]["paused_reason"] == "stopped"
    assert [i["command_id"] for i in state["queue"]["items"]] == [waiting["command_id"]]
    await phone.post("/queue/skip")  # a person starts it again
    await playing(world, waiting)
