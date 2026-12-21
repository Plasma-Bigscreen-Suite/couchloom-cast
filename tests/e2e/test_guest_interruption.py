"""Scenario 2, a guest over something playing (docs/TEST-PLAN.md).

Alex's phone plays Alpine Light; Jules joins as a guest from Safari and casts Coast by Rail. The
TV asks (T05) and Jules sees the same request (P24); the owner's answer decides; racing answers,
expiry and duplicates never give a second cast.
"""

import asyncio
import uuid

import pytest
from couchloom_adapters.testing import fixtures as fx

from harness.clients import ApiFailure

COAST = f"https://www.youtube.com/watch?v={fx.OTHER_ID}"


async def alpine_playing(world):
    phone = world.android()
    await phone.pair(world.ui)
    sent = await phone.cast(world.tv_id, fx.ALPINE_LINK, "play_now")
    await phone.wait_status(sent["command_id"], "playing", within=30)
    return phone


async def guest(world, name="Jules"):
    await world.allow_browsers()
    jules = world.browser()
    joined = await jules.join(world.ui, name)
    assert (await jules.get("/session"))["role"] == "guest"
    return jules, joined


def opened(world, video):
    return [c for c in world.apps.calls if c.get("command") == "open" and c.get("content_id") == video]


async def test_a_guest_cast_waits_for_the_tv_and_the_owner_queues_it(world):
    await alpine_playing(world)
    jules, _ = await guest(world)
    command_id = str(uuid.uuid4())
    sent = await jules.cast(world.tv_id, COAST, "play_now", command_id=command_id)
    assert sent["status"] == "awaiting_approval"
    # The same request on the TV (T05) and on Jules' page (P24).
    owner = await world.ui.state()
    [request] = owner["requests"]
    assert request["command_id"] == command_id and request["will_pause"] == fx.ALPINE_TITLE
    assert owner["surface"]["kind"] == "incoming_cast"
    assert (await jules.get(f"/commands/{command_id}"))["status"] == "awaiting_approval"
    # A duplicate from the page is the same command, not a second request.
    again = await jules.post("/commands", sent["_body"])
    assert again["command_id"] == command_id and len((await world.ui.state())["requests"]) == 1

    await world.ui.call("request.decide", request_id=request["request_id"], decision="queue")
    queued = await jules.wait_status(command_id, "queued")
    assert queued["status"] == "queued"
    queue = (await world.ui.state())["queue"]
    assert [i["command_id"] for i in queue["items"]] == [command_id]
    # Alpine Light keeps playing: nothing of Coast by Rail opened, Alpine Light opened once.
    assert opened(world, fx.OTHER_ID) == [] and len(opened(world, fx.ALPINE_ID)) == 1
    # A passive Glance notice says who added it, by first name only.
    await world.until(lambda: world.glance.shown, within=5)
    assert world.glance.shown[-1]["content"]["title"] == "Added to queue by Jules"
    # A request is answered once: a second answer changes nothing.
    with pytest.raises(ApiFailure):
        await world.ui.call("request.decide", request_id=request["request_id"], decision="play_now")
    assert opened(world, fx.OTHER_ID) == []


async def test_cancel_racing_the_owners_answer_gives_one_outcome(world):
    await alpine_playing(world)
    jules, _ = await guest(world)
    sent = await jules.cast(world.tv_id, COAST, "play_now")
    [request] = (await world.ui.state())["requests"]
    outcomes = await asyncio.gather(
        jules.post(f"/commands/{sent['command_id']}/cancel"),
        world.ui.call("request.decide", request_id=request["request_id"], decision="play_now"),
        return_exceptions=True,
    )
    assert sum(not isinstance(o, Exception) for o in outcomes) >= 1
    final = await jules.wait_status(sent["command_id"], "canceled", "opening", "ready", "playing", within=20)
    await asyncio.sleep(1.0)
    assert len(opened(world, fx.OTHER_ID)) == (0 if final["status"] == "canceled" else 1)


@pytest.mark.receiver(ask_timeout=1.5)
async def test_an_unanswered_request_expires_and_leaves_playback_alone(world):
    await alpine_playing(world)
    jules, _ = await guest(world)
    sent = await jules.cast(world.tv_id, COAST, "play_now")
    expired = await jules.wait_status(sent["command_id"], "expired", within=10)
    assert expired["status"] == "expired"
    assert opened(world, fx.OTHER_ID) == []
    assert world.apps.vacuumtube.media["video_id"] == fx.ALPINE_ID
    assert (await world.ui.state())["requests"] == []
