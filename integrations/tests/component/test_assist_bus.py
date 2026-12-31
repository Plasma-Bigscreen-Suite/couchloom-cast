"""The assistant port against the fake Assist, with real descriptors on a private bus; and the fake against
the fixtures Couchloom Assist shares with us (``fixtures/assist-input``, copied unchanged)."""

import asyncio
import contextlib
import gc
import hashlib
import json
import logging
import os
import socket
from pathlib import Path

import pytest
from couchloom_protocol.ports import Assistant as AssistantPort
from couchloom_protocol.ports import AssistRefused, AssistRequest, AssistState, AssistTurn
from dbus_next import Message
from dbus_next.service import ServiceInterface, method

from couchloom_integrations import assist
from couchloom_integrations.assist import Assistant, Frames, Turn, frame
from couchloom_integrations.bus import SessionBus, call
from couchloom_integrations.home_assistant import CastCore, CastService
from couchloom_integrations.receiver_client import UiSocketReceiver
from couchloom_integrations.settings import HomeAssistantSettings
from couchloom_integrations.testing import FakeAssist, Script
from couchloom_integrations.testing.fakes import connect

SHARED = Path(__file__).parents[1] / "fixtures" / "assist-input"
FLOWS = sorted(p.stem for p in (SHARED / "flows").glob("*.json"))
SPEAK = AssistRequest("phone_microphone", "tv", "Pixel 8", mode="hold")
TYPE = AssistRequest("text", "silent", "Pixel 8", text="turn off the hallway light", conversation_id="c1")


def shared(name):
    return json.loads((SHARED / f"{name}.json").read_text(encoding="utf-8"))["value"]


async def until(check, within=5.0):
    async with asyncio.timeout(within):
        while not check():  # noqa: ASYNC110
            await asyncio.sleep(0.01)


async def everything(turn):
    out = []
    while (event := await asyncio.wait_for(turn.receive(), 5)) is not None:
        out.append(dict(event))
    return out


@pytest.fixture
async def tv(private_bus):
    """The plugin's side: the shared connection that owns org.bigscreen.Cast, and the port on it."""
    bus = SessionBus(private_bus.address)
    cast = CastService(bus, CastCore(HomeAssistantSettings(), UiSocketReceiver()))
    port = Assistant(bus, ensure_owner=cast.ensure)
    port.address = private_bus.address
    yield port
    bus.close()


@pytest.fixture
async def fake(private_bus):
    made = await FakeAssist().start(private_bus.address)
    yield made
    made.go.set()
    made.stop()


# -- the shared fixtures ------------------------------------------------------------------------------------


