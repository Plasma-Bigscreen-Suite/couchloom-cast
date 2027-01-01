"""The direct player's state mapping and the IPC protocol handling, against in-memory fakes."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from couchloom_media.mpv import ARGS, DirectPlayer, MpvError, MpvProcess, _problem_for, find_mpv

# -- DirectPlayer ---------------------------------------------------------------------------------


class FakeProcess:
    """Records commands; the test plays mpv's part by calling ``on_event`` / ``on_exit`` and by
    filling ``facts``, mpv's answers to ``get_property`` (an exception is raised)."""

    def __init__(self) -> None:
        self.commands: list[tuple] = []
        self.facts: dict = {}
        self.starts = 0
        self.on_event = self.on_exit = None

    async def start(self) -> None:
        self.starts += 1

    async def command(self, *args, timeout: float = 5.0):
        if args[0] == "get_property":
            await asyncio.sleep(0)  # mpv's answer takes a moment
            answer = self.facts.get(args[1], MpvError("property unavailable"))
            if isinstance(answer, Exception):
                raise answer
            return answer
        self.commands.append(args)


def player() -> tuple[DirectPlayer, FakeProcess, list]:
    process = FakeProcess()
    direct = DirectPlayer(process, proxy_url=lambda: "http://cast:pw@127.0.0.1:1", clock=lambda: "now")
    states: list = []
    direct.listeners.append(states.append)
    return direct, process, states


def change(direct: DirectPlayer, name: str, value) -> None:
    direct._event({"event": "property-change", "name": name, "data": value})


async def opened(direct: DirectPlayer, **facts) -> None:
    """mpv opened the file: it says so, and answers what it knows about it."""
    direct.process.facts = facts
    direct._event({"event": "file-loaded"})
    await direct._opened


async def test_load_sets_proxy_start_title_and_unpauses():
    direct, process, states = player()
    assert direct.state() is None
    await direct.load("https://cast.home.example/alpine.mp4", item_key="k1", start=734, title="Alpine Light")
    assert process.starts == 1
    assert process.commands == [
        ("set_property", "http-proxy", "http://cast:pw@127.0.0.1:1"),
        ("set_property", "start", "734.000"),
        ("set_property", "force-media-title", "Alpine Light"),
        ("set_property", "loop-file", "no"),
        ("set_property", "pause", False),
        ("loadfile", "https://cast.home.example/alpine.mp4", "replace"),
    ]
    assert states[-1].status == "opening" and states[-1].capabilities == ()
    process.commands.clear()
    await direct.load("/cache/transfers/ab.mp4", item_key="k2", start=5, live=True, network=False)
    assert process.commands[0] == ("set_property", "http-proxy", "")
    assert process.commands[1] == ("set_property", "start", "none")
    assert process.commands[2] == ("set_property", "force-media-title", "")
    no_proxy = DirectPlayer(FakeProcess())
    await no_proxy.load("https://cast.home.example/a.mp4", item_key="k")
    assert no_proxy.process.commands[0] == ("set_property", "http-proxy", "")


async def test_playing_paused_ended_from_properties():
    direct, _process, states = player()
    await direct.load("https://cast.home.example/alpine.mp4", item_key="k1")
    change(direct, "path", "https://cast.home.example/other.mp4")  # an older file's late events
    change(direct, "duration", 2707.0)
    assert direct.status == "opening"
    change(direct, "path", "https://cast.home.example/alpine.mp4")
    change(direct, "seekable", True)
    change(direct, "time-pos", 12.5)
    assert direct.status == "opening"  # mpv has not said that it opened the file
    await opened(direct, duration=2707.0, seekable=True)
    state = direct.state()
    assert state.status == "playing" and state.position == 12.5 and state.position_at == "now"
    assert state.rate == 1.0 and state.capabilities == ("play", "pause", "stop", "seek") and not state.live
    change(direct, "pause", True)
    assert direct.state().status == "paused" and direct.state().rate == 0.0
    change(direct, "pause", False)
    change(direct, "paused-for-cache", True)
    assert direct.state().status == "playing" and direct.state().rate == 0.0
    change(direct, "eof-reached", True)
    assert direct.state().status == "ended" and direct.state().capabilities == ()
    change(direct, "time-pos", 2707.0)
    assert direct.status == "ended"  # stays ended
    assert [s.status for s in states][-1] == "ended"


