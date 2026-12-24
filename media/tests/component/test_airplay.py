"""The supervised AirPlay receiver: a stub ``uxplay`` on PATH that prints what a test tells it to,
private settings, and the Avahi and screen saver calls against fakes on a private ``dbus-daemon``."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import socket

import pytest
from couchloom_integrations.testing import PrivateBus
from dbus_next import Message, MessageType
from dbus_next.aio import MessageBus

from couchloom_media import airplay
from couchloom_media.airplay import (
    NOTES,
    REASONS,
    Advertisement,
    ScreenSaver,
    UxPlayConnection,
    _decoders,
    _output,
)
from couchloom_media.airplay_log import AirPlayLog
from couchloom_media.private import read_private_json, write_private_json


class FakeAdvertisement:
    """Stands in for Avahi: names that are announced on the network."""

    def __init__(self, *names: str) -> None:
        self.names: set[str] = set(names)
        self.asked: list[str] = []

    async def announced(self, name: str) -> bool:
        self.asked.append(name)
        return name in self.names


class FakeScreenSaver:
    def __init__(self) -> None:
        self.calls: list[bool] = []

    async def hold(self, on: bool) -> None:
        self.calls.append(on)


# Prints the lines of the file "say" in its working folder as they are added, like UxPlay's log.
FAKE_UXPLAY = """\
import json, os, sys, time
if sys.argv[1:] == ["-h"]:
    known = "UxPlay 1.73.7: An open-source AirPlay mirroring server.\\n-n name\\n-hls [v]\\n-m [mac]\\n"
    known += "-pin[xxxx]\\n-pw [pwd]\\n-ca [<fn>]\\n-nofreeze Do NOT"
    sys.exit(print(os.environ.get("FAKE_HELP", known)))
with open(os.environ["UXPLAYRC"]) as f:
    options = f.read()
with open("runs", "a") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "options": options, "tty": sys.stdout.isatty()}) + "\\n")
if os.environ.get("FAKE_UXPLAY_EXIT"):
    sys.exit(3)
if os.environ.get("FAKE_SERVE"):  # its server: "hang" leaves connections to the kernel's queue
    import socket, threading
    server = socket.create_server(("127.0.0.1", int(sys.argv[sys.argv.index("-p") + 1]) + 1))
    def serve():
        while not os.path.exists("hang"):
            client, _ = server.accept()
            print(f"Accepted IPv4 client on socket {client.fileno()}, port 7101")
            number = client.fileno()
            client.recv(1)
            client.close()
            print(f"Connection closed on socket {number}")
    threading.Thread(target=serve, daemon=True).start()
print(os.environ.get("FAKE_START", "Initialized server socket(s)"))
done = 0
while True:
    try:
        with open("say") as f:
            lines = f.read().split("\\n")[:-1]
    except FileNotFoundError:
        lines = []
    for line in lines[done:]:
        if line == "!exit":
            sys.exit(0)
        print(line)
    done = len(lines)
    time.sleep(0.01)
