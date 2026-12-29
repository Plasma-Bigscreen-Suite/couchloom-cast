"""The assistant from a phone through the real gateways, with a fake assistant (CONTRACT section 17)."""

from __future__ import annotations

import asyncio
import json
import logging

import pytest
from aiohttp import WSMsgType, WSServerHandshakeError
from couchloom_protocol import schemas
from couchloom_protocol.constants import ASSIST_LIMITS, DEFAULT_PERMISSIONS
from couchloom_protocol.fixtures import fixture_dir
from couchloom_protocol.ports import Assistant, AssistRefused, AssistTurn

from couchloom_receiver import http as gateway
from couchloom_receiver.core import HIDE
from couchloom_receiver.http import Gateway
from couchloom_receiver.principal import owner, publisher

from ..conftest import ORIGIN, FakeClock, fakes_of, guest, make_receiver, pair, trust

SESSION = "/api/v1/assist/session"
ALL = {"assist_use": True, "assist_remote_audio": True, "assist_text": True}
AUDIO = {"encoding": "pcm_s16le", "sample_rate": 16000, "channels": 1}
FRAME = bytes(640)
VOICE = fixture_dir() / "voice"
count = iter(range(10**6))


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def speak(mode="hold", **extra):
    ident = f"command-{next(count):012d}"
    start = {"type": "start", "command_id": ident, "source": "phone_microphone", "mode": mode}
    return {**start, "audio": AUDIO, **extra}


def typed(text="turn off the hallway light", **extra):
    return {
        "type": "start",
        "command_id": f"command-{next(count):012d}",
        "source": "text",
        "text": text,
        **extra,
    }


async def until(check, within=5.0):
    async with asyncio.timeout(within):
        while not check():  # noqa: ASYNC110
            await asyncio.sleep(0.005)


class Phone:
    def __init__(self, client, token, principal):
        self.client, self.token, self.principal = client, token, principal
        self.sockets = []

    async def socket(self, start=None):
        ws = await self.client.ws_connect(SESSION, headers=bearer(self.token))
        self.sockets.append(ws)
        if start is not None:
            await ws.send_json(start)
        return ws

    async def ready(self, start=None):
        ws = await self.socket(start or speak())
        first = await said(ws)
        assert first["type"] == "ready", first
        return ws

    async def status(self):
        response = await self.client.get("/api/v1/assist", headers=bearer(self.token))
        body = await response.json()
        assert response.status == 200, body
        body.pop("ok")
        schemas.validate("assist_status", body)
        return body


async def said(ws):
    message = await ws.receive(timeout=5)
    assert message.type == WSMsgType.TEXT, message
    value = json.loads(message.data)
    schemas.validate(f"assist_{value['type']}", value)
    return value


async def rest(ws):
    """Everything until the close, and its code."""
    out = []
    while (message := await ws.receive(timeout=5)).type == WSMsgType.TEXT:
        out.append(json.loads(message.data))
        schemas.validate(f"assist_{out[-1]['type']}", out[-1])
    assert message.type == WSMsgType.CLOSE, message
    return out, message.data


async def refused(ws):
    """The one last message, as (code, reason, close code)."""
    [last], close = await rest(ws)
    assert last["type"] == "error"
    return last["code"], last["reason"], close


@pytest.fixture
async def rx(paths):
    receiver, fakes = make_receiver(paths)
    receiver.clock = receiver.voice.clock = clock = FakeClock()
    for part in (receiver.voice.limiter, receiver.voice.seen, receiver.voice.conversations, receiver.pairing):
        part.clock = clock
    fakes.assistant.answers = False
    await receiver.start()
    yield receiver
    await receiver.stop()


@pytest.fixture
def tv(rx):
    return fakes_of(rx).assistant


@pytest.fixture
async def native(rx, aiohttp_client):
    return await aiohttp_client(Gateway(rx, "native").app())


async def phone_of(rx, native, name="Alex’s Pixel", **permissions):
    principal, token = await pair(rx, name)
    trust(rx, principal, **permissions)
    return Phone(native, token, principal)


@pytest.fixture
async def phone(rx, native):
    return await phone_of(rx, native, **ALL)


# -- whether to offer it ------------------------------------------------------------------------------------


async def test_the_receiver_says_that_it_can(rx, native):
    body = await (await native.get("/api/v1/info")).json()
    assert body["capabilities"].pop("assist") == {"protocol": 1}
    assert "assist" not in json.dumps(body)  # and an old phone sees nothing else that is new


async def test_the_status(rx, tv, phone):
    assert isinstance(tv, Assistant)
    status = await phone.status()
    wanted = json.loads((fixture_dir() / "responses" / "assist-status.json").read_text())["value"]
    assert status == {**wanted, "allowed": {"use": True, "audio": True, "text": True}}
    tv.change(audio=False, busy=True, hold_seconds=12.5)
    status = await phone.status()
    assert status["sources"] == ["text"] and status["busy"] and status["limits"]["hold_seconds"] == 12.5
    tv.change(reason="locked", audio=False, text=False)
    status = await phone.status()
    assert (status["available"], status["reason"]) == (False, "locked")
    assert status["sources"] == status["destinations"] == []


async def test_a_new_device_may_nothing_and_learns_so(rx, tv, native):
    phone = await phone_of(rx, native)
    assert (await phone.status())["allowed"] == {"use": False, "audio": False, "text": False}
    with pytest.raises(WSServerHandshakeError) as error:
        await phone.socket()
    assert error.value.status == 403