async def test_file_loaded_and_end_file_events():
    direct, _process, states = player()
    direct._event({"event": "file-loaded"})  # nothing loaded by us: ignored
    direct._event({"event": "end-file", "reason": "eof"})
    assert states == []
    await direct.load("https://cast.home.example/alpine.mp4", item_key="k1")
    await opened(direct)
    assert direct.status == "playing"
    direct._event({"event": "end-file", "reason": "stop"})
    assert direct.status == "playing"  # a replaced or stopped file is not an ending of ours
    direct._event({"event": "end-file", "reason": "eof"})
    assert direct.status == "ended"
    await direct.load("https://cast.home.example/alpine.mp4", item_key="k2")
    change(direct, "pause", True)
    await opened(direct)
    assert direct.status == "paused"
    direct._event({"event": "end-file", "reason": "error", "file_error": "HTTP error 403 Forbidden"})
    assert direct.status == "failed" and direct.state().problem.code == "expired"
    count = len(states)
    direct._event({"event": "seek"})  # events we do not map are not announced
    assert len(states) == count


async def test_playing_is_announced_only_with_its_duration_and_seeking():
    """mpv sends each property on its own, the position before the duration."""
    direct, process, states = player()
    url = "https://cast.home.example/alpine.mp4"
    await direct.load(url, item_key="k1")
    process.facts = {"duration": 2707.0, "seekable": True}
    direct._event({"event": "file-loaded"})
    change(direct, "path", url)
    change(direct, "time-pos", 12.0)
    assert {s.status for s in states} == {"opening"}
    await direct._opened
    change(direct, "duration", 2707.0)
    change(direct, "seekable", True)
    playing = [s for s in states if s.status == "playing"]
    assert playing and all(s.duration == 2707.0 and "seek" in s.capabilities for s in playing)
    assert not any(s.live for s in states)


async def test_the_next_item_does_not_show_the_facts_of_the_one_before():
    direct, _process, states = player()
    await direct.load("https://cast.home.example/alpine.mp4", item_key="k1")
    await opened(direct, duration=2707.0, seekable=True)
    await direct.load("https://cast.home.example/short.mp4", item_key="k2")
    assert states[-1].item_key == "k2" and states[-1].duration is None
    direct._event({"event": "file-loaded"})
    waiting = direct._opened
    await direct.load("https://cast.home.example/other.mp4", item_key="k3")  # before mpv answered
    await asyncio.wait([waiting])
    assert waiting.cancelled() and direct.status == "opening"
    await opened(direct, duration=60.0, seekable=True)
    assert direct.state().duration == 60.0 and direct.status == "playing"


async def test_an_item_that_ends_while_mpv_answers_stays_ended():
    direct, process, _states = player()
    await direct.load("https://cast.home.example/alpine.mp4", item_key="k1")
    process.facts = {"duration": 0.1, "seekable": True}
    direct._event({"event": "file-loaded"})
    direct._event({"event": "end-file", "reason": "eof"})
    await direct._opened
    assert direct.status == "ended"


async def test_a_picture_stays_with_stop_as_its_only_control():
    direct, process, states = player()
    await direct.load("/cache/transfers/ab.jpg", item_key="k1", network=False, image=True)
    assert ("set_property", "loop-file", "inf") in process.commands  # a GIF goes on moving
    change(direct, "path", "/cache/transfers/ab.jpg")
    await opened(direct, duration=0.0, seekable=True)
    change(direct, "time-pos", 0.0)
    state = states[-1]
    assert state.status == "playing" and state.capabilities == ("stop",)
    assert state.duration is None and state.position is None and state.position_at is None
    assert not state.live and not any(s.live for s in states)
    await direct.load("/cache/transfers/cd.mp4", item_key="k2", network=False)
    assert process.commands[-3] == ("set_property", "loop-file", "no")
    await opened(direct, duration=5.0, seekable=True)
    assert states[-1].duration == 5.0 and "seek" in states[-1].capabilities