def test_the_shared_fixtures_are_an_unchanged_copy():
    listed = {}
    for line in (SHARED / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split(maxsplit=1)
        listed[name.removeprefix("./")] = digest
    there = {str(p.relative_to(SHARED)) for p in SHARED.rglob("*") if p.is_file() and p.name != "SHA256SUMS"}
    assert set(listed) == there
    for name, digest in listed.items():
        assert hashlib.sha256((SHARED / name).read_bytes()).hexdigest() == digest, name


@pytest.mark.parametrize("cut", [1, 7, 4096])
def test_the_codec_reads_the_shared_stream_however_it_is_cut(cut):
    raw = (SHARED / "frames.bin").read_bytes()
    frames, got = Frames(), []
    for start in range(0, len(raw), cut):
        got += frames.feed(raw[start : start + cut])
    wanted = [bytes.fromhex(f["audio_hex"]) if "audio_hex" in f else f["json"] for f in shared("frames")]
    assert got == wanted


def test_the_shared_state_is_understood():
    state = assist.read_state(shared("state-remote-input"), ":1.5")
    assert state == AssistState(None, True, True, ("tv", "silent"), instance=":1.5")


def _script(home):
    failing = {
        "stt-no-text-recognized": {"code": "timeout", "reason": "no_speech", "sent": False},
        "intent-failed": {"code": "internal", "reason": "intent", "sent": True},
    }.get(home.get("stt_error") or home.get("intent_error"))
    return Script(
        transcript=home["transcript"],
        answer=home["answer"],
        conversation=home["conversation"],
        vad_bytes=home["vad_bytes"],
        action=home.get("action", True),
        follow_up=home.get("continue_conversation", False),
        deltas=home.get("deltas", []),
        error=failing,
    )


@pytest.mark.parametrize("name", FLOWS)
async def test_the_fake_plays_every_shared_flow(name, private_bus, tv, fake):
    """So what passes against the fake is right by Couchloom Assist's own account too."""
    flow = shared(f"flows/{name}")
    fake.script = _script(flow["home_assistant"])
    assert await tv.ensure_owner()
    bus = await tv.bus.get()
    loop, frames, events = asyncio.get_running_loop(), Frames(), []
    ours, closed = None, False
    for step in flow["steps"]:
        if "open" in step:
            ours, theirs = socket.socketpair()
            ours.setblocking(False)
            assert await tv._hand_over(bus, json.dumps(step["open"]), theirs) is None
        elif "reply" in step:
            assert fake.turns[-1].first == step["reply"]["state"]
        elif step["from"] == "cast":
            if "audio_bytes" in step:
                await loop.sock_sendall(ours, frame(1, bytes(step["audio_bytes"])))
            elif "message" in step:
                await loop.sock_sendall(ours, frame(2, json.dumps(step["message"]).encode()))
            elif "bytes" in step:
                await loop.sock_sendall(ours, bytes.fromhex(step["bytes"]))
            else:
                await until(lambda: not fake.turns[-1].heard.is_set() or fake.turns[-1].state != "listening")
                ours.close()
        elif step["from"] == "television":
            await until(lambda: fake.turns[-1].audio)
            if step.get("locked"):
                fake.changed(locked=True)
            else:
                fake.cancel_at_the_tv()
        else:
            while not events and not closed:
                data = await asyncio.wait_for(loop.sock_recv(ours, 65536), 5)
                closed = not data
                events += frames.feed(data)
            if step.get("close"):
                assert closed and not events
            else:
                wanted, got = step["message"], events.pop(0)
                assert {k: v for k, v in got.items() if k != "message"} == {
                    k: v for k, v in wanted.items() if k != "message"
                }
    await until(lambda: fake.turns[-1].outcome is not None)
    if name == "gone-listening":
        assert fake.turns[-1].outcome == "gone"
    if name == "gone-after-end":
        assert fake.turns[-1].outcome == "result"
    ours.close()


# -- what it takes now --------------------------------------------------------------------------------------


async def test_it_follows_the_assistant(private_bus, tv):
    seen = []
    stop = tv.subscribe(seen.append)
    await tv.refresh()
    assert tv.state() == AssistState() and seen == []  # nothing changed: nobody there
    fake = await FakeAssist().start(private_bus.address)
    await until(lambda: tv.state().reason is None)
    first = tv.state()
    assert first.audio and first.text and first.instance == fake.bus.unique_name
    fake.changed(connected=False)
    await until(lambda: tv.state().reason == "disconnected")
    fake.changed(configured=False)
    await until(lambda: tv.state().reason == "not_configured")
    fake.changed(configured=True, connected=True, locked=True)
    await until(lambda: tv.state().reason == "locked")
    assert not tv.state().audio and tv.state().destinations == ("tv", "silent")
    fake.stop()
    await until(lambda: tv.state().reason == "not_installed")
    count = len(seen)
    stop()
    old = await FakeAssist(remote_input=False).start(private_bus.address)
    await until(lambda: tv.state().reason == "outdated")
    assert len(seen) == count
    old.stop()


async def test_a_hanging_assistant(private_bus, tv, fake, monkeypatch):
    monkeypatch.setattr("couchloom_integrations.bus.CALL_TIMEOUT_S", 0.1)
    monkeypatch.setitem(call.__kwdefaults__, "timeout_s", 0.1)
    fake.hangs = True
    await tv.refresh()
    assert tv.state().reason == "disconnected"  # never answered
    fake.hangs = False
    await tv.refresh()
    before = tv.state()
    assert before.reason is None
    fake.hangs = True
    await tv.refresh()
    assert tv.state() is before  # it said so, and is still the same process


@pytest.mark.parametrize("reply", ["nonsense", "[]", '{"ok": false}', '{"ok": true, "result": 3}'])
async def test_an_unreadable_state_is_an_outdated_assistant(tv, fake, reply):
    fake.state_reply = reply
    await tv.refresh()
    assert tv.state().reason == "outdated"


@pytest.mark.parametrize("value", ["15", True, None, -1, 0, 1e9, float("nan"), float("inf")])
def test_odd_limits_are_the_defaults(value):
    remote = {"protocol": 1, "audio": True, "max_hold": value, "listen_timeout": 20, "destinations": "tv"}
    state = assist.read_state({"remote_input": remote, "home_assistant": 3}, ":1.1")
    assert (state.hold_seconds, state.listen_seconds, state.destinations) == (30.0, 20.0, ())
    assert state.audio and not state.text and state.reason is None


def test_an_odd_home_assistant_block_is_not_configured():
    state = assist.read_state({"remote_input": {"protocol": 1}, "home_assistant": 3}, ":1.1")
    assert state.reason == "not_configured"


@pytest.mark.parametrize(
    ("name", "wanted"),
    [
        ("Pixel 8", "Pixel 8"),
        ("  A\nB\u2028C  ", "A B C"),
        ("\x07\ud800", "Phone"),
        ("x" * 39 + " yz", "x" * 39),
    ],
)
def test_a_label_is_one_the_assistant_takes(name, wanted):
    assert assist.label(name) == wanted


def test_a_request_does_not_show_what_was_typed():
    assert "hallway" not in repr(TYPE) and "c1" not in repr(TYPE)


# -- turns --------------------------------------------------------------------------------------------------


async def test_a_spoken_turn(tv, fake):
    assert isinstance(tv, AssistantPort)
    turn = await tv.open(SPEAK)
    assert isinstance(turn, Turn) and isinstance(turn, AssistTurn)
    asked = fake.turns[0].request
    assert set(asked) == set(shared("open-audio-hold")) and asked["mode"] == "hold"
    assert (asked["input"], asked["label"], asked["conversation_id"]) == ("audio", "Pixel 8", None)
    spoken = os.urandom(6400)
    assert await turn.audio(spoken[:3200]) and await turn.audio(spoken[3200:])
    turn.end()
    events = await everything(turn)
    assert [e["type"] for e in events] == ["state", "transcript", "state", "result"]
    assert events[-1]["conversation_id"] and fake.turns[0].audio == spoken
    assert await turn.audio(bytes(640))  # nobody there any more: `receive` has said so
    await turn.close()


async def test_a_typed_turn(tv, fake):
    turn = await tv.open(TYPE)
    asked = fake.turns[0].request
    assert set(asked) == set(shared("open-text")) and "mode" not in asked
    assert (asked["text"], asked["conversation_id"]) == (TYPE.text, "c1")
    assert (await everything(turn))[-1]["spoken"] == "none"
    await turn.close()


async def test_a_typed_turn_can_be_held_up(tv, fake):
    fake.stops_at = "processing"
    turn = await tv.open(TYPE)
    fake.go.set()
    assert (await everything(turn))[-1]["type"] == "result"
    assert await turn.receive() is None
    await turn.close()
    assert await turn.receive() is None


async def test_partial_text_and_a_failure_while_listening(tv, fake):
    failure = {"code": "timeout", "reason": "no_speech", "sent": False}
    fake.script = Script(partial="turn off", error=failure, error_while_listening=True)
    turn = await tv.open(SPEAK)
    partial, error = await everything(turn)
    assert partial == {"type": "transcript", "text": "turn off", "final": False}
    assert error["reason"] == "no_speech" and fake.turns[0].outcome == "error/no_speech"
    await turn.close()


async def test_audio_after_the_end_of_speech_is_dropped(tv, fake):
    fake.script, fake.stops_at = Script(vad_bytes=640), "processing"
    turn = await tv.open(AssistRequest("phone_microphone", "tv", "Pixel 8", mode="tap"))
    await turn.audio(bytes(640))
    assert (await turn.receive())["state"] == "processing"
    await turn.audio(bytes(640))
    turn.end()
    await asyncio.sleep(0.05)
    assert len(fake.turns[0].audio) == 640
    turn.cancel()
    await turn.close()


async def test_a_tap_is_the_assistants_listen(tv, fake):
    turn = await tv.open(AssistRequest("phone_microphone", "tv", "Pixel 8", mode="tap"))
    assert fake.turns[0].request["mode"] == "listen"
    turn.cancel()
    await until(lambda: fake.turns[0].outcome == "cancelled/caller")
    await turn.close()


async def test_the_last_word_is_read_while_we_still_send(tv, fake):
    """Assist says why and closes; our audio meets a closed socket. The reason must not be lost."""
    turn = await tv.open(SPEAK)
    fake.turns[0].cancel("tv")
    await asyncio.sleep(0.05)
    for _ in range(5):
        assert await turn.audio(bytes(3200))
        await asyncio.sleep(0)
    await until(lambda: turn._gone)
    assert await everything(turn) == [{"type": "cancelled", "reason": "tv"}]
    await turn.close()


async def test_a_full_start_buffer_and_live_audio_wait_for_a_slow_assistant(tv, fake):
    """Two seconds at once, then almost three of live frames, while Assist does not read yet."""
    fake.reads = False
    turn = await tv.open(SPEAK)
    start, live = os.urandom(64000), os.urandom(640 * 140)
    for at in range(0, len(start), 3200):
        assert await turn.audio(start[at : at + 3200])
    for at in range(0, len(live), 640):
        assert await turn.audio(live[at : at + 640])
    assert turn.waiting <= assist.ASSIST_LIMITS["buffer"]
    behind = fake.turns[0]
    behind.tasks.append(asyncio.ensure_future(behind._read()))
    turn.end()
    assert (await everything(turn))[-1]["type"] == "result"
    assert behind.audio == start + live
    await turn.close()


async def test_the_passed_end_stays_open_until_the_answer(tv, fake, monkeypatch):
    """Closed while it is on its way, a passed socket can arrive broken (macOS)."""
    ends, real, answering = [], socket.socketpair, asyncio.Event()

    def pair(*args):
        ends.extend(real(*args))
        return tuple(ends[-2:])

    monkeypatch.setattr(assist.socket, "socketpair", pair)
    go, take = asyncio.Event(), fake.open

    async def late(raw, stream):
        answering.set()
        await go.wait()
        return await take(raw, stream)

    monkeypatch.setattr(fake, "open", late)
    opening = asyncio.ensure_future(tv.open(SPEAK))
    await answering.wait()
    assert ends[1].fileno() != -1
    go.set()
    turn = await opening
    await until(lambda: ends[1].fileno() == -1)
    turn.cancel()
    await turn.close()


async def test_an_assistant_that_takes_nothing_is_noticed(tv, fake):
    fake.reads = False
    turn = await tv.open(SPEAK)
    turn.buffer_full_s = 0.05
    taken = 0
    while await turn.audio(bytes(3200)):
        taken += 3200
        assert taken < 1_000_000
    assert taken >= 150_000 and turn.waiting <= assist.ASSIST_LIMITS["buffer"]
    turn.cancel()  # with audio on its way the closed stream is the word
    assert turn._gone
    await turn.close()


async def test_a_cancel_reaches_the_assistant_in_every_state(tv, fake):
    for state in ("processing", "responding", "executing"):
        fake.script = Script(deltas=["Turned"])
        fake.stops_at = state
        turn = await tv.open(SPEAK)
        turn.end()
        while (await turn.receive()).get("state") != state:
            pass
        turn.cancel()
        await until(lambda: fake.turns[-1].outcome is not None)
        assert fake.turns[-1].outcome == "cancelled/caller"
        await turn.close()
        turn.cancel()  # again, late: nothing


async def test_a_cancel_overtakes_audio_that_still_waits(tv, fake):
    turn = await tv.open(SPEAK)
    await turn.audio(bytes(640))
    turn.end()
    turn.cancel()
    await until(lambda: fake.turns[0].outcome is not None)
    assert fake.turns[0].outcome == "cancelled/caller" and not fake.turns[0].audio
    await turn.close()


async def test_closing_after_the_end_lets_the_turn_run_on(tv, fake):
    fake.stops_at = "processing"
    turn = await tv.open(SPEAK)
    turn.end()
    assert (await turn.receive())["state"] == "processing"
    await turn.close()
    await until(lambda: fake.turns[0].caller_gone)
    assert fake.turns[0].outcome is None
    fake.go.set()
    await until(lambda: fake.turns[0].outcome == "result")


@pytest.mark.parametrize(
    "sent", [b"\x07\x00\x00", b"\x01\xff\xff", b"\x02\x00\x01{", b"\x02\x00\x02[]", b"\x02\xff\xff"]
)
async def test_an_unreadable_stream_ends_the_turn(tv, fake, sent, caplog):
    turn = await tv.open(SPEAK)
    fake.turns[0].stream.send(sent)
    assert await asyncio.wait_for(turn.receive(), 5) is None
    assert "unreadable" in caplog.text
    await turn.close()


async def test_audio_from_the_assistant_is_ignored(tv, fake):
    turn = await tv.open(SPEAK)
    fake.turns[0].stream.send(frame(1, bytes(640)) + frame(2, b'{"type": "state", "state": "listening"}'))
    assert (await turn.receive())["state"] == "listening"
    turn.cancel()
    await turn.close()


# -- refusals -----------------------------------------------------------------------------------------------


async def test_nobody_is_there(private_bus, tv):
    assert await tv.open(SPEAK) == AssistRefused("not_installed")


async def test_an_old_assistant(private_bus, tv):
    old = await FakeAssist(remote_input=False).start(private_bus.address)
    assert await tv.open(SPEAK) == AssistRefused("outdated")
    old.stop()


async def test_refusals_say_why(private_bus, tv, fake):
    fake.changed(started=False)
    await tv.refresh()
    assert tv.state().reason is None  # it says it could, and is still starting
    assert await tv.open(SPEAK) == AssistRefused("disconnected")
    fake.started = True
    fake.locked = True
    assert await tv.open(SPEAK) == AssistRefused("locked")
    fake.locked, fake.connected = False, False
    assert await tv.open(SPEAK) == AssistRefused("disconnected")
    fake.changed(configured=False)
    await until(lambda: tv.state().reason == "not_configured")
    assert await tv.open(SPEAK) == AssistRefused("not_configured")
    fake.changed(configured=True, connected=True)
    first = await tv.open(SPEAK)
    assert await tv.open(SPEAK) == AssistRefused("busy")
    first.cancel()
    await first.close()


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        ('{"ok": false, "error": {"code": "unsupported"}}', "destination"),
        ('{"ok": false, "error": {"code": "untrusted"}}', "internal"),
        ('{"ok": false, "error": {"code": ["x"]}}', "internal"),
        ('{"ok": false}', "internal"),
        ("nonsense", "internal"),
    ],
)
async def test_odd_refusals(tv, fake, reply, reason):
    fake.open_reply = reply
    assert await tv.open(SPEAK) == AssistRefused(reason)