async def test_a_device_paired_before_the_update_gains_nothing(rx, tv, native):
    phone = await phone_of(rx, native, remote=True)
    device = rx.store.device(phone.principal.id)
    device["permissions"] = {k: v for k, v in device["permissions"].items() if not k.startswith("assist")}
    rx.store.save_device(device)  # as an older receiver wrote it
    assert (await phone.status())["allowed"] == {"use": False, "audio": False, "text": False}
    assert (await native.get(SESSION, headers={**bearer(phone.token), **UPGRADE})).status == 403
    session = await (await native.get("/api/v1/session", headers=bearer(phone.token))).json()
    assert session["permissions"] == {**DEFAULT_PERMISSIONS, "remote": True}


UPGRADE = {
    "Upgrade": "websocket",
    "Connection": "Upgrade",
    "Sec-WebSocket-Version": "13",
    "Sec-WebSocket-Key": "AAAAAAAAAAAAAAAAAAAAAA==",
}


async def test_nobody_else_gets_in(rx, tv, native, phone, aiohttp_client):
    assert (await native.get("/api/v1/assist")).status == 401
    assert (await native.get(SESSION, headers=UPGRADE)).status == 401
    assert (await native.get(SESSION, headers={**bearer("wrong"), **UPGRADE})).status == 401
    plain = await native.get(SESSION, headers=bearer(phone.token))
    assert plain.status == 400 and (await plain.json())["error"]["code"] == "invalid_request"
    browser = await aiohttp_client(Gateway(rx, "browser").app())
    _, secret = await guest(rx)
    good = {"Host": "cast.home.example", "Origin": ORIGIN, "Cookie": f"__Host-couchloom={secret}"}
    for path, headers in (("/api/v1/assist", good), (SESSION, {**good, **UPGRADE})):
        response = await browser.get(path, headers=headers)
        assert response.status == 403 and (await response.json())["error"]["code"] == "forbidden"
    assert tv.turns == []
    with pytest.raises(Exception, match="Not allowed"):
        rx.voice.status(owner())


async def test_a_browser_session_needs_its_origin(rx, tv, aiohttp_client):
    rx.settings.set("browser.origin", ORIGIN)
    browser = await aiohttp_client(Gateway(rx, "browser").app())
    principal, secret = await pair(rx, "Alex’s iPhone", transport="browser", platform="web")
    trust(rx, principal, **ALL)
    good = {"Host": "cast.home.example", "Origin": ORIGIN, "Cookie": f"__Host-couchloom={secret}"}
    for wrong in ({"Origin": "https://evil.example"}, {"Host": "evil.example"}, {"Origin": None}):
        headers = {k: v for k, v in {**good, **UPGRADE, **wrong}.items() if v is not None}
        assert (await browser.get(SESSION, headers=headers)).status == 403
    ws = await browser.ws_connect(SESSION, headers=good)  # no CSRF header: a browser cannot send one here
    await ws.send_json(typed())
    assert (await said(ws))["state"] == "processing"


# -- turns --------------------------------------------------------------------------------------------------


async def test_a_spoken_turn(rx, tv, phone):
    ws = await phone.socket(speak("tap"))
    ready = await said(ws)
    assert ready == json.loads((VOICE / "ready-listening.json").read_text())["value"]
    turn = tv.turns[0]
    assert isinstance(turn, AssistTurn)
    asked = turn.request
    assert (asked.source, asked.mode, asked.destination) == ("phone_microphone", "tap", "tv")
    assert asked.label == phone.principal.name and asked.conversation_id is None
    assert (await phone.status())["busy"]
    tone = (VOICE / "tone-1s.pcm").read_bytes()
    for at in range(0, len(tone), 640):
        await ws.send_bytes(tone[at : at + 640])
    await until(lambda: len(turn.heard) == len(tone))
    assert turn.heard == tone
    turn.say("state", state="listening")  # no change: not sent
    turn.say("state", state="dreaming")  # not a word of this protocol
    turn.say("transcript", text="turn", final=False)  # nobody said that these would come
    turn.answer()
    messages, close = await rest(ws)
    assert [m["type"] for m in messages] == ["state", "transcript", "result"] and close == 1000
    assert messages[-1] == json.loads((VOICE / "result.json").read_text())["value"]
    assert "conversation" not in json.dumps(messages)
    await until(lambda: turn.closed)
    assert not turn.cancelled and not (await phone.status())["busy"]


async def test_a_held_turn_ends_when_the_phone_says_so(rx, tv, phone):
    tv.answers = True
    ws = await phone.ready(speak("hold"))
    await ws.send_bytes(FRAME)
    await ws.send_json({"type": "audio_end"})
    await ws.send_bytes(FRAME)  # it was on its way
    messages, close = await rest(ws)
    assert messages[-1]["type"] == "result" and close == 1000
    assert tv.turns[0].ended and len(tv.turns[0].heard) == 640


async def test_a_typed_turn(rx, tv, phone):
    ws = await phone.ready(typed("  turn off the hallway light ", destination="silent"))
    turn = tv.turns[0]
    assert (turn.request.text, turn.request.mode) == ("turn off the hallway light", None)
    turn.say("transcript", text="turn off", final=True)  # the phone knows what it typed
    turn.say("response", text="Turned off", final=False)
    turn.say("sing")
    turn.answer()
    messages, close = await rest(ws)
    assert [m["type"] for m in messages] == ["response", "result"]
    assert messages[-1]["spoken"] == "none" and close == 1000