async def test_the_window_closes_when_an_item_has_played_to_its_end():
    direct, process, _states = player()
    url = "https://cast.home.example/alpine.mp4"
    await direct.load(url, item_key="k1")
    change(direct, "path", url)
    await opened(direct, duration=5.0, seekable=True)
    change(direct, "eof-reached", True)
    change(direct, "time-pos", 5.0)
    await direct._closing
    assert process.commands.count(("stop",)) == 1 and direct.status == "ended"


async def test_closing_the_window_never_stops_the_next_item():
    direct, process, _states = player()
    url = "https://cast.home.example/alpine.mp4"
    await direct.load(url, item_key="k1")
    change(direct, "path", url)
    await opened(direct, duration=5.0, seekable=True)
    change(direct, "eof-reached", True)
    direct.item_key = "k2"  # the next item was being loaded, and gets its turn first
    await direct._closing
    assert ("stop",) not in process.commands


async def test_an_mpv_that_is_gone_at_the_end_has_no_window_to_close():
    direct, process, _states = player()
    url = "https://cast.home.example/alpine.mp4"
    await direct.load(url, item_key="k1")
    change(direct, "path", url)
    await opened(direct, duration=5.0, seekable=True)

    async def gone(*_args, **_kw):
        raise MpvError("mpv is not running")

    process.command = gone
    change(direct, "eof-reached", True)
    await direct._closing
    assert direct.status == "ended"


async def test_mpv_that_goes_away_or_does_not_answer_about_the_file():
    direct, _process, _states = player()
    await direct.load("https://cast.home.example/alpine.mp4", item_key="k1")
    await opened(direct, duration=MpvError("mpv closed its control socket"))
    assert direct.status == "opening"  # never "playing": its exit is reported next
    direct._exit(9)
    assert direct.status == "failed"
    await direct.load("https://cast.home.example/alpine.mp4", item_key="k2")
    change(direct, "duration", 2707.0)
    await opened(direct, duration=TimeoutError(), seekable=True)
    assert direct.status == "playing" and direct.state().duration == 2707.0  # what mpv announced


async def test_live_and_volume_mapping():
    direct, _process, _states = player()
    await direct.load("https://cast.home.example/live.m3u8", item_key="k1")
    change(direct, "path", "https://cast.home.example/live.m3u8")
    await opened(direct, seekable=True)
    change(direct, "time-pos", 0.0)
    state = direct.state()
    assert state.live and "seek" not in state.capabilities and state.duration is None
    assert state.volume.level is None and state.volume.muted is None
    change(direct, "volume", 130)
    change(direct, "mute", False)
    assert direct.state().volume.level == 1.0 and direct.state().volume.muted is False
    change(direct, "volume", 40)
    change(direct, "duration", "n/a")
    change(direct, "media-title", "Harbour live")
    state = direct.state()
    assert state.volume.level == 0.4 and state.duration is None and state.title == "Harbour live"
    await direct.load("https://cast.home.example/live.m3u8", item_key="k2", live=True)
    change(direct, "duration", 3600.0)
    change(direct, "time-pos", 1.0)
    assert direct.state().live  # the sender said live: never seekable


async def test_child_exit_fails_only_an_unfinished_item():
    direct, _process, states = player()
    direct._exit(0)
    assert states == []  # nothing loaded
    await direct.load("https://cast.home.example/alpine.mp4", item_key="k1")
    direct._exit(9)
    assert direct.status == "failed" and direct.problem.code == "internal"
    count = len(states)
    direct._exit(9)
    assert len(states) == count  # already failed: not announced again


@pytest.mark.parametrize(
    ("action", "value", "command"),
    [
        ("play", None, ("set_property", "pause", False)),
        ("pause", None, ("set_property", "pause", True)),
        ("seek", 100, ("seek", 100, "absolute")),
        ("volume_set", 0.4, ("set_property", "volume", 40)),
        ("volume_set", None, ("set_property", "volume", 0)),
        ("volume_up", None, ("add", "volume", 5)),
        ("volume_down", None, ("add", "volume", -5)),
        ("mute", None, ("set_property", "mute", True)),
        ("unmute", None, ("set_property", "mute", False)),
    ],
)
async def test_controls(action, value, command):
    direct, process, _states = player()
    await direct.control(action, value)
    assert process.commands == [command]