"""

CONNECT = (
    "Accepted IPv4 client on socket 27, port 7101",
    "connection request from Sample iPhone (iPhone99,9) with deviceID = 02:00:00:00:00:01",
)
MIRROR = "raop_rtp_mirror starting mirroring"
MIRROR_END = "raop_rtp_mirror->running is no longer true"
MUSIC = "start audio connection, format ALAC 44100/16/2"


@pytest.fixture
def uxplay(stub_binary):
    return stub_binary("uxplay", FAKE_UXPLAY)


@pytest.fixture
async def make(tmp_path, uxplay):
    """``make(**options)``: a connection in ``tmp_path``; closed at the end."""
    made = []

    def build(root=tmp_path, binary=uxplay, *, decoders=("avdec_h264", "avdec_aac"), ad=None, **options):
        async def found():
            return None if decoders is None else set(decoders)

        options = {
            "backoff": (0.05,),
            "look": (0.02, 0.05),
            "linger": 0.1,
            "pause_after": 0.1,
            "screen_saver": FakeScreenSaver(),
            "log": AirPlayLog(journal=lambda text, warning: False),  # never this machine's journal
            **options,
        }
        conn = UxPlayConnection(
            root / "config",
            root / "state",
            advertisement=ad or FakeAdvertisement(),
            decoders=found,
            which=lambda name: str(binary) if binary and name == "uxplay" else None,
            **options,
        )
        conn.folder = root / "state" / "airplay"
        made.append(conn)
        return conn

    yield build
    for conn in made:
        await conn.close()


async def until(check, what="the condition"):
    async with asyncio.timeout(10):
        while not check():
            await asyncio.sleep(0.01)
    return check()


def say(conn, *lines):
    with open(conn.folder / "say", "a") as f:
        f.write("".join(line + "\n" for line in lines))


def runs(conn):
    try:
        return [json.loads(line) for line in (conn.folder / "runs").read_text().splitlines()]
    except FileNotFoundError:
        return []


async def ready(conn):
    await until(lambda: conn.airplay_state().running)


async def test_off_until_turned_on(make):
    conn = make()
    assert (await conn.status()).state == "off" and not conn.running and not conn.bundled
    assert (await conn.test()).state == "off"
    form = conn.describe()
    assert [f["key"] for f in form["fields"] if f["secret"]] == ["password"]
    assert {f["key"]: f["value"] for f in form["fields"]}["name"] == "Living room"
    assert any("7100–7102" in n for n in form["notes"]) and len(form["notes"]) == len(NOTES)
    state = conn.airplay_state()
    assert state.available and not state.running and state.reason is None and state.session is None
    await conn.end_session()  # nothing runs: nothing is started
    assert conn.proc is None


async def test_reachable_only_when_really_advertised(make, tmp_path):
    ad = FakeAdvertisement("Living room")  # someone else already uses the room name
    conn = make(ad=ad)
    started = await conn.configure(
        {"enabled": "on", "allow": "aa:bb:cc:dd:ee:ff", "block": ["11:22:33:44:55:66"], "takeover": True}
    )
    assert started.state == "error" and started.detail == REASONS["starting"]
    await until(lambda: conn.reason == "not_visible")
    assert conn.name == "Living room 2" and (await conn.status()).detail == REASONS["not_visible"]
    run = runs(conn)[0]
    argv = run["argv"]
    assert argv[:6] == ["-n", "Living room 2", "-nh", "-p", "7100", "-fs"] and run["tty"]
    assert "-hls" in argv and "-nofreeze" in argv and run["options"] == ""
    assert "-pin" in argv and argv[argv.index("-reg") + 1].endswith("airplay/registered")
    assert argv[argv.index("-allow") + 1] == "AA:BB:CC:DD:EE:FF" and "-restrict" in argv
    assert argv[argv.index("-block") + 1] == "11:22:33:44:55:66" and "-nohold" in argv
    ad.names.add("Living room 2")
    await until(lambda: conn.visible)
    status = await conn.status()
    assert status.state == "connected" and status.detail == "Visible as Living room 2"
    assert conn.airplay_state().visible and conn.airplay_state().reason is None
    proc = conn.proc
    assert (await conn.start()) == status and conn.proc is proc  # already running: not started twice
    assert (await conn.configure({"enabled": True})) == status and conn.proc is proc  # nothing changed
    assert (tmp_path / "config" / "media" / "airplay.json").stat().st_mode & 0o777 == 0o600
    assert conn.folder.stat().st_mode & 0o777 == 0o700
    ad.names.clear()
    await until(lambda: conn.reason == "not_visible")
    off = await conn.disconnect()
    assert off.state == "off" and not conn.running and proc.returncode is not None
    assert read_private_json(conn.path)["enabled"] is False


async def test_the_identity_stays_and_the_password_is_not_in_argv(make, monkeypatch):
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-test")
    conn = make()
    refused = await conn.configure({"enabled": True, "access": "password"})
    assert refused.detail in (REASONS["starting"], REASONS["password_missing"])
    await until(lambda: conn.reason == "password_missing")
    assert not runs(conn) and not conn.password_set()
    assert (await conn.configure({"password": "two words"})).detail.startswith("Use 6 to 64")
    await conn.configure({"password": "Sofa-12!"})
    await ready(conn)
    first = runs(conn)[0]
    assert first["options"] == "pw Sofa-12!\n" and "Sofa-12!" not in str(first["argv"])
    assert (conn.folder / "options").stat().st_mode & 0o777 == 0o600 and conn.password_set()
    assert "-pin" not in first["argv"] and "waylandsink" in first["argv"]
    assert "Sofa-12!" not in str(conn.describe())
    await conn.configure({"access": "anyone"})
    await until(lambda: len(runs(conn)) == 2)
    second = runs(conn)[1]
    mac = second["argv"][second["argv"].index("-m") + 1]
    assert mac == first["argv"][first["argv"].index("-m") + 1] and int(mac[:2], 16) & 3 == 2
    assert second["options"] == "" and "-pin" not in second["argv"]
    assert (await conn.configure({"access": "everyone"})).detail == "Choose anyone, pin or password"


async def test_an_older_uxplay_gets_only_the_options_it_knows(make, monkeypatch):
    monkeypatch.setenv("FAKE_HELP", "-n name\n-pin use a pin\n")
    conn = make()
    await conn.configure({"enabled": True, "remember": "0"})
    await ready(conn)
    argv = runs(conn)[0]["argv"]
    assert "-pin" in argv and not {"-reg", "-hls", "-nofreeze", "-m", "-ca"} & set(argv)
    await conn.configure({"access": "password", "password": "secret-1"})
    await until(lambda: conn.reason == "access_unsupported")


async def test_names(make, tmp_path):
    ad = FakeAdvertisement("Den", *(f"Den {n}" for n in range(2, 10)))
    conn = make(ad=ad)
    assert await conn.unique_name("Den") == "Den 9"  # gives up after nine tries
    assert ad.asked == ["Den", *(f"Den {n}" for n in range(2, 9))]
    room = ["--Sofa"]
    named = make(tmp_path / "b", room_name=lambda: room[0])
    await named.configure({"enabled": True})
    await ready(named)
    assert named.name == "Sofa"  # a leading dash would be read as an option
    room[0] = "Sof"
    await named.configure({"enabled": True})  # the TV was renamed: started again under the new name
    await until(lambda: len(runs(named)) == 2)
    assert named.name == "Sof"


async def test_refusals(make, tmp_path):
    missing = make(tmp_path / "a", None)
    refused = await missing.configure({"enabled": True})
    assert refused.state == "unsupported" and refused.detail == "UxPlay is not installed on this TV"
    await until(lambda: missing.airplay_state().reason == "not_installed")
    assert not missing.airplay_state().available
    no_codecs = make(tmp_path / "b", decoders=("avdec_h264",))
    await no_codecs.configure({"enabled": True})
    await until(lambda: no_codecs.reason == "codecs")
    refused = await no_codecs.status()
    assert refused.state == "unsupported" and "decoders" in refused.detail and not no_codecs.running
    conn = make(tmp_path / "c", decoders=None)  # nothing known about the decoders: tried anyway
    assert (await conn.configure({"name": "x" * 60})).state == "error"
    assert (await conn.configure({"name": "Den\nTV"})).state == "error"
    assert (await conn.configure({"allow": "not-a-device"})).state == "error"
    assert (await conn.configure({"block": [7]})).state == "error"
    await conn.configure({"name": "Den", "enabled": True})
    await ready(conn)
    assert runs(conn)[0]["argv"][1] == "Den"
    configured = make(tmp_path / "d")
    write_private_json(configured.path, {"binary": str(tmp_path / "nowhere"), "enabled": True})
    assert configured.binary() is None and (await configured.status()).state == "unsupported"


async def test_a_binary_that_cannot_start(make, tmp_path):
    broken = tmp_path / "not-a-program"
    broken.write_text("")
    conn = make()
    write_private_json(conn.path, {"binary": str(broken), "enabled": True})
    assert conn.binary() == str(broken) and (await conn.status()).detail == "Not running"
    await conn.start()
    await until(lambda: conn.reason == "stopped")
    assert (await conn.status()).detail == REASONS["stopped"]


async def test_an_unwritable_folder_is_reported(make, tmp_path):
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "airplay").write_text("in the way")
    conn = make()
    await conn.configure({"enabled": True})
    await until(lambda: conn.reason == "stopped")


async def test_it_is_started_again_after_growing_pauses(make, monkeypatch):
    monkeypatch.setenv("FAKE_UXPLAY_EXIT", "1")
    conn = make(backoff=(0.01, 0.01, 30.0))
    await conn.configure({"enabled": True})
    await until(lambda: len(runs(conn)) == 3)
    await until(lambda: conn.proc.returncode == 3)
    await asyncio.sleep(0.2)
    assert len(runs(conn)) == 3 and conn.reason == "stopped"  # now it waits
    monkeypatch.delenv("FAKE_UXPLAY_EXIT")
    await conn.end_session()  # a restart does not wait
    await ready(conn)
    steady = make(steady=0.0, backoff=(0.01, 30.0))  # long enough counts as a good run
    monkeypatch.setenv("FAKE_UXPLAY_EXIT", "1")
    await steady.configure({"enabled": False})
    await steady.configure({"enabled": True})
    await until(lambda: len(runs(steady)) >= 7)


# -- the watchdog ----------------------------------------------------------------------------------


@pytest.fixture
def serving(monkeypatch):
    """``serving(conn)``: UxPlay's server is there too, on ports nobody else uses."""
    monkeypatch.setenv("FAKE_SERVE", "1")

    def settle(conn, **more):
        with socket.create_server(("127.0.0.1", 0)) as free:
            port = free.getsockname()[1]
        write_private_json(conn.path, {"port": port - 1, "enabled": True, **more})
        return conn

    return settle