async def test_live_words_when_they_were_promised(rx, tv, phone):
    tv.change(live_transcription=True)
    ws = await phone.socket(speak())
    assert (await said(ws))["live_transcription"] is True
    tv.turns[0].say("transcript", text="x" * 5000, final=False)
    live = await said(ws)
    assert live["final"] is False and len(live["text"]) == 4000


async def test_a_follow_up_goes_on_with_this_devices_conversation(rx, tv, native, phone):
    ws = await phone.ready()
    tv.turns[0].answer("For how long?", follow_up=True, action=False)
    result = (await rest(ws))[0][-1]
    assert result["follow_up"] and result["reply_seconds"] == 30
    assert (await phone.status())["conversation"] == {"open": True, "expires_in": 300}
    other = await phone_of(rx, native, "Sam’s Pixel", **ALL)
    assert not (await other.status())["conversation"]["open"]
    ws = await other.socket(typed())
    assert (await said(ws))["continues"] is False and tv.turns[1].request.conversation_id is None
    tv.turns[1].answer(conversation_id="conversation-2")
    await rest(ws)
    ws = await phone.socket(speak())
    assert (await said(ws))["continues"] is True
    assert tv.turns[2].request.conversation_id == "conversation-1"
    tv.turns[2].answer()
    await rest(ws)
    ws = await phone.socket(typed(new_conversation=True))
    assert (await said(ws))["continues"] is False and tv.turns[3].request.conversation_id is None
    tv.turns[3].answer()
    await rest(ws)
    rx.clock.advance(301)
    assert (await phone.status())["conversation"] == {"open": False, "expires_in": 0}


async def test_a_restarted_assistant_forgets_every_conversation(rx, tv, phone):
    ws = await phone.ready()
    tv.turns[0].answer()
    await rest(ws)
    tv.change(busy=True)
    assert (await phone.status())["conversation"]["open"]
    tv.change(instance=":1.2")
    assert not (await phone.status())["conversation"]["open"]


# -- one turn, one session ----------------------------------------------------------------------------------


async def test_one_turn_for_the_tv_and_one_session_for_a_device(rx, tv, native, phone):
    first = await phone.ready()
    assert await refused(await phone.socket(speak())) == ("conflict", "busy", 1000)
    other = await phone_of(rx, native, "Sam’s Pixel", **ALL)
    assert await refused(await other.socket(typed())) == ("conflict", "busy", 1000)
    assert len(tv.turns) == 1 and not tv.turns[0].cancelled
    tv.turns[0].answer()
    assert (await rest(first))[1] == 1000
    await other.ready(typed())


async def test_a_turn_from_the_tv_itself_is_busy_too(rx, tv, phone):
    tv.refuse = AssistRefused("busy")
    assert await refused(await phone.socket(speak())) == ("conflict", "busy", 1000)
    tv.refuse = None
    await phone.ready()  # a busy that is over blocks nothing


async def test_a_socket_that_leaves_gives_its_place_to_the_next(rx, tv, phone):
    first = await phone.socket()
    second = await phone.socket()
    await first.close()
    await until(lambda: len(rx.voice.sessions) == 1)
    await second.send_json(speak())
    assert (await said(second))["type"] == "ready"


async def test_the_same_request_never_runs_twice(rx, tv, phone):
    start = typed()
    ws = await phone.ready(start)
    tv.turns[0].answer()
    await rest(ws)
    assert await refused(await phone.socket(start)) == ("conflict", "duplicate", 1000)
    assert len(tv.turns) == 1


async def test_the_thirteenth_socket_in_a_minute(rx, tv, native, phone):
    for _ in range(12):
        ws = await phone.socket()
        await ws.close()
    response = await native.get(SESSION, headers={**bearer(phone.token), **UPGRADE})
    assert response.status == 429 and (await response.json())["error"]["code"] == "rate_limited"
    assert 1 <= int(response.headers["Retry-After"]) <= 61
    other = await phone_of(rx, native, "Sam’s Pixel", **ALL)
    await other.ready(typed())  # each device for itself
    rx.clock.advance(61)
    await phone.socket()


# -- what is refused ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("path", sorted((VOICE / "invalid").glob("*.json")), ids=lambda p: p.stem)
async def test_every_invalid_start_of_the_contract(rx, tv, phone, path):
    document = json.loads(path.read_text(encoding="utf-8"))
    answer = document["_error"]
    wanted = (answer["code"], answer["reason"], answer["close"])
    assert await refused(await phone.socket(document["value"])) == wanted
    assert tv.turns == []


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"source": "wake_word"}, ("unsupported", "source", 1000)),
        ({"source": 3}, ("invalid_request", "malformed", 1008)),
        ({"source": ""}, ("invalid_request", "malformed", 1008)),
        ({"destination": "kitchen"}, ("unsupported", "destination", 1000)),
        ({"destination": 3}, ("invalid_request", "malformed", 1008)),
        ({"destination": "kitchen", "volume": 3}, ("invalid_request", "malformed", 1008)),
        ({"audio": {**AUDIO, "encoding": "opus"}}, ("unsupported", "encoding", 1000)),
        ({"audio": {**AUDIO, "encoding": 3}}, ("invalid_request", "malformed", 1008)),
        ({"audio": {**AUDIO, "bits": 8}}, ("invalid_request", "malformed", 1008)),
        ({"mode": "wake"}, ("invalid_request", "malformed", 1008)),
        ({"conversation_id": "conversation-1"}, ("invalid_request", "malformed", 1008)),
        ({"command_id": "x" * 65}, ("invalid_request", "malformed", 1008)),
    ],
)
async def test_starts_that_ask_for_something_else(rx, tv, phone, change, reason):
    assert await refused(await phone.socket({**speak(), **change})) == reason
    assert tv.turns == []