async def test_only_the_owner_of_the_cast_name_is_answered(private_bus, fake):
    other = Assistant(SessionBus(private_bus.address), ensure_owner=lambda: asyncio.sleep(0, True))
    assert await other.open(SPEAK) == AssistRefused("internal")  # Assist said: untrusted
    other.ensure_owner = lambda: asyncio.sleep(0, False)
    assert await other.open(SPEAK) == AssistRefused("internal")  # not even asked
    assert await Assistant(other.bus).open(SPEAK) == AssistRefused("internal")
    assert fake.turns == []
    other.bus.close()


async def test_no_bus(tmp_path):
    nowhere = SessionBus(f"unix:path={tmp_path}/none")
    port = Assistant(nowhere, ensure_owner=lambda: asyncio.sleep(0, True))
    await port.refresh()
    assert port.state().reason == "not_installed"
    assert await port.open(SPEAK) == AssistRefused("not_installed")


async def test_another_error_from_the_bus(private_bus, tv):
    class Broken(ServiceInterface):
        def __init__(self):
            super().__init__(assist.INPUT)

        @method()
        def Open(self, request: "s", stream: "h") -> "s":
            raise RuntimeError("broken")

    peer = await connect(private_bus.address)
    peer.export(assist.ASSIST_PATH, Broken())
    await peer.request_name(assist.ASSIST)
    assert await tv.open(SPEAK) == AssistRefused("assist_gone")
    peer.disconnect()