def said(conn):
    return "\n".join(text for _, text in conn.airplay_log()["lines"])


async def test_it_proves_to_be_alive_by_taking_a_connection(make, serving):
    conn = serving(make(ad=FakeAdvertisement()))
    await conn.start()
    await ready(conn)
    conn.advertisement.names.add("Living room")
    await until(lambda: conn.visible and conn.checked_at)
    conn.patience = (0.3, 60.0)
    first, proc = conn.checked_at, conn.proc
    await until(lambda: conn.checked_at > first)
    await asyncio.sleep(0.5)  # longer than its patience
    assert conn.proc is proc and conn.visible and conn.airplay_state().reason is None
    health = conn.airplay_state().health
    assert (health.version, health.restarts, health.last_exit_at) == ("1.73.7", 0, None)
    assert health.running_since <= first and conn.airplay_state().session is None
    assert "UxPlay 1.73.7 started" in said(conn) and "Accepted" not in said(conn)


async def test_one_that_hangs_is_started_again(make, serving):
    conn = serving(make(answer_timeout=0.05))
    await conn.start()
    await until(lambda: conn.checked_at)
    conn.patience = (0.3, 60.0)
    (conn.folder / "hang").touch()  # it runs and its port is open, but nobody answers
    proc = conn.proc
    health = await until(lambda: (h := conn.airplay_state().health).restarts and h)
    assert (health.last_exit_reason, health.last_exit_status) == ("not_answering", -15)
    assert proc.returncode == -15
    (conn.folder / "hang").unlink()
    await until(lambda: conn.running and conn.proc is not proc and conn.airplay_state().running)
    assert "not_answering" in said(conn)