@pytest.mark.parametrize(
    "raw", ["{", "[]", "3", '{"type": 3}', '{"type": ["start"]}', '{"kind": 1}', "[" * 8000]
)
async def test_messages_that_are_none(rx, tv, phone, raw):
    ws = await phone.socket()
    await ws.send_str(raw)
    assert await refused(ws) == ("invalid_request", "malformed", 1008)
    ws = await phone.ready()
    await ws.send_str(raw)
    assert await refused(ws) == ("invalid_request", "malformed", 1008)
    assert tv.turns[0].cancelled


async def test_messages_at_the_wrong_time(rx, tv, phone):
    wrong = ("invalid_request", "unexpected", 1008)
    for message in ({"type": "cancel"}, {"type": "audio_end"}):
        ws = await phone.socket(message)
        assert await refused(ws) == wrong
    ws = await phone.socket()
    await ws.send_bytes(FRAME)
    assert await refused(ws) == wrong
    ws = await phone.ready()
    await ws.send_json(speak())
    assert await refused(ws) == wrong
    ws = await phone.ready()
    await ws.send_json({"type": "audio_end"})
    await ws.send_json({"type": "audio_end"})
    assert await refused(ws) == wrong
    for late in ({"type": "audio_end"}, FRAME):  # nothing to hear in a typed request
        ws = await phone.ready(typed())
        await (ws.send_bytes(late) if isinstance(late, bytes) else ws.send_json(late))
        assert await refused(ws) == wrong
    assert all(turn.cancelled for turn in tv.turns)


async def test_before_ready_only_cancel_makes_sense(rx, tv, phone):
    tv.opening.clear()
    ws = await phone.socket(speak())
    await ws.send_bytes(FRAME)
    assert await refused(ws) == ("invalid_request", "unexpected", 1008)
    ws = await phone.socket(speak())
    await ws.send_json({"type": "cancel"})
    messages, close = await rest(ws)
    assert messages == [{"type": "cancelled", "reason": "client"}] and close == 1000
    assert tv.turns == [] and rx.voice.running is None


@pytest.mark.parametrize("size", [0, 318, 641, 3202])
async def test_a_frame_of_the_wrong_size(rx, tv, phone, size):
    ws = await phone.ready()
    await ws.send_bytes(bytes(size))
    assert await refused(ws) == ("invalid_request", "malformed", 1008)
    assert tv.turns[0].cancelled and not tv.turns[0].heard


async def test_a_message_that_is_far_too_large(rx, tv, phone):
    ws = await phone.ready()
    await ws.send_bytes(bytes(ASSIST_LIMITS["message_max"] + 2))
    assert (await rest(ws)) == ([], 1009)
    await until(lambda: rx.voice.running is None)
    assert tv.turns[0].cancelled


async def test_the_permission_of_each_source(rx, tv, native):
    phone = await phone_of(rx, native, assist_use=True, assist_text=True)
    ws = await phone.socket(speak())
    [error], close = await rest(ws)
    assert error == json.loads((VOICE / "error-permission.json").read_text())["value"] and close == 1000
    await phone.ready(typed())
    other = await phone_of(rx, native, "Sam’s Pixel", assist_use=True, assist_remote_audio=True)
    [error], _ = await rest(await other.socket(typed()))
    assert (error["code"], error["message"]) == ("forbidden", gateway_message("text"))
    third = await phone_of(rx, native, "Kim’s Pixel", assist_remote_audio=True, assist_text=True)
    with pytest.raises(WSServerHandshakeError):  # the other two do nothing without the first
        await third.socket()


def gateway_message(source):
    from couchloom_receiver.voice import NOT_ALLOWED

    return NOT_ALLOWED[source]


@pytest.mark.parametrize("reason", ["not_installed", "outdated", "not_configured", "disconnected", "locked"])
async def test_an_assistant_that_cannot(rx, tv, phone, reason):
    tv.change(reason=reason, audio=False, text=False)
    assert await refused(await phone.socket(speak())) == ("unavailable", reason, 1000)
    assert tv.turns == []


async def test_a_source_or_a_place_the_assistant_does_not_offer(rx, tv, phone):
    tv.change(audio=False, destinations=("tv",))
    assert await refused(await phone.socket(speak())) == ("unsupported", "source", 1000)
    silent = typed(destination="silent")
    assert await refused(await phone.socket(silent)) == ("unsupported", "destination", 1000)


async def test_a_receiver_without_the_plugin(paths, aiohttp_client):
    receiver, _ = make_receiver(paths)
    receiver.registry.assistant = None
    await receiver.start()
    native = await aiohttp_client(Gateway(receiver, "native").app())
    phone = await phone_of(receiver, native, **ALL)
    assert (await phone.status())["reason"] == "not_installed"
    assert await refused(await phone.socket(typed())) == ("unavailable", "not_installed", 1000)
    await receiver.stop()


