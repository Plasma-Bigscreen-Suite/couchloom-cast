"""The assistant from a phone (CONTRACT section 17), end to end: a paired phone over the pinned TLS listener,
the real receiver process with its real plugin, and Couchloom Assist's own interface on the bus.

The Assist here is the integrations' fake; its behaviour is tested against the fixtures the real one shares.
Nothing listens or speaks: audio is a generated tone.
"""

import asyncio
import json
import logging
import re

import aiohttp
import pytest
from couchloom_integrations.testing import FakeAssist, Script
from couchloom_protocol import schemas
from couchloom_protocol.fixtures import fixture_dir

from harness.clients import ApiFailure

VOICE = fixture_dir() / "voice"
FLOWS = sorted(p.stem for p in (VOICE / "flows").glob("*.json"))
TONE = (VOICE / "tone-1s.pcm").read_bytes()
PERMISSIONS = ("assist_use", "assist_remote_audio", "assist_text")
log = logging.getLogger(__name__)


@pytest.fixture
async def assist(world):
    fake = await FakeAssist().start(world.bus.address)
    yield fake
    fake.go.set()
    fake.stop()


async def allowed(world, name="Alex’s Pixel", permissions=PERMISSIONS):
    phone = world.android(name)
    phone.device_id = (await phone.pair(world.ui))["done"]["device_id"]
    for permission in permissions:
        await grant(world, phone, permission)
    return phone


async def grant(world, phone, permission, value=True):
    await world.ui.call("devices.set_permission", device_id=phone.device_id, key=permission, value=value)


async def available(world, phone, reason=None):
    async def seen():
        return (await phone.get("/assist"))["reason"] == reason

    await world.until(seen)


async def session(phone, path="/api/v1/assist/session"):
    return await phone.session.ws_connect(phone.base + path, headers=phone.headers("GET"))


async def hear(ws):
    """The next message, or the close code."""
    message = await ws.receive(timeout=10)
    if message.type == aiohttp.WSMsgType.CLOSE:
        return message.data
    assert message.type == aiohttp.WSMsgType.TEXT, message
    value = json.loads(message.data)
    schemas.validate(f"assist_{value['type']}", value)
    return value


async def rest(ws):
    out = [await hear(ws)]
    while isinstance(out[-1], dict):
        out.append(await hear(ws))
    return out


def fixture(name):
    return json.loads((VOICE / f"{name}.json").read_text(encoding="utf-8"))["value"]


def start(name, ident):
    return {**fixture(name), "command_id": f"end-to-end-voice-{ident}"}


def example(message):
    """How answers are cut into states and pieces is an example (CONTRACT 17.9)."""
    return isinstance(message, dict) and (
        message["type"] == "response"
        or message in ({"type": "state", "state": s} for s in ("executing", "responding"))
    )


@pytest.mark.parametrize("name", FLOWS)
async def test_every_flow_of_the_contract(world, assist, name):
    steps = fixture(f"flows/{name}")
    phone = await allowed(world)
    await available(world, phone)
    if name == "text":
        assist.script = Script(deltas=["Turned off", " the light"])
    if name == "follow-up":
        assist.script = Script("set a timer", "For how long?", vad_bytes=1280, action=False, follow_up=True)
    if name == "busy":
        assist.stops_at = "processing"
        other = await allowed(world, "Sam’s Pixel")
        blocker = await session(other)
        await blocker.send_json(start("start-text", "blocker"))
        assert (await hear(blocker))["type"] == "ready"
    ws, sent, starts = None, 0, 0
    for step in steps:
        if step["from"] == "phone":
            if "binary_bytes" in step:
                await ws.send_bytes(TONE[sent : sent + step["binary_bytes"]])
                sent += step["binary_bytes"]
                continue
            if step["message"]["type"] == "start":
                ws, sent, starts = await session(phone), 0, starts + 1
                if name == "follow-up" and starts == 2:
                    answer = [s for s in steps if s.get("message", {}).get("type") == "result"][-1]["message"]
                    assist.script = Script(answer["transcript"], answer["response"], vad_bytes=1280)
                    assist.script.action = answer["action"]
            await ws.send_json(step["message"])
            continue
        wanted = step.get("message", step.get("close"))
        if example(wanted):
            continue
        if wanted == {"type": "cancelled", "reason": "revoked"}:
            await world.until(lambda: assist.turns[-1].audio)
            await world.ui.call("devices.revoke", device_id=phone.device_id)
        got = await hear(ws)
        while example(got):
            got = await hear(ws)
        assert got == wanted
    if name == "follow-up":
        assert assist.turns[1].request["conversation_id"] == assist.script.conversation
    if name in ("cancel", "revoke"):
        # "gone": the stream closed in the middle of a frame, which is a cancel too
        await world.until(lambda: assist.turns[-1].outcome in ("cancelled/caller", "gone"))
    if name in ("tap", "hold"):
        heard = bytes(assist.turns[0].audio)
        assert len(heard) >= 4480 and heard == TONE[: len(heard)]