async def test_stop_ends_and_announces():
    direct, process, states = player()
    await direct.load("https://cast.home.example/alpine.mp4", item_key="k1")
    await direct.control("stop")
    assert process.commands[-1] == ("stop",) and states[-1].status == "ended"


async def test_stopped_while_opening_it_never_plays():
    direct, process, states = player()
    await direct.load("https://cast.home.example/alpine.mp4", item_key="k1")
    direct._event({"event": "file-loaded"})  # mpv is being asked how long it is
    await direct.control("stop")
    await direct._opened
    direct._event({"event": "file-loaded"})
    direct._event({"event": "end-file", "reason": "stop"})
    assert process.commands.count(("stop",)) == 1
    assert [s.status for s in states] == ["opening", "ended", "ended"]  # stopped, and mpv says so itself


def test_problem_mapping_and_hardening():
    assert _problem_for("HTTP error 401 Unauthorized").code == "expired"
    assert _problem_for("Unrecognized file format").code == "unsupported_media"
    assert _problem_for("no codec").message == "The TV cannot play this format"
    assert _problem_for(None).message == "The stream could not be loaded"
    assert any(a.startswith("--demuxer-lavf-o=protocol_whitelist=") and "file" not in a for a in ARGS)
    assert "--fs" in ARGS and "--image-display-duration=inf" in ARGS
    assert "--ytdl=no" in ARGS and "--load-unsafe-playlists=no" in ARGS


def test_find_mpv_uses_path(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: f"/opt/{name}/bin/{name}")
    assert find_mpv() == "/opt/mpv/bin/mpv"
    assert MpvProcess("/run/x").binary == "/opt/mpv/bin/mpv"


# -- MpvProcess IPC handling ------------------------------------------------------------------------


class FakeSocket:
    """The writer side of the IPC socket; ``answer(request)`` returns mpv's reply or None."""

    def __init__(self, reader: asyncio.StreamReader, answer) -> None:
        self.reader = reader
        self.answer = answer
        self.sent: list[dict] = []

    def write(self, data: bytes) -> None:
        request = json.loads(data)
        self.sent.append(request)
        reply = self.answer(request)
        if reply is not None:
            self.reader.feed_data(json.dumps(reply).encode() + b"\n")

    async def drain(self) -> None:
        return None


def connected(answer) -> tuple[MpvProcess, FakeSocket, list, list]:
    process = MpvProcess("/run/x", binary="mpv")
    process.proc = SimpleNamespace(returncode=None)
    process._reader = asyncio.StreamReader()
    sock = FakeSocket(process._reader, answer)
    process._writer = sock
    events: list = []
    exits: list = []
    process.on_event = events.append
    process.on_exit = exits.append
    process._task = asyncio.create_task(process._read())
    return process, sock, events, exits


async def test_commands_replies_and_errors():
    def answer(request):
        name = request["command"][1]
        if name == "silent":
            return None
        if name == "missing":
            return {"request_id": request["request_id"], "error": "property unavailable"}
        return {"request_id": request["request_id"], "error": "success", "data": 42}

    process, sock, _events, _exits = connected(answer)
    assert await process.command("get_property", "volume") == 42
    with pytest.raises(MpvError) as info:
        await process.command("get_property", "missing")
    assert str(info.value) == "property unavailable"
    with pytest.raises(TimeoutError):
        await process.command("get_property", "silent", timeout=0.05)
    assert process._pending == {}
    assert next(r["command"] for r in sock.sent) == ["get_property", "volume"]
    process.proc = None
    with pytest.raises(MpvError):
        await process.command("get_property", "volume")
    process._reader.feed_eof()
    await process._task


async def test_an_answer_is_used_before_the_news_that_follows_it():
    """An answer and a newer change that arrive together are taken in their order."""
    process, _sock, events, _exits = connected(lambda request: None)
    order: list = []
    process.on_event = lambda event: order.append(event["data"])

    async def ask():
        order.append(await process.command("get_property", "duration"))

    asking = asyncio.create_task(ask())
    while not process._pending:
        await asyncio.sleep(0)
    [request_id] = process._pending
    answer = {"request_id": request_id, "error": "success", "data": 1}
    news = {"event": "property-change", "name": "duration", "data": 2}
    process._reader.feed_data(b"".join(json.dumps(m).encode() + b"\n" for m in (answer, news)))
    process.proc = None
    process._reader.feed_eof()
    await process._task
    await asking
    assert order == [1, 2] and events == []