async def test_an_update_waits_for_a_turn(rx, tv, phone):
    assert rx.busy_reason() is None
    ws = await phone.ready()
    assert rx.busy_reason() == "assistant"
    tv.turns[0].say("state", state="responding")
    assert rx.busy_reason() == "assistant"
    tv.turns[0].answer()
    await rest(ws)
    assert rx.busy_reason() is None
    ws = await phone.ready(typed())  # its phone goes away, and it runs on
    await ws.close()
    await until(lambda: not rx.voice.slots)
    assert rx.busy_reason() == "assistant"
    tv.turns[1].answer()
    await until(lambda: rx.busy_reason() is None)


# -- limits -------------------------------------------------------------------------------------------------


async def test_no_start_in_time(rx, tv, phone):
    ws = await phone.socket()
    rx.clock.advance(4.9)
    await asyncio.sleep(0.05)
    assert not ws.closed and len(rx.voice.sessions) == 1
    rx.clock.advance(0.2)
    assert await rest(ws) == ([], 4408)


async def test_audio_faster_than_speech(rx, tv, phone):
    ws = await phone.ready()
    for _ in range(31):
        await ws.send_bytes(bytes(3200))
    [error], close = await rest(ws)
    assert error == json.loads((VOICE / "error-overflow.json").read_text())["value"] and close == 4409
    assert len(tv.turns[0].heard) == 96000 and tv.turns[0].cancelled


async def test_a_full_start_buffer_and_then_live_audio(rx, tv, phone):
    ws = await phone.ready()
    for _ in range(20):  # two seconds at once
        await ws.send_bytes(bytes(3200))
    turn = tv.turns[0]
    await until(lambda: len(turn.heard) == 64000)
    for number in range(1, 151):  # three seconds at the speed of speech
        rx.clock.advance(0.02)
        await ws.send_bytes(FRAME)
        await until(lambda sent=number: len(turn.heard) == 64000 + 640 * sent)
    turn.answer()
    assert (await rest(ws))[1] == 1000


@pytest.mark.parametrize(("mode", "seconds"), [("hold", 32), ("tap", 75)])
async def test_more_audio_than_a_turn_may_have(rx, tv, phone, mode, seconds):
    ws = await phone.ready(speak(mode))
    turn = tv.turns[0]
    for second in range(seconds):
        for _ in range(10):
            await ws.send_bytes(bytes(3200))
        await until(lambda done=second: len(turn.heard) == 32000 * (done + 1))
        rx.clock.advance(1)
    await ws.send_bytes(FRAME)
    assert await refused(ws) == ("too_large", "too_long", 4409)


async def test_no_turn_has_more_than_ninety_seconds_of_audio(rx, tv, phone):
    tv.change(hold_seconds=600.0)
    await phone.ready()
    [session] = rx.voice.sessions
    assert session.audio_limit == 90 * 32000


async def test_speech_that_stops_coming(rx, tv, phone):
    ws = await phone.ready()
    rx.clock.advance(2.9)
    await ws.send_bytes(FRAME)
    await until(lambda: tv.turns[0].heard)
    rx.clock.advance(2.9)
    await asyncio.sleep(0.05)
    assert rx.voice.running is not None
    rx.clock.advance(0.2)
    assert await refused(ws) == ("unavailable", "stalled", 1000)
    assert tv.turns[0].cancelled


async def test_an_assistant_that_does_not_take_the_audio(rx, tv, phone):
    ws = await phone.ready()
    tv.turns[0].takes = False
    await ws.send_bytes(FRAME)
    assert await refused(ws) == ("unavailable", "stalled", 1000)


async def test_no_stall_once_the_speech_is_over_and_an_end_to_everything(rx, tv, phone):
    ws = await phone.ready()
    await ws.send_json({"type": "audio_end"})
    await until(lambda: tv.turns[0].ended)
    rx.clock.advance(199)
    await asyncio.sleep(0.05)
    assert rx.voice.running is not None
    rx.clock.advance(1)
    [error], close = await rest(ws)
    assert (error["code"], error["reason"], error["action_may_have_run"], close) == (
        "expired",
        "timeout",
        True,
        1000,
    )
    assert tv.turns[0].cancelled


async def test_a_phone_that_does_not_read(rx, tv, phone, monkeypatch):
    """Too much waits for it: its socket goes, and a request it made in full runs on."""
    ws = await phone.ready()
    await ws.send_json({"type": "audio_end"})
    turn, [session] = tv.turns[0], rx.voice.sessions
    await until(lambda: turn.ended)
    gate = asyncio.Event()
    real = session.outbox.get

    async def slow():
        await gate.wait()
        return await real()

    monkeypatch.setattr(session.outbox, "get", slow)
    turn.say("state", state="responding")
    turn.say("response", text="0", final=False)
    for number in range(70):
        turn.say("response", text=str(number), final=False)
    await until(lambda: not session.attached)
    assert rx.voice.running is session and not turn.cancelled
    gate.set()
    messages, close = await rest(ws)
    assert close == 4409 and len(messages) <= 2
    turn.answer()
    await until(lambda: rx.voice.running is None)
    assert (await phone.status())["conversation"]["open"]