async def test_one_that_never_gets_ready_is_started_again(make, monkeypatch):
    monkeypatch.setenv("FAKE_START", "thinking")
    conn = make(patience=(0.1, 60.0), backoff=(30.0,))
    await conn.configure({"enabled": True})
    await until(lambda: conn.reason == "not_answering")
    assert not conn.running and (await conn.status()).detail == REASONS["not_answering"]


async def test_one_that_lost_its_name_is_started_again(make, serving):
    conn = serving(make(ad=FakeAdvertisement()))
    await conn.start()
    await ready(conn)
    conn.advertisement.names.add("Living room")
    await until(lambda: conn.visible)
    conn.patience = (60.0, 0.3)
    conn.advertisement.names.clear()  # Avahi was started again: it forgot what UxPlay registered
    await until(lambda: conn.airplay_state().health.restarts == 1)
    assert conn.airplay_state().health.last_exit_reason == "not_visible"


async def test_a_phone_is_never_cut_off_by_a_look_that_fails(make):
    conn = make()
    await conn.configure({"enabled": True})
    await ready(conn)
    say(conn, *CONNECT, MIRROR)
    await until(lambda: conn.airplay_state().session)
    conn.patience = (0.2, 0.2)  # nothing answers and nothing is announced
    proc = conn.proc
    await asyncio.sleep(0.8)
    assert conn.proc is proc and conn.airplay_state().session and conn.health.restarts == 0
    say(conn, MIRROR_END, "Connection closed on socket 27")
    await until(lambda: conn.airplay_state().health.restarts)  # now it may