async def test_the_tv_without_an_assistant_and_one_that_comes_and_goes(world):
    phone = await allowed(world)
    info = await phone.get("/info")
    assert info["capabilities"]["assist"] == {"protocol": 1}
    assert (await phone.get("/assist"))["reason"] == "not_installed"
    ws = await session(phone)
    await ws.send_json(start("start-text", "nobody"))
    error, close = await rest(ws)
    assert (error["code"], error["reason"], close) == ("unavailable", "not_installed", 1000)
    events = await session(phone, "/api/v1/events")
    assert (await events.receive_json(timeout=10))["assist"] == {
        "available": False,
        "reason": "not_installed",
    }

    async def told(available, reason):
        async with asyncio.timeout(10):
            while True:
                event = await events.receive_json()
                if event["event"] == "assist":
                    assert event["data"] == {"available": available, "reason": reason}
                    return

    old = await FakeAssist(remote_input=False).start(world.bus.address)
    await told(False, "outdated")
    old.stop()
    await told(False, "not_installed")
    new = await FakeAssist().start(world.bus.address)
    await told(True, None)
    assert (await phone.get("/state"))["assist"] == {"available": True, "reason": None}
    new.changed(locked=True)
    await told(False, "locked")
    new.stop()


async def test_who_may_not(world, assist):
    stranger = world.android("Kim’s Pixel")
    with pytest.raises(ApiFailure) as failure:
        await stranger.get("/assist")
    assert failure.value.status == 401
    phone = await allowed(world, permissions=())
    assert (await phone.get("/assist"))["allowed"] == {"use": False, "audio": False, "text": False}
    with pytest.raises(aiohttp.WSServerHandshakeError) as refused:
        await session(phone)
    assert refused.value.status == 403
    await grant(world, phone, "assist_use")
    await available(world, phone)
    for name in ("start-hold", "start-text"):
        ws = await session(phone)
        await ws.send_json(start(name, f"without-{name}"))
        error, close = await rest(ws)
        assert (error["code"], error["reason"], close) == ("forbidden", "permission", 1000)
    await world.allow_browsers()
    guest = world.browser()
    await guest.join(world.ui, "Jules")
    with pytest.raises(ApiFailure) as failure:
        await guest.get("/assist")
    assert failure.value.status == 403
    with pytest.raises(aiohttp.WSServerHandshakeError) as refused:
        await session(guest)
    assert refused.value.status == 403
    assert assist.turns == []