async def test_a_phone_that_does_not_read_while_it_speaks(rx, tv, phone):
    await phone.ready()
    [session] = rx.voice.sessions
    for number in range(70):
        session._send({"type": "response", "text": str(number), "final": False})
    assert tv.turns[0].cancelled and session.ended and session.close_code == 4409
    session._send({"type": "state", "state": "listening"})  # to nobody


async def test_the_last_message_can_be_one_too_many(rx, tv, phone):
    await phone.ready()
    [session] = rx.voice.sessions
    for number in range(64):
        session._send({"type": "response", "text": str(number), "final": False})
    session.fail("internal")
    assert session.ended and session.close_code == 4409 and rx.voice.running is None


async def test_a_phone_that_does_not_answer_the_close(rx, tv, phone, monkeypatch):
    monkeypatch.setattr(gateway, "VOICE_CLOSE_TIMEOUT", 0.05)
    ws = await phone.client.ws_connect(SESSION, headers=bearer(phone.token), autoclose=False)
    await ws.send_json(speak())
    await said(ws)
    tv.turns[0].answer()
    messages, close = await rest(ws)
    assert messages[-1]["type"] == "result" and close == 1000
    transport = ws._response.connection.transport
    await until(transport.is_closing)


async def test_the_last_message_survives_audio_on_its_way(rx, tv, phone):
    """The TV ends the turn while the phone still sends: the phone gets the reason, not a reset."""
    ws = await phone.ready()
    tv.turns[0].say("error", code="timeout", reason="no_speech", sent=False)
    for _ in range(25):
        await ws.send_bytes(FRAME)
    assert await refused(ws) == ("expired", "no_speech", 1000)


async def test_a_phone_whose_connection_takes_nothing(rx, tv, phone, monkeypatch):
    monkeypatch.setattr(gateway, "VOICE_SEND_TIMEOUT", 0.05)

    async def stuck(*_, **__):
        await asyncio.sleep(30)

    monkeypatch.setattr("aiohttp.web.WebSocketResponse.send_json", stuck)
    ws = await phone.socket(speak())
    assert (await ws.receive(timeout=5)).type in (WSMsgType.CLOSED, WSMsgType.ERROR, WSMsgType.CLOSE)
    await until(lambda: rx.voice.running is None)
    assert all(turn.cancelled for turn in tv.turns)


# -- how a turn ends ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("state", ["listening", "processing", "executing", "responding"])
async def test_the_phone_cancels(rx, tv, phone, state):
    ws = await phone.ready()
    if state != "listening":
        tv.turns[0].say("state", state=state)
        assert await said(ws) == {"type": "state", "state": state}
    await ws.send_json({"type": "cancel"})
    await ws.send_json({"type": "cancel"})
    messages, close = await rest(ws)
    assert messages == [{"type": "cancelled", "reason": "client"}] and close == 1000
    assert tv.turns[0].cancelled
    await until(lambda: tv.turns[0].closed)


@pytest.mark.parametrize("state", ["listening", "processing", "responding"])
@pytest.mark.parametrize("how", ["revoked", "signed_out", "rotated", "use", "source"])
async def test_the_owner_ends_it_at_once(rx, tv, native, phone, state, how):
    waiting = await phone.socket()  # an open socket of the same phone goes too
    await waiting.close()
    ws = await phone.ready()
    if state != "listening":
        tv.turns[0].say("state", state=state)
        await said(ws)
    ident = phone.principal.id
    if how == "revoked":
        rx.revoke(ident)
    elif how == "signed_out":
        assert (await native.delete("/api/v1/session", headers=bearer(phone.token))).status == 200
    elif how == "rotated":
        assert (await native.post("/api/v1/session/rotate", headers=bearer(phone.token))).status == 200
    else:
        key = "assist_use" if how == "use" else "assist_remote_audio"
        rx.set_permission(rx.owner(), ident, key, False)
    assert tv.turns[0].cancelled  # before anything else is said to anybody
    messages, close = await rest(ws)
    gone = how in ("revoked", "signed_out", "rotated")
    assert messages == [{"type": "cancelled", "reason": "revoked" if gone else "permission"}]
    assert close == (4401 if gone else 4403)
    assert rx.voice.running is None


async def test_another_permission_ends_nothing(rx, tv, phone):
    ws = await phone.ready()
    rx.set_permission(rx.owner(), phone.principal.id, "assist_text", False)
    rx.set_permission(rx.owner(), phone.principal.id, "remote", True)
    tv.turns[0].answer()
    assert (await rest(ws))[0][-1]["type"] == "result"


async def test_a_permission_that_goes_between_upgrade_and_start(rx, tv, phone):
    ws = await phone.socket()
    rx.set_permission(rx.owner(), phone.principal.id, "assist_remote_audio", False)
    await ws.send_json(speak())
    assert await refused(ws) == ("forbidden", "permission", 1000)
    ws = await phone.socket()
    rx.set_permission(rx.owner(), phone.principal.id, "assist_use", False)
    assert await rest(ws) == ([{"type": "cancelled", "reason": "permission"}], 4403)


async def test_a_removed_or_refused_device_leaves_no_conversation(rx, tv, native, phone):
    for end in (lambda i: rx.set_permission(rx.owner(), i, "assist_use", False), rx.revoke):
        ws = await phone.ready(typed())
        tv.turns[-1].answer()
        await rest(ws)
        assert rx.voice.conversations.open
        end(phone.principal.id)
        assert not rx.voice.conversations.open
        if rx.store.device(phone.principal.id):
            rx.set_permission(rx.owner(), phone.principal.id, "assist_use", True)
    assert not rx.voice.seen.ids