async def test_a_phone_that_comes_during_the_look_is_not_cut_off(make, monkeypatch):
    conn = make(patience=(60.0, 60.0))  # it may take its time to get ready

    async def meanwhile():
        conn.patience = (0.0, 0.0)  # this look finds it useless
        conn.output.clients.add("27")
        return False

    monkeypatch.setattr(conn, "_answers", meanwhile)
    await conn.configure({"enabled": True})
    await until(lambda: conn.output.clients)
    proc = conn.proc
    await asyncio.sleep(0.2)
    assert conn.proc is proc and conn.running


async def test_one_that_keeps_ending_says_so_and_is_still_tried(make, monkeypatch):
    monkeypatch.setenv("FAKE_UXPLAY_EXIT", "1")
    conn = make(backoff=(0.01, 0.01, 0.01, 0.01, 0.4))
    await conn.configure({"enabled": True})
    await until(lambda: conn.reason == "failing")
    assert len(runs(conn)) == airplay.GIVE_UP and (await conn.status()).detail == REASONS["failing"]
    health = conn.airplay_state().health
    assert (health.last_exit_reason, health.last_exit_status, health.running_since) == ("stopped", 3, None)
    assert health.restarts == airplay.GIVE_UP - 1
    assert "exit status 3), failure 5 in a row; starting it again in 0.4 s" in said(conn)
    monkeypatch.delenv("FAKE_UXPLAY_EXIT")
    await ready(conn)  # by itself
    conn.advertisement.names.add(conn.name)
    await until(lambda: conn.airplay_state().visible)
    assert conn.reason is None


async def test_an_error_nobody_thought_of_does_not_end_the_watch(make, monkeypatch):
    conn = make()
    calls = []

    async def broken():
        calls.append(1)
        raise RuntimeError("secret detail")

    monkeypatch.setattr(conn, "_prepare", broken)
    await conn.configure({"enabled": True})
    await until(lambda: len(calls) >= 3)
    assert "RuntimeError" in said(conn) and "secret detail" not in said(conn)
    assert conn.airplay_state().health.last_exit_status is None


async def test_what_is_missing_is_logged_once(make):
    conn = make(binary=None, backoff=(0.01,))
    await conn.configure({"enabled": True})
    await until(lambda: conn.reason == "not_installed")
    await asyncio.sleep(0.1)
    assert said(conn).count("not installed") == 1


