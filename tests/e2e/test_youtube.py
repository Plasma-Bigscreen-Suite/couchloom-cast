"""Scenario 1, YouTube (docs/TEST-PLAN.md): the full first path through the real receiver.

T03 offer → P04 pairing on the phone → T17 Allow pairing on the TV → the phone casts a link at
734 s → one ``open`` of the right video in the fake VacuumTube → one seek to 734 only once that
video is ready → status ``playing`` at the observed time → remote control from the phone.
"""

import asyncio

import pytest
from couchloom_adapters.testing import fixtures as fx

from harness.clients import ApiFailure


def opens(world, video=fx.ALPINE_ID):
    return [c for c in world.apps.calls if c.get("command") == "open" and c.get("content_id") == video]


def seeks(world):
    return [c for c in world.apps.calls if c.get("command") == "seek"]


async def test_the_first_path_from_pairing_to_remote_control(world):
    ui = world.ui
    phone = world.android()

    # T03 → P04/T17: nothing is granted before Allow pairing on the TV.
    with pytest.raises(ApiFailure) as before:
        await phone.resolve(fx.ALPINE_LINK)
    assert before.value.status == 401
    paired = await phone.pair(ui)
    # T17 shows the phone's name and the same confirmation code as the phone (bound to the pin).
    shown = paired["tv_request"]
    assert phone.token and shown["device_name"] == "Alex’s Pixel"
    assert shown["confirm_code"] == paired["started"]["confirm_code"]
    assert phone.pins_checked >= 1  # every native connection was the pinned identity

    # The link resolves to Alpine Light at 12:14, VacuumTube first.
    preview = await phone.resolve(fx.ALPINE_LINK)
    candidate = preview["candidates"][0]
    assert candidate["media"]["title"] == fx.ALPINE_TITLE
    assert candidate["start_time"] == 734

    command_id = "6f0c1f2e-5b1d-4c3a-9a57-2c1f3e6d7a80"
    sent = await phone.cast(world.tv_id, fx.ALPINE_LINK, "play_now", command_id=command_id)
    again = await phone.post("/commands", sent["_body"])  # a retry of the same command
    assert again["command_id"] == command_id
    done = await phone.wait_status(command_id, "playing", within=30)
    assert done["status"] == "playing"

    # Exactly one open of the right video and one seek to 734, after that video was ready.
    await world.until(lambda: seeks(world), within=10)
    assert len(opens(world)) == 1
    assert [round(s["position"]) for s in seeks(world)] == [734]
    assert world.apps.vacuumtube.media["video_id"] == fx.ALPINE_ID

    # The reported time is the one the player observed.
    async def playing_at_734():
        now = (await phone.get("/state"))["now_playing"]
        return now if now and now.get("status") == "playing" and now.get("position") == 734 else None

    now = await world.until(playing_at_734, within=10)
    assert now["media"]["title"] == fx.ALPINE_TITLE and now["player"]["id"] == "vacuumtube"

    # Remote control from the phone: pause reaches VacuumTube once; the key reaches Remote.
    await phone.post(
        "/control",
        {"command_id": "a1d6b0c4-8c55-4b65-9f0e-1f6a3c2b9d01", "action": "pause", "item_id": now["item_id"]},
    )
    await world.until(lambda: world.apps.vacuumtube.media.get("state") == "paused")
    await phone.post("/remote", {"key": "ok"})
    await world.until(lambda: "Press ok" in world.remote.tv.calls)
    assert not [c for c in world.remote.tv.calls if c.startswith("SendCec")]

    # Never a second cast of this command, also after the dust settled.
    await asyncio.sleep(0.5)
    assert len(opens(world)) == 1 and len(seeks(world)) == 1