async def test_a_second_phone_learns_nothing_of_a_turn(world, assist):
    phone, other = await allowed(world), await allowed(world, "Sam’s Pixel")
    await available(world, phone)
    waiting, events = await session(other), await session(other, "/api/v1/events")
    await events.receive_json(timeout=10)
    world.ui.events.clear()
    ws = await session(phone)
    await ws.send_json(start("start-hold", "private"))
    assert (await hear(ws))["state"] == "listening"
    await ws.send_bytes(TONE[:3200])
    await ws.send_json({"type": "audio_end"})
    result = (await rest(ws))[-2]
    assert result["transcript"] and result["response"]
    for quiet in (events, waiting):
        with pytest.raises(TimeoutError):
            log.info("%s", await quiet.receive(timeout=0.4))
    assert world.ui.events == []
    assert "conversation" not in json.dumps(result)


@pytest.mark.parametrize("ended", [False, True])
async def test_the_phones_connection_breaks(world, assist, ended):
    phone = await allowed(world)
    await available(world, phone)
    assist.stops_at = "processing"
    ws = await session(phone)
    await ws.send_json(start("start-hold", "broken"))
    await hear(ws)
    await ws.send_bytes(TONE[:640])
    if ended:
        await ws.send_json({"type": "audio_end"})
        assert (await hear(ws))["state"] == "processing"
    ws._response.connection.transport.abort()
    turn = assist.turns[0]
    if ended:
        await asyncio.sleep(0.3)
        assert turn.outcome is None and (await phone.get("/assist"))["busy"]
        assist.go.set()
        await world.until(lambda: turn.outcome == "result")
        await world.until(lambda: "Voice turn" in world.log())
        assert (await phone.get("/assist"))["conversation"]["open"]
    else:
        await world.until(lambda: turn.outcome is not None)
        assert turn.outcome in ("cancelled/caller", "gone")


async def test_the_assistant_stops_during_a_turn(world, assist):
    phone = await allowed(world)
    await available(world, phone)
    assist.stops_at = "processing"
    ws = await session(phone)
    await ws.send_json(start("start-text", "crash"))
    await hear(ws)
    assist.stop()
    error, close = await rest(ws)
    assert (error["reason"], error["action_may_have_run"], close) == ("assist_gone", True, 1000)
    await available(world, phone, "not_installed")
    assert (await phone.get("/state"))["receiver"]["state"] == "ready"  # everything else goes on


async def test_a_full_start_buffer_and_live_audio(world, assist):
    phone = await allowed(world)
    await available(world, phone)
    ws = await session(phone)
    await ws.send_json(start("start-hold", "buffer"))
    await hear(ws)
    audio = TONE * 3
    for at in range(0, 64000, 3200):  # what was said since the button went down, at once
        await ws.send_bytes(audio[at : at + 3200])
    for at in range(64000, len(audio), 640):
        await ws.send_bytes(audio[at : at + 640])
        await asyncio.sleep(0.02)
    await ws.send_json({"type": "audio_end"})
    assert (await rest(ws))[-1] == 1000
    assert bytes(assist.turns[0].audio) == audio


async def test_the_receiver_stops_and_remembers_nothing(world, assist, tmp_path):
    phone = await allowed(world)
    await available(world, phone)
    ws = await session(phone)
    await ws.send_json(start("start-text", "kept-private"))
    assert (await rest(ws))[-1] == 1000
    ws = await session(phone)
    await ws.send_json(start("start-hold", "stopped"))
    await hear(ws)
    world.process.terminate()  # the receiver this test started
    cancelled, close = await rest(ws)
    assert (cancelled, close) == ({"type": "cancelled", "reason": "shutdown"}, 1001)
    await world.until(lambda: assist.turns[-1].outcome == "cancelled/caller")
    await asyncio.to_thread(world.process.wait, 15)
    private = [w.encode() for w in ("hallway", "Turned off", assist.script.conversation, "kept-private")]
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert any(p.name == "receiver.db" for p in files)
    for path in files:
        data = path.read_bytes()
        assert not [w for w in private if w in data], path.name
    lines = re.findall(r"Voice turn: .*", world.log())
    assert len(lines) == 2 and lines[0].endswith("result") and lines[1].endswith("cancelled/shutdown")
    assert phone.device_id in lines[0]