async def test_titles_and_names_stay_out_of_the_log(make):
    conn = make()
    await conn.configure({"enabled": True})
    await ready(conn)
    say(
        conn,
        *CONNECT,
        MUSIC,
        "=Audio Metadata=",
        "Title: GStreamer error of the heart",
        "GStreamer error: x",
        "",
    )
    say(conn, "GStreamer error (audio): Sample iPhone went away", "GStreamer error: last")
    await until(lambda: "last" in said(conn))
    assert "GStreamer error (audio): <name> went away" in said(conn)
    assert "heart" not in said(conn) and "error: x" not in said(conn) and "Sample iPhone" not in said(conn)
    assert conn.airplay_log()["left_out"] >= 2


@pytest.mark.parametrize(
    ("line", "reason"),
    [("*** ERROR: Error initialising socket 98", "port_in_use"), ("No DNS-SD Server found", "no_mdns")],
)
async def test_a_program_that_runs_but_is_of_no_use_is_stopped(make, monkeypatch, line, reason):
    monkeypatch.setenv("FAKE_START", line)
    conn = make(backoff=(30.0,))
    await conn.configure({"enabled": True})
    await until(lambda: conn.reason == reason)
    assert not conn.running and (await conn.status()).detail == REASONS[reason]


async def test_mirroring_a_video_and_the_end(make, caplog):
    caplog.set_level(logging.INFO)
    saver = FakeScreenSaver()
    conn = make(screen_saver=saver)
    states = []
    stop_listening = conn.subscribe(states.append)
    await conn.configure({"enabled": True})
    await ready(conn)
    say(conn, CONNECT[0], '*** CLIENT MUST NOW ENTER PIN = "0420" AS AIRPLAY PASSWORD')
    await until(lambda: conn.airplay_state().pin == "0420")
    assert conn.airplay_state().device is None  # it has not been let in yet
    say(conn, CONNECT[1])
    await until(lambda: conn.airplay_state().device == "Sample iPhone")
    assert conn.airplay_state().session is None  # let in, and nothing shown or heard so far
    say(conn, MIRROR)
    session = await until(lambda: conn.airplay_state().session)
    assert (session.kind, session.device, session.paused) == ("screen", "Sample iPhone", False)
    assert conn.airplay_state().pin is None
    # from mirroring to an app's video: one session, not an end and a new start
    say(conn, MIRROR_END)
    say(conn, "on_video_play: location = http://localhost/master.m3u8", "on_video_rate = 0.0")
    video = await until(lambda: (s := conn.airplay_state().session) and s.paused and s)
    assert video.kind == "video" and video.session_id == session.session_id
    say(conn, "on_video_stop")  # still connected, nothing shown: over after a moment
    await until(lambda: conn.airplay_state().session is None)
    say(conn, MIRROR)
    again = await until(lambda: conn.airplay_state().session)
    assert again.session_id != session.session_id and again.device == "Sample iPhone"
    say(conn, "Connection closed on socket 27")
    await until(lambda: conn.airplay_state().session is None)
    assert None not in [s.session and s.session.kind for s in states if s.session] and saver.calls == [
        True,
        False,
        True,
        False,
    ]
    assert states == [s for i, s in enumerate(states) if i == 0 or s != states[i - 1]]
    stop_listening()
    assert "Sample iPhone" not in caplog.text and "0420" not in caplog.text