async def test_a_turn_that_outlived_its_phone_ends_when_the_phone_is_removed(rx, tv, phone):
    ws = await phone.ready(typed())
    await ws.close()
    await until(lambda: not next(iter(rx.voice.sessions)).attached)
    assert not tv.turns[0].cancelled
    rx.revoke(phone.principal.id)
    assert tv.turns[0].cancelled and rx.voice.running is None


@pytest.mark.parametrize("mode", ["hold", "tap"])
async def test_a_socket_lost_while_speaking_cancels(rx, tv, phone, mode):
    """Half a sentence is never carried out."""
    ws = await phone.ready(speak(mode))
    await ws.send_bytes(FRAME)
    ws._response.connection.transport.abort()  # no goodbye
    await until(lambda: rx.voice.running is None)
    assert tv.turns[0].cancelled and not tv.turns[0].ended


async def test_a_socket_lost_after_the_request_lets_it_run(rx, tv, native, phone):
    for start in (speak(), typed()):
        ws = await phone.ready(start)
        turn = tv.turns[-1]
        if start["source"] != "text":
            await ws.send_json({"type": "audio_end"})
            await until(lambda now=turn: now.ended)
        ws._response.connection.transport.abort()
        await until(lambda: not next(iter(rx.voice.sessions)).attached)
        assert not turn.cancelled and (await phone.status())["busy"]
        assert await refused(await phone.socket(typed())) == ("conflict", "busy", 1000)
        turn.answer()
        await until(lambda: rx.voice.running is None)
        assert not turn.cancelled and (await phone.status())["conversation"]["open"]


async def test_a_socket_lost_while_the_assistant_is_asked(rx, tv, phone):
    tv.opening.clear()
    ws = await phone.socket(typed())
    await until(lambda: rx.voice.running is not None)
    await ws.close()
    await until(lambda: rx.voice.running is None)
    tv.opening.set()
    await asyncio.sleep(0.02)
    assert tv.turns == []


async def test_the_assistant_cancels(rx, tv, phone):
    for reason in ("tv", "locked"):
        ws = await phone.ready()
        tv.turns[-1].say("cancelled", reason=reason)
        assert await rest(ws) == ([{"type": "cancelled", "reason": reason}], 1000)
    for reason, wanted in (("shutdown", "assist_gone"), ("caller", "internal")):
        ws = await phone.ready()
        tv.turns[-1].say("cancelled", reason=reason)
        assert (await refused(ws))[1] == wanted


@pytest.mark.parametrize(
    ("event", "wanted"),
    [
        ({"code": "timeout", "reason": "no_speech", "sent": False}, ("expired", "no_speech", 1000, False)),
        ({"code": "timeout", "reason": "timeout", "sent": True}, ("expired", "timeout", 1000, True)),
        ({"code": "internal", "reason": "speech", "sent": False}, ("internal", "speech", 1000, False)),
        ({"code": "internal", "reason": "intent", "sent": True}, ("internal", "intent", 1000, True)),
        (
            {"code": "invalid_request", "reason": "overflow", "sent": False},
            ("too_large", "overflow", 4409, False),
        ),
        ({"code": "unavailable", "reason": "disconnected"}, ("unavailable", "disconnected", 1000, True)),
        ({"code": "internal", "reason": "novel", "sent": False}, ("internal", "internal", 1000, False)),
        ({}, ("internal", "internal", 1000, True)),
    ],
)
async def test_the_assistant_fails(rx, tv, phone, event, wanted):
    ws = await phone.ready()
    tv.turns[0].say("error", message="turn off the hallway light", **event)
    [error], close = await rest(ws)
    assert (error["code"], error["reason"], close, error["action_may_have_run"]) == wanted
    assert "hallway" not in error["message"]
    if event.get("reason") == "overflow":  # not the phone's doing, and it says so
        assert error["message"] == "Home Assistant was too slow to take the speech"


async def test_the_assistant_vanishes(rx, tv, phone):
    ws = await phone.ready()
    tv.turns[0].vanish()
    [error], _ = await rest(ws)
    assert (error["reason"], error["action_may_have_run"]) == ("assist_gone", False)
    ws = await phone.ready()
    await ws.send_json({"type": "audio_end"})
    await until(lambda: tv.turns[1].ended)
    tv.turns[1].vanish()
    [error], close = await rest(ws)
    assert error == json.loads((VOICE / "error-assist-gone.json").read_text())["value"] and close == 1000


async def test_an_end_that_crosses_the_assistants_own(rx, tv, phone):
    ws = await phone.ready(speak("tap"))
    tv.turns[0].say("state", state="processing")
    await said(ws)
    await ws.send_bytes(FRAME)
    await ws.send_json({"type": "audio_end"})
    await asyncio.sleep(0.05)
    assert not tv.turns[0].ended and not tv.turns[0].heard
    tv.turns[0].answer()
    assert (await rest(ws))[0][-1]["type"] == "result"


async def test_an_answer_to_open_that_never_came(rx, tv, phone):
    tv.refuse = AssistRefused("assist_gone", action_may_have_run=True)
    [error], _ = await rest(await phone.socket(typed()))
    assert error["reason"] == "assist_gone" and error["action_may_have_run"]