async def test_reader_skips_noise_and_fails_waiters_on_close():
    process, _sock, events, exits = connected(lambda request: None)
    process.proc = None  # the child is already gone: nothing to wait for
    waiter = asyncio.get_running_loop().create_future()
    done = asyncio.get_running_loop().create_future()
    done.set_result("earlier")
    late = asyncio.get_running_loop().create_future()
    late.cancel()  # a command that timed out while the socket closed
    process._pending.update({1: waiter, 2: done, 3: late})
    for line in [
        b"not json\n",
        b'{"request_id": 99, "error": "success"}\n',  # nobody waits for it
        b'{"data": "neither a reply nor an event"}\n',
        b'{"request_id": 2, "error": "success"}\n',  # a waiter that already gave up
        b'{"event": "idle"}\n',
    ]:
        process._reader.feed_data(line)
    process._reader.feed_eof()
    await process._task
    assert events == [{"event": "idle"}]
    with pytest.raises(MpvError):
        waiter.result()
    assert process._pending == {} and exits == [None]


async def test_stopping_a_process_that_never_started():
    process = MpvProcess("/run/x", binary="mpv")
    await process.stop()
    assert process.socket_path is None and not process.running


# -- in the background ---------------------------------------------------------------------------------


async def showing(**load) -> tuple[DirectPlayer, FakeProcess, list]:
    direct, process, states = player()
    await direct.load("https://cast.home.example/a.mp4", item_key="k1", **load)
    change(direct, "path", "https://cast.home.example/a.mp4")
    change(direct, "pause", False)
    await opened(direct, duration=60.0, seekable=True)
    change(direct, "focused", True)
    process.commands.clear()
    return direct, process, states


async def test_a_film_in_the_background_is_paused_and_plays_on():
    direct, process, states = await showing()
    seen: list[bool] = []
    direct.focus_listeners.append(seen.append)
    said = len(states)
    change(direct, "focused", False)
    change(direct, "focused", None)  # a window that is gone has no focus either
    assert seen == [False] and len(states) == said  # the keyboard is no news of what plays
    await direct.background(False)  # it is not there
    assert process.commands == []
    await direct.background(True)
    await direct.background(True)
    change(direct, "pause", True)
    assert process.commands == [("set_property", "pause", True)]
    assert states[-1].status == "paused" and states[-1].background and states[-1].rate == 0
    # brought back by its own window
    change(direct, "focused", True)
    await direct.background(False)
    change(direct, "pause", False)
    assert process.commands[1:] == [("set_property", "pause", False)]
    assert states[-1].status == "playing" and not states[-1].background
    # and by something else: a minimized window has to be opened anew
    process.commands.clear()
    change(direct, "focused", False)
    await direct.background(True)
    change(direct, "pause", True)
    await direct.control("play")
    assert process.commands[1:] == [
        ("set_property", "vid", "no"),
        ("set_property", "vid", "auto"),
        ("set_property", "pause", False),
    ]
    assert not direct.behind


async def test_what_a_person_paused_stays_paused():
    direct, process, _ = await showing()
    change(direct, "pause", True)
    await direct.background(True)
    assert process.commands == [] and direct.state().background
    change(direct, "focused", True)
    await direct.background(False)
    assert process.commands == []
    change(direct, "pause", False)
    await direct.background(True)
    await direct.control("pause")  # from the phone, meanwhile
    process.commands.clear()
    await direct.background(False)
    assert process.commands == []


async def test_a_new_item_and_the_end_leave_the_background():
    direct, process, _ = await showing()
    await direct.background(True)
    process.commands.clear()
    await direct.load("https://cast.home.example/b.mp4", item_key="k2")
    assert process.commands[0] == ("stop",) and not direct.behind  # its window opens in front
    await direct.background(True)
    await direct.control("stop")
    assert not direct.behind and direct.state().status == "ended"
    process.commands.clear()
    await direct.background(True)
    assert process.commands == [] and not direct.behind


async def test_a_photo_has_nothing_to_pause():
    direct, process, _ = await showing(image=True)
    await direct.background(True)
    assert process.commands == [] and direct.state().status == "playing" and direct.state().background