async def test_music_with_cover_position_and_pause(make):
    conn = make(pause_after=0.5)
    await conn.configure({"enabled": True})
    await ready(conn)
    cover = conn.folder / "cover"
    cover.write_bytes(b"\xff\xd8\xffpicture")
    say(
        conn,
        *CONNECT,
        MUSIC,
        "=Audio Metadata=",
        "Title: North Light",
        "Artist: Sample",
        "",
        "coverart size 9",
    )
    say(conn, "audio progress (min:sec):   1:10; remaining:   3:10; track length 4:20")
    song = await until(lambda: (s := conn.airplay_state().session) and s.position and s)
    assert (song.kind, song.title, song.artist) == ("audio", "North Light", "Sample")
    assert song.artwork == b"\xff\xd8\xffpicture" and (song.position, song.duration) == (70.0, 260.0)
    say(conn, "audio progress (min:sec):   1:11; remaining:   3:09; track length 4:20")
    await until(lambda: conn.airplay_state().session.position == 71.0)
    assert not conn.airplay_state().session.paused
    await until(lambda: conn.airplay_state().session.paused)  # no more positions
    say(conn, "audio progress (min:sec):   1:12; remaining:   3:08; track length 4:20")
    await until(lambda: not conn.airplay_state().session.paused)
    cover.write_bytes(b"<svg>")
    say(conn, "coverart size 5")
    await until(lambda: conn.airplay_state().session.artwork is None)
    assert conn.screen_saver.calls == []  # music does not keep the screen on
    # it stops in the middle: the session is over, nothing is left behind
    say(conn, "!exit")
    await until(lambda: conn.airplay_state().session is None)
    await until(lambda: not cover.exists())


async def test_ending_a_session_restarts_it(make):
    conn = make()
    await conn.configure({"enabled": True})
    await ready(conn)
    say(conn, *CONNECT, MIRROR)
    await until(lambda: conn.airplay_state().session)
    (conn.folder / "say").unlink()
    say(conn, MIRROR_END)
    old = conn.proc
    await conn.end_session()
    assert old.returncode is not None and conn.airplay_state().session is None
    await ready(conn)
    assert len(runs(conn)) == 2 and conn.proc is not old


async def test_a_stubborn_receiver_is_killed(make, tmp_path):
    # A shell stub ignores SIGTERM from its first instruction.
    stubborn = tmp_path / "uxplay-stubborn"
    stubborn.write_text("#!/bin/sh\n[ \"$1\" = -h ] && exit\ntrap '' TERM\necho ready\nexec sleep 30\n")
    stubborn.chmod(0o700)
    conn = make(binary=stubborn, stop_timeout=0.2)
    await conn.configure({"enabled": True})
    proc = await until(lambda: conn.proc)
    await asyncio.sleep(0.2)
    await conn.close()
    assert proc.returncode == -9 and conn.proc is None
    await conn.close()  # nothing left to stop


def test_loose_or_broken_settings_are_ignored(tmp_path):
    conn = UxPlayConnection(tmp_path / "config", tmp_path / "state")
    write_private_json(
        conn.path,
        {"enabled": True, "port": "7100", "allow": ["bad", "AA:BB:CC:DD:EE:FF"], "pin": False, "mac": "x"},
    )
    settings = conn.settings()
    assert settings["enabled"] and settings["port"] == 7100 and settings["allow"] == ["AA:BB:CC:DD:EE:FF"]
    assert settings["access"] == "anyone" and settings["mac"] is None  # a file from before the choice
    os.chmod(conn.path, 0o644)
    assert conn.settings()["enabled"] is False  # others could have changed it: not trusted
    conn.path.write_text("{oops")
    os.chmod(conn.path, 0o600)
    assert conn.settings()["enabled"] is False and conn.settings()["access"] == "pin"


def test_uxplay_found_on_path(tmp_path, uxplay, monkeypatch):
    monkeypatch.setenv("PATH", f"{uxplay.parent}{os.pathsep}{os.environ['PATH']}")
    conn = UxPlayConnection(tmp_path / "config", tmp_path / "state")
    assert conn.binary() == str(uxplay) and conn.room_name() == "Living room"
    assert isinstance(conn.advertisement, Advertisement) and isinstance(conn.screen_saver, ScreenSaver)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert conn.binary() is None