async def test_no_answer_to_open_cancels_what_may_have_begun(tv, fake):
    fake.hangs = True
    tv.open_timeout_s = 0.2
    assert await tv.open(SPEAK) == AssistRefused("assist_gone")
    assert await tv.open(TYPE) == AssistRefused("assist_gone", action_may_have_run=True)
    for late in fake.turns:  # whoever reads the stream later finds the cancel, then the end
        assert late.stream.recv(100) == assist.CANCEL and late.stream.recv(100) == b""
        late.stream.close()


async def test_a_phone_that_leaves_during_open_cancels(tv, fake):
    fake.hangs = True
    opening = asyncio.ensure_future(tv.open(TYPE))
    await until(lambda: fake.turns)
    opening.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await opening
    late = fake.turns[0].stream
    assert late.recv(100) == assist.CANCEL and late.recv(100) == b""
    late.close()


# -- descriptors and the log --------------------------------------------------------------------------------


async def test_no_descriptor_is_left_behind(tv, fake):
    async def one():
        turn = await tv.open(SPEAK)
        await turn.audio(bytes(640))
        turn.end()
        await everything(turn)
        await turn.close()

    await one()
    fake.locked = True
    await tv.open(SPEAK)
    fake.locked = False
    await asyncio.sleep(0.05)
    gc.collect()
    before = len(os.listdir("/dev/fd"))
    for _ in range(5):
        await one()
        fake.locked = True
        await tv.open(SPEAK)
        fake.locked = False
    await asyncio.sleep(0.05)
    assert len(os.listdir("/dev/fd")) <= before


async def test_descriptors_nobody_asked_for_are_closed(private_bus, tv):
    """A program on the bus cannot fill up this process with descriptors."""
    bus = await tv.bus.get()
    peer = await connect(private_bus.address, descriptors=True)
    ours, theirs = socket.socketpair()
    ours.setblocking(False)
    message = Message(
        destination=bus.unique_name,
        path="/org/bigscreen/Cast",
        interface="org.bigscreen.Cast",
        member="Execute",
        signature="h",
        body=[0],
        unix_fds=[theirs.fileno()],
    )
    await asyncio.wait_for(peer.call(message), 5)
    theirs.close()
    assert await asyncio.wait_for(asyncio.get_running_loop().sock_recv(ours, 1), 5) == b""  # all closed
    ours.close()
    peer.disconnect()


async def test_the_log_never_has_what_was_said(tv, fake, caplog):
    caplog.set_level(logging.DEBUG)
    turn = await tv.open(TYPE)
    await everything(turn)
    await turn.close()
    fake.locked = True
    await tv.open(TYPE)
    said = " ".join(r.getMessage() for r in caplog.records if r.name.startswith("couchloom"))
    assert "hallway" not in said and "Turned off" not in said and "c1" not in said and "01JG" not in said