async def test_the_receiver_stops(rx, tv, native, phone):
    ws = await phone.ready()
    await rx.stop()
    assert await rest(ws) == ([{"type": "cancelled", "reason": "shutdown"}], 1001)
    assert tv.turns[0].cancelled and tv.turns[0].closed


async def test_the_receiver_stops_after_the_phone_left(rx, tv, phone):
    ws = await phone.ready(typed())
    await ws.close()
    await until(lambda: not next(iter(rx.voice.sessions)).attached)
    await rx.stop()
    assert tv.turns[0].closed and not tv.turns[0].cancelled  # the assistant finishes what was asked


async def test_the_server_does_not_wait_for_an_open_session(rx, tv, aiohttp_client):
    client = await aiohttp_client(Gateway(rx, "native").app())
    phone = await phone_of(rx, client, **ALL)
    ws = await phone.ready()
    reading = asyncio.ensure_future(rest(ws))
    async with asyncio.timeout(5):
        await client.server.close()
    assert (await reading)[1] == 1001


async def test_nothing_is_remembered_over_a_restart(paths, aiohttp_client):
    receiver, fakes = make_receiver(paths)
    await receiver.start()
    native = await aiohttp_client(Gateway(receiver, "native").app())
    phone = await phone_of(receiver, native, **ALL)
    start = typed()
    ws = await phone.ready(start)
    assert (await rest(ws))[0][-1]["type"] == "result"
    await receiver.stop()
    for path in (
        p for folder in (paths.state_dir, paths.config_dir) for p in folder.rglob("*") if p.is_file()
    ):
        data = path.read_bytes()
        for private in (b"hallway", b"Turned off", b"conversation-1", start["command_id"].encode()):
            assert private not in data, path.name
    again, fakes = make_receiver(paths)
    await again.start()
    assert not again.voice.conversations.open and fakes.assistant.turns == []  # and nothing runs again
    await again.stop()


async def test_a_plugin_that_breaks(rx, tv, phone, caplog):
    tv.broken = True
    [error], _ = await rest(await phone.socket(typed()))
    assert (error["code"], error["reason"]) == ("internal", "internal")
    assert "hallway" not in caplog.text


async def test_looking_at_the_assistant_goes_on_after_a_failure(paths, caplog):
    receiver, fakes = make_receiver(paths)
    fakes.assistant.broken = True
    receiver.voice.poll = 0.01
    await receiver.start()
    await until(lambda: caplog.text.count("could not be looked at") > 1)
    await receiver.stop()
    assert fakes.assistant.listeners == []


# -- who learns what ----------------------------------------------------------------------------------------


async def test_the_snapshot_and_the_event_are_for_those_who_may(rx, tv, native, phone):
    other = await phone_of(rx, native, "Sam’s Pixel")
    mine, snapshot = rx.subscribe(rx.authenticate(phone.token, "native"), "ws")
    theirs, bare = rx.subscribe(rx.authenticate(other.token, "native"), "ws")
    screen, full = rx.subscribe(rx.owner(), "ui")
    assert snapshot["assist"] == {"available": True, "reason": None}
    assert not [s for s in (bare, full, rx.snapshot(publisher())) if "assist" in s]
    schemas.validate("snapshot", snapshot)
    tv.change(busy=True)  # not announced
    tv.change(reason="locked", audio=False, text=False)

    def events(sub):
        out = []
        while not sub.queue.empty():
            out.append(sub.queue.get_nowait())
        return [e for e in out if e["event"] == "assist"]

    [event] = events(mine)
    schemas.validate("event", event)
    assert event["data"] == {"available": False, "reason": "locked"}
    assert events(theirs) == events(screen) == []
    rx.set_permission(rx.owner(), other.principal.id, "assist_use", True)
    assert [e["data"]["reason"] for e in events(theirs)] == ["locked"] and events(mine) == []
    rx.set_permission(rx.owner(), other.principal.id, "assist_use", False)
    assert events(theirs) == [] and rx._view_assist(theirs.principal) is HIDE


async def test_a_turn_is_private_to_its_socket(rx, tv, native, phone, caplog):
    caplog.set_level(logging.DEBUG)
    other = await phone_of(rx, native, "Sam’s Pixel", **ALL)
    waiting = await other.socket()
    subs = [
        rx.subscribe(p, k)[0] for p, k in ((rx.owner(), "ui"), (rx.authenticate(other.token, "native"), "ws"))
    ]
    await asyncio.sleep(0.3)  # longer than a publisher waits
    published = len(fakes_of(rx).publisher.snapshots)
    ws = await phone.ready(typed())
    turn = tv.turns[0]
    turn.say("response", text="Turned off", final=False)
    turn.answer()
    assert (await rest(ws))[0][-1]["type"] == "result"
    assert all(sub.queue.empty() for sub in subs)
    await asyncio.sleep(0.3)
    assert len(fakes_of(rx).publisher.snapshots) == published
    with pytest.raises(TimeoutError):
        await waiting.receive(timeout=0.05)
    assert "hallway" not in json.dumps(rx.history_list(rx.owner()))
    ours = [r.getMessage() for r in caplog.records if r.name.startswith("couchloom")]
    [line] = [m for m in ours if m.startswith("Voice turn")]
    assert phone.principal.id in line and "text, typed, to tv" in line and line.endswith("result")
    everything = "\n".join(ours)
    for private in ("hallway", "Turned off", "conversation-1", phone.token, phone.principal.name):
        assert private not in everything