async def test_decoder_probe(stub_binary):
    inspect = stub_binary(
        "gst-inspect",
        "import sys\nassert sys.argv[1] == '--exists'\n"
        "sys.exit(sys.argv[2] not in ('avdec_h264', 'avdec_aac'))\n",
    )
    assert await _decoders(str(inspect)) == {"avdec_h264", "avdec_aac"}
    nowhere = str(inspect.parent / "missing")
    binding = stub_binary(
        "python-probe",
        "import sys\nassert sys.argv[1:3] == ['-I', '-c'] and 'Gst.ElementFactory.find' in sys.argv[3]\n"
        "print('checked avdec_h264 avdec_aac')\n",
    )
    assert await _decoders(nowhere, str(binding)) == {"avdec_h264", "avdec_aac"}
    assert await _decoders(nowhere, nowhere) is None
    failing = stub_binary("python-without-gi", "import sys\nsys.exit(1)\n")
    assert await _decoders(nowhere, str(failing)) is None


async def test_a_command_that_hangs_is_given_up(monkeypatch, stub_binary):
    slow = stub_binary("slow", "import time\ntime.sleep(60)\n")
    real = asyncio.wait_for
    monkeypatch.setattr(asyncio, "wait_for", lambda awaitable, _: real(awaitable, 0.1))
    assert await _output(str(slow)) is None


async def test_the_screen_stays_on_while_a_picture_shows(need, monkeypatch):
    need(PrivateBus.available() and shutil.which("dbus-daemon") is not None, "needs dbus-daemon")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/nonexistent/bus")
    saver = ScreenSaver()
    await saver.hold(True)  # no session bus: nothing to hold, nothing raised
    assert saver.bus is None or not saver.bus.connected
    saver = ScreenSaver()
    held: list[str] = []
    with PrivateBus() as bus:
        monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", bus.address)
        service = await MessageBus(bus_address=bus.address).connect()
        await service.request_name("org.freedesktop.ScreenSaver")

        def handler(message: Message):
            if message.message_type is MessageType.METHOD_CALL and message.member == "Inhibit":
                held.append(message.sender)
                return Message.new_method_return(message, "u", [7])
            return None

        service.add_message_handler(handler)
        await saver.hold(True)
        await saver.hold(True)
        assert len(held) == 1 and saver.bus.unique_name == held[0]
        await saver.hold(False)
        await saver.hold(False)
        assert saver.bus is None
        service.disconnect()


# -- the Avahi check on a private bus ------------------------------------------------------------


@pytest.fixture
async def avahi(need, monkeypatch):
    """A fake ``org.freedesktop.Avahi`` on a private bus that the 'system bus' address points at."""
    need(PrivateBus.available() and shutil.which("dbus-daemon") is not None, "needs dbus-daemon")
    announced = {"Living Room TV"}
    calls = []
    with PrivateBus() as bus:
        monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", bus.address)
        service = await MessageBus(bus_address=bus.address).connect()
        await service.request_name("org.freedesktop.Avahi")

        def handler(message: Message):
            if message.member != "ResolveService":
                return None
            calls.append(message.body)
            name = message.body[2]
            if name not in announced:
                return Message.new_error(message, "org.freedesktop.Avahi.TimeoutError", "Timeout reached")
            return Message.new_method_return(
                message,
                "iissssisqaayu",
                [2, 0, name, "_airplay._tcp", "local", "tv.local", 0, "192.168.1.20", 7000, [], 0],
            )

        service.add_message_handler(handler)
        yield calls
        service.disconnect()


async def test_announced_names_resolve_through_avahi(avahi):
    probe = Advertisement()
    assert await probe.announced("Living Room TV")
    assert not await probe.announced("Kitchen TV")
    assert [c[2] for c in avahi] == ["Living Room TV", "Kitchen TV"]
    assert all(c[3:5] == ["_airplay._tcp", "local"] for c in avahi)
    # A name that cannot even be sent (not valid UTF-8) is simply not announced.
    assert not await probe.announced("Den \udc80")


async def test_no_system_bus_means_not_announced():
    # conftest points the system bus at a socket that does not exist: the machine's Avahi is never asked.
    assert not await Advertisement().announced("Living Room TV")
