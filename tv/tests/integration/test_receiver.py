"""The TV app against the real receiver process (`couchloom-castd --fixture`, over ui.sock).

Needs the receiver installed in some environment: set COUCHLOOM_CASTD to its `couchloom-castd`
(on the build box: a private venv with `pip install -e protocol -e receiver`). Skipped otherwise.
Each test starts its own receiver with private config, state, cache and runtime dirs.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest
from conftest import pump

CASTD = os.environ.get("COUCHLOOM_CASTD") or shutil.which("couchloom-castd")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not CASTD, reason="couchloom-castd is not installed (set COUCHLOOM_CASTD)"),
]


class Receiver:
    def __init__(self, root: Path, fixture: str) -> None:
        self.root = root
        self.fixture = fixture
        self.socket = root / "runtime" / "couchloom-cast" / "ui.sock"
        self.ready = root / "ready.json"
        self.log = root / "castd.log"
        self.process: subprocess.Popen | None = None

    def start(self) -> None:
        env = dict(os.environ, COUCHLOOM_CAST_TEST="1")
        for name in ("config", "data", "state", "cache", "runtime"):
            (self.root / name).mkdir(parents=True, exist_ok=True)
            env[f"XDG_{name.upper()}_{'DIR' if name == 'runtime' else 'HOME'}"] = str(self.root / name)
        (self.root / "runtime").chmod(0o700)
        self.ready.unlink(missing_ok=True)
        with self.log.open("a") as log:
            self.process = subprocess.Popen(
                [
                    CASTD,
                    "--fixture",
                    self.fixture,
                    "--ui-socket",
                    str(self.socket),
                    "--native-port",
                    "0",
                    "--browser-port",
                    "0",
                    "--native-host",
                    "127.0.0.1",
                    "--no-mdns",
                    "--ready-file",
                    str(self.ready),
                ],
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        end = time.monotonic() + 30
        while not self.ready.exists():
            if self.process.poll() is not None or time.monotonic() > end:
                raise RuntimeError("the receiver did not start:\n" + self.log.read_text())
            time.sleep(0.1)

    def stop(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.send_signal(signal.SIGTERM)
            try:
                self.process.wait(10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.process = None


@pytest.fixture
def castd(tmp_path):
    started: list[Receiver] = []

    def start(fixture: str) -> Receiver:
        r = Receiver(tmp_path, fixture)
        r.start()
        started.append(r)
        return r

    yield start
    for r in started:
        r.stop()


def connect(socket: Path):
    from couchloom_cast_tv.model import CastModel
    from couchloom_cast_tv.uisocket import SocketBackend

    backend = SocketBackend(socket)
    model = CastModel(backend)
    resyncs = []
    original = backend.resync
    backend.resync = lambda: (resyncs.append(1), original())
    finished: list[tuple] = []
    model.commandFinished.connect(lambda *args: finished.append(args))
    model.start()
    assert pump(10, lambda: model.ready and model.connection == "online")
    return model, finished, resyncs


def result_of(finished: list[tuple], request_id: str, seconds: float = 10):
    assert pump(seconds, lambda: any(f[0] == request_id for f in finished)), "no reply"
    return next(f for f in finished if f[0] == request_id)


def test_snapshot_decision_and_reconnect(qapp, castd):
    receiver = castd("guest-request")
    model, finished, resyncs = connect(receiver.socket)

    # the owner snapshot names the decision to raise
    assert model.surface == {"kind": "incoming_cast", "id": "r-coast"}
    assert any(r["request_id"] == "r-coast" for r in model.snapshot["requests"])
    assert "settings" in model.snapshot and "devices" in model.snapshot

    # a decision round trip; its effects arrive as events, without a new snapshot
    request_id = model.send("request.decide", {"request_id": "r-coast", "decision": "queue"})
    _id, command, ok, _result, error = result_of(finished, request_id)
    assert (command, ok) == ("request.decide", True), error
    assert pump(5, lambda: model.surface is None)
    assert not any(r["request_id"] == "r-coast" for r in model.snapshot["requests"])
    assert not resyncs

    # a setting changes through an event too
    request_id = model.send("settings.set", {"key": "history.enabled", "value": True})
    assert result_of(finished, request_id)[2]
    assert pump(5, lambda: model.snapshot["settings"].get("history.enabled") is True)

    # the receiver goes away and comes back: offline, then online with a fresh snapshot
    receiver.stop()
    assert pump(10, lambda: model.connection == "offline")
    receiver.start()
    assert pump(15, lambda: model.connection == "online")
    assert model.snapshot["session_id"]
    assert model.surface == {"kind": "incoming_cast", "id": "r-coast"}  # the fixture again


def test_pairing_decision(qapp, castd):
    receiver = castd("pairing-pending")
    model, finished, resyncs = connect(receiver.socket)
    assert model.surface == {"kind": "pairing_request", "id": "p-alex"}
    request_id = model.send("pairing.decide", {"pairing_id": "p-alex", "allow": False})
    assert result_of(finished, request_id)[2]
    assert pump(5, lambda: model.surface is None and not model.snapshot["pairing"]["requests"])
    assert not resyncs


def test_settings_lists_in_the_receiver_shapes(qapp, castd):
    receiver = castd("household-owner")
    model, finished, _ = connect(receiver.socket)
    _id, _c, ok, connections, error = result_of(finished, model.send("connections.list", {}))
    assert ok, error
    assert isinstance(connections, list) and all({"id", "name", "state"} <= set(c) for c in connections)
    _id, _c, ok, players, error = result_of(finished, model.send("players.list", {}))
    assert ok, error
    assert "players" in players and "defaults" in players


def test_the_surface_answers_with_the_remote(qapp, castd):
    """The real app, started like the receiver starts it (--surface): OK on T05 queues the cast."""
    from PySide6.QtCore import QObject, Qt
    from PySide6.QtTest import QTest

    from couchloom_cast_tv.app import QML_DIR, build, parse_args

    receiver = castd("guest-request")
    _app, engine, model, _backend = build(
        parse_args(["--socket", str(receiver.socket), "--surface", "incoming_cast"])
    )
    engine.load(str(QML_DIR / "Main.qml"))
    entry = engine.rootObjects()[0]
    model.start()
    surface = entry.property("surfaceWindow")
    window = entry.property("window")
    assert pump(10, lambda: surface.isVisible())
    assert not window.isVisible()  # started for a decision: only the surface shows
    surface.requestActivate()
    pump(0.3)
    effect = surface.findChild(QObject, "incomingEffect")
    assert effect.property("text") == "This will replace Alpine Light."
    focused = surface.activeFocusItem()
    assert focused is not None and focused.objectName() in ("queueButton", "playNowButton")
    QTest.keyClick(surface, Qt.Key.Key_Return)
    assert pump(5, lambda: not surface.isVisible())
    assert pump(5, lambda: model.surface is None)
    request = json.dumps(model.snapshot.get("requests"))
    assert "r-coast" not in request
    engine.deleteLater()


def test_filling_the_screen_in_landscape_goes_round_through_the_receiver(qapp, castd):
    receiver = castd("household-owner")
    model, finished, _ = connect(receiver.socket)
    assert model.snapshot["settings"]["mirror.fill_landscape"] is True
    _id, _c, ok, _result, error = result_of(
        finished, model.send("settings.set", {"key": "mirror.fill_landscape", "value": False})
    )
    assert ok, error
    assert pump(5, lambda: model.snapshot["settings"]["mirror.fill_landscape"] is False)


def test_after_a_cast_ends_goes_round_through_the_receiver(qapp, castd):
    receiver = castd("household-owner")
    model, finished, _ = connect(receiver.socket)
    assert model.snapshot["settings"]["cast.after"] == "keep_paused"
    _id, _c, ok, _result, error = result_of(
        finished, model.send("settings.set", {"key": "cast.after", "value": "resume"})
    )
    assert ok, error
    assert pump(5, lambda: model.snapshot["settings"]["cast.after"] == "resume")
    _id, _c, ok, _result, error = result_of(
        finished, model.send("settings.set", {"key": "cast.after", "value": "sometimes"})
    )
    assert not ok and error["code"] == "invalid_request"


def art_refs(value) -> list[str]:
    if isinstance(value, dict):
        return [r for k, v in value.items() for r in (art_refs(v) if k not in ("artwork", "thumb") else [v])]
    if isinstance(value, list):
        return [r for v in value for r in art_refs(v)]
    return []


def test_artwork_and_history_replay_from_the_receiver(qapp, castd):
    receiver = castd("household-owner")
    model, finished, _ = connect(receiver.socket)
    refs = [r for r in art_refs(model.snapshot) if r.startswith("/api/v1/art/")]
    assert refs, "the fixture snapshot names pictures"
    ref = refs[0]
    assert model.art(ref) == ""
    assert pump(10, lambda: model.art(ref).startswith("image://art/")), "no picture over art.get"
    assert not model._art_unsupported

    # history.replay is a known command. The fixture's history rows are shown but not stored
    # (receiver fixture mode), so replaying one is refused as an unknown entry, not an unknown command.
    history = model.history
    assert history, "the fixture has history"
    _id, command, ok, _result, error = result_of(
        finished, model.send("history.replay", {"history_id": history[0]["history_id"], "action": "queue"})
    )
    assert command == "history.replay"
    assert ok or (error["code"] == "not_found" and error["message"] != "Unknown command"), error
    _id, _c, ok, _result, error = result_of(
        finished, model.send("history.replay", {"history_id": history[0]["history_id"], "action": "later"})
    )
    assert not ok and error["code"] == "invalid_request"


def test_airplay_access_goes_round_through_the_receiver(qapp, castd):
    """The settings row's own words follow the receiver, and its commands are ones it knows."""
    from PySide6.QtCore import Q_ARG, QMetaObject, QObject

    from couchloom_cast_tv.app import QML_DIR, build, parse_args

    receiver = castd("household-owner")
    _app, engine, model, _backend = build(parse_args(["--socket", str(receiver.socket), "--windowed"]))
    finished: list[tuple] = []
    model.commandFinished.connect(lambda *args: finished.append(args))
    engine.load(str(QML_DIR / "Main.qml"))
    window = engine.rootObjects()[0].property("window")
    model.start()
    assert pump(10, lambda: model.ready and model.connection == "online")
    assert model.snapshot["receiver"]["airplay"]["access"] == "pin"  # the default
    _id, _c, ok, _r, error = result_of(
        finished, model.send("settings.set", {"key": "airplay.access", "value": "anyone"})
    )
    assert ok, error
    assert pump(5, lambda: model.snapshot["receiver"]["airplay"]["access"] == "anyone")
    assert result_of(finished, model.send("airplay.close_pin", {"pin_id": "ap-none"}))[2]
    QMetaObject.invokeMethod(window, "openSettings", Q_ARG("int", 0))
    assert pump(5, lambda: window.findChild(QObject, "connectionsPane") is not None)
    row = window.findChild(QObject, "connection_airplay")
    assert row is not None and row.property("value") == "On"  # as the sample household says
    assert result_of(finished, model.send("settings.set", {"key": "airplay.enabled", "value": False}))[2]
    assert pump(5, lambda: row.property("value") == "Off")
    engine.deleteLater()


def test_browser_access_is_set_up_tested_and_turned_off(qapp, castd):
    """The Browser access section's commands, answered and followed by the real receiver."""
    receiver = castd("household-owner")
    model, finished, resyncs = connect(receiver.socket)

    def send(command: str, args: dict):
        _id, _c, ok, result, error = result_of(finished, model.send(command, args))
        return ok, result, error

    ok, _result, error = send("settings.set", {"key": "browser.origin", "value": "http://cast.example"})
    assert not ok and error["message"]  # the TV shows this sentence
    # nothing answers there: a name that never resolves (RFC 6761)
    ok, _result, error = send("settings.set", {"key": "browser.origin", "value": "https://Cast.Invalid/"})
    assert ok, error
    assert pump(5, lambda: model.snapshot["browser"]["origin"] == "https://cast.invalid")
    assert model.snapshot["browser"]["state"] == "set_up"
    ok, config, error = send("browser.config", {"proxy": "caddy"})
    assert ok, error
    assert config["text"].startswith("cast.invalid {")

    assert send("browser.test", {})[0]
    assert pump(30, lambda: model.snapshot["browser"]["last"] is not None)
    browser = model.snapshot["browser"]
    assert (browser["state"], browser["reason"], browser["checking"]) == ("problem", "dns", False)
    assert send("browser.off", {})[0]
    assert pump(5, lambda: model.snapshot["browser"]["state"] == "off")
    assert not resyncs


def test_mirroring_from_the_receiver_to_the_end(qapp, castd):
    """The real app on the receiver's mirroring session: it holds the keys, answers the details
    whatever the receiver measures, and Back then Stop ends the session at the receiver."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from couchloom_cast_tv.app import QML_DIR, build, parse_args

    receiver = castd("mirror")
    _app, engine, model, _backend = build(parse_args(["--socket", str(receiver.socket)]))
    engine.load(str(QML_DIR / "Main.qml"))
    surface = engine.rootObjects()[0].property("surfaceWindow")
    failed = []
    model.commandFinished.connect(lambda _id, command, ok, _r, error: ok or failed.append((command, error)))
    model.start()
    assert pump(10, surface.isVisible)

    def press(*keys) -> str:
        for key in keys:
            surface.requestActivate()
            pump(0.1)
            QTest.keyClick(surface, key)
            pump(0.5)
        item = surface.activeFocusItem()
        return item.objectName() if item is not None else ""

    pump(0.5)
    assert surface.activeFocusItem().objectName() == "hideControls"
    assert press(Qt.Key.Key_Return) == "mirrorKeys"
    assert press(Qt.Key.Key_Left, Qt.Key.Key_Down) == "mirrorKeys"
    assert press(Qt.Key.Key_Return, Qt.Key.Key_Right, Qt.Key.Key_Return) == "connectionDetails"
    assert pump(5, lambda: not model.pending("mirror.stats"))
    assert failed == []
    press(Qt.Key.Key_Escape)
    assert press(Qt.Key.Key_Escape) == "keepButton"
    press(Qt.Key.Key_Left, Qt.Key.Key_Return)
    assert not surface.isVisible()
    assert pump(5, lambda: model.snapshot.get("mirror") is None and model.surface is None), failed
    engine.deleteLater()


def household_that_waits(castd, tmp_path, monkeypatch):
    """A receiver with a mirror whose phone can say that the TV shows something else, and the app for it."""
    from couchloom_cast_tv.app import build, parse_args

    source = Path(__file__).resolve().parents[3] / "protocol" / "fixtures"
    household = json.loads((source / "mirror.json").read_text(encoding="utf-8"))
    household["mirror"]["background"] = False
    folder = tmp_path / "fixtures"
    folder.mkdir()
    (folder / "mirror-waits.json").write_text(json.dumps(household), encoding="utf-8")
    monkeypatch.setenv("COUCHLOOM_CAST_FIXTURES", str(folder))
    receiver = castd("mirror-waits")
    _app, engine, model, _backend = build(
        parse_args(["--socket", str(receiver.socket), "--surface", "mirror"])
    )
    return receiver, engine, model


def cast_photos(receiver, model) -> None:
    asked = {"kind": "immich", "album_id": "al-italian-summer", "asset_ids": [], "start_index": 0}
    preview = call(receiver.socket, "resolve", input=asked)["preview_id"]
    cast = {"command_id": "photos-0001", "tv_id": model.snapshot["tv"]["id"], "preview_id": preview}
    call(receiver.socket, "commands.submit", action="play_now", candidate=0, **cast)


def test_photos_are_in_front_again_after_a_mirror_over_them(qapp, castd, tmp_path, monkeypatch):
    """The mirror was brought back from the task list, which minimizes the app's window."""
    from PySide6.QtCore import Q_ARG, QMetaObject, QObject

    from couchloom_cast_tv.app import QML_DIR

    receiver, engine, model = household_that_waits(castd, tmp_path, monkeypatch)
    engine.load(str(QML_DIR / "Main.qml"))
    surface = engine.rootObjects()[0].property("surfaceWindow")
    window = engine.rootObjects()[0].property("window")
    content = surface.findChild(QObject, "surfaceContent")

    def plays() -> tuple:
        now = model.snapshot.get("now_playing") or {}
        return now.get("status"), now.get("background", False)

    model.start()
    assert pump(10, surface.isVisible)
    cast_photos(receiver, model)
    assert pump(10, window.isVisible)
    assert pump(5, lambda: model.snapshot["mirror"]["background"] and plays() == ("playing", False)), plays()
    window.hide()
    QMetaObject.invokeMethod(content, "bringBack")
    assert pump(5, surface.isVisible)
    assert pump(5, lambda: plays() == ("paused", True)), plays()
    seen = []
    model.snapshotChanged.connect(lambda: seen.append((plays()[0], window.isVisible())))
    QMetaObject.invokeMethod(content, "stopMirror", Q_ARG("bool", False))
    assert pump(5, lambda: window.isVisible() and plays() == ("playing", False)), plays()
    assert model.snapshot.get("mirror") is None and ("playing", False) not in seen
    engine.deleteLater()


def test_a_mirror_waits_while_couchloom_is_not_in_front(qapp, castd, tmp_path, monkeypatch):
    """Home, and back: the app, started by the receiver for the mirror, tells the receiver both."""
    from PySide6.QtCore import Q_ARG, QMetaObject, QObject

    from couchloom_cast_tv.app import QML_DIR

    receiver, engine, model = household_that_waits(castd, tmp_path, monkeypatch)
    left = []
    engine.quit.connect(lambda: left.append(1))
    engine.load(str(QML_DIR / "Main.qml"))
    surface = engine.rootObjects()[0].property("surfaceWindow")
    content = surface.findChild(QObject, "surfaceContent")
    failed = []
    model.commandFinished.connect(lambda _id, command, ok, _r, error: ok or failed.append((command, error)))
    said = []
    model.snapshotChanged.connect(lambda: said.append((model.snapshot.get("mirror") or {}).get("resuming")))
    model.start()
    assert pump(10, surface.isVisible)
    for _ in range(2):  # and once more: the second time is no different
        said.clear()
        QMetaObject.invokeMethod(content, "leaveMirror")
        assert not surface.isVisible()
        assert pump(5, lambda: model.snapshot["mirror"]["background"] and model.surface is None), failed
        pump(0.5)
        assert left == [] and content.property("resting") and not surface.isVisible()
        QMetaObject.invokeMethod(content, "bringBack")
        assert pump(5, surface.isVisible), failed
        assert model.snapshot["mirror"]["background"] is False
        assert model.surface == {"kind": "mirror", "id": "m-alex"}
        # first it waits for the phone's picture, and then nothing covers that
        assert pump(5, lambda: True in said and said[-1] is False), said
        assert not surface.findChild(QObject, "mirrorCover").property("visible")
    # Photos over the mirror: the app's window opens for them, and does not bring the mirror back
    window = engine.rootObjects()[0].property("window")
    assert not window.isVisible()
    cast_photos(receiver, model)
    assert pump(10, window.isVisible), failed
    assert pump(5, lambda: model.snapshot["mirror"]["background"] and not surface.isVisible())
    window.requestActivate()
    pump(1)
    assert model.snapshot["mirror"]["background"] and content.property("resting")
    window.hide()
    assert failed == [] and left == []
    QMetaObject.invokeMethod(content, "stopMirror", Q_ARG("bool", True))  # it lets go of the keys
    assert not surface.isVisible()
    assert pump(5, lambda: model.snapshot.get("mirror") is None and left == [1]), failed
    engine.deleteLater()


def call(socket: Path, command: str, **arguments) -> dict:
    """One command on a second connection to the receiver, like another local program."""
    import socket as sockets

    with sockets.socket(sockets.AF_UNIX) as client:
        client.settimeout(10)
        client.connect(str(socket))
        client.sendall(json.dumps({"id": 1, "command": command, **arguments}).encode() + b"\n")
        for line in client.makefile():
            answer = json.loads(line)
            if answer.get("id") == 1 and "ok" in answer:
                assert answer["ok"], answer
                return answer["result"]
    raise AssertionError("no answer")


def start_app(receiver: Receiver, screen: str | None):
    """The real app on one screen, and a way to press the remote's keys in it."""
    from PySide6.QtCore import Q_ARG, QMetaObject
    from PySide6.QtTest import QTest

    from couchloom_cast_tv.app import QML_DIR, build, parse_args

    _app, engine, model, _backend = build(parse_args(["--socket", str(receiver.socket), "--windowed"]))
    engine.load(str(QML_DIR / "Main.qml"))
    window = engine.rootObjects()[0].property("window")
    finished: list[tuple] = []
    model.commandFinished.connect(lambda *args: finished.append(args))
    model.start()
    assert pump(10, lambda: model.ready and window.isVisible())
    assert "connections.list" not in [f[1] for f in finished]  # asked for when Settings shows them
    if screen is not None:
        assert QMetaObject.invokeMethod(window, "showScreen", Q_ARG("QString", screen))
    pump(1)

    def press(*keys) -> str:
        for key in keys:
            window.requestActivate()
            pump(0.1)
            QTest.keyClick(window, key)
            pump(0.6)
        item = window.activeFocusItem()
        return item.objectName() if item is not None else ""

    return engine, model, finished, press


def test_music_assistant_is_tested_and_connected_from_its_row(qapp, castd):
    from PySide6.QtCore import Qt

    receiver = castd("household-owner")
    engine, _model, finished, press = start_app(receiver, "T13")
    assert pump(10, lambda: any(f[1] == "connections.list" for f in finished))
    listed = next(f for f in finished if f[1] == "connections.list")
    assert "music_assistant" in [c["id"] for c in listed[3]]
    # the only row before the receiver's list came was AirPlay's, the last one
    assert press(Qt.Key.Key_Up, Qt.Key.Key_Up) == "connection_music_assistant"
    assert press(Qt.Key.Key_Return) == "testConnection"
    assert press(Qt.Key.Key_Return) == "connection_music_assistant"
    assert pump(5, lambda: any(f[1] == "connections.test" and f[2] for f in finished))
    assert press(Qt.Key.Key_Return, Qt.Key.Key_Down) == "couchsideSignIn"
    assert press(Qt.Key.Key_Return) == "connection_music_assistant"
    assert pump(5, lambda: any(f[1] == "connections.import" for f in finished))
    # this fixture has no Couchside to read; a receiver older than the command doesn't know it
    done = next(f for f in finished if f[1] == "connections.import")
    assert done[2] or done[4]["message"], done
    assert press(Qt.Key.Key_Down) != ""  # and the remote goes on
    engine.deleteLater()


def test_couchsides_screen_is_opened_again_for_the_music_that_plays(qapp, castd):
    import uuid

    receiver = castd("household")
    link = {"kind": "url", "url": "https://music.apple.com/us/album/sample/1?i=2"}
    preview = call(receiver.socket, "resolve", input=link)
    tv = call(receiver.socket, "info")["tv_id"]
    command = {"command_id": uuid.uuid4().hex, "tv_id": tv, "preview_id": preview["preview_id"]}
    call(receiver.socket, "commands.submit", **command, action="play_now")
    engine, model, finished, _press = start_app(receiver, "T18")
    assert pump(5, lambda: (model.snapshot["now_playing"] or {}).get("command_id") == command["command_id"])
    assert pump(5, lambda: model.commandDetail.get("shown") == "now_playing"), model.commandDetail
    _id, _c, ok, shown, error = result_of(
        finished, model.send("commands.show", {"command_id": command["command_id"]})
    )
    assert ok and shown["detail"]["phase"] == "opening_app", error
    assert pump(5, lambda: model.commandDetail.get("shown") == "now_playing")
    assert "partial" not in model.commandDetail
    engine.deleteLater()


def test_how_airplay_does_reaches_the_connections_menu(qapp, castd, tmp_path, monkeypatch):
    """`receiver.airplay.health` of the real receiver, in the words of the AirPlay menu."""
    from PySide6.QtCore import Q_ARG, QMetaObject, QObject

    from couchloom_cast_tv.app import QML_DIR, build, parse_args

    source = Path(__file__).resolve().parents[3] / "protocol" / "fixtures"
    household = json.loads((source / "household-owner.json").read_text(encoding="utf-8"))
    health = json.loads((source / "responses" / "airplay-health.json").read_text(encoding="utf-8"))["value"]
    household["receiver"]["airplay"]["health"] = health
    folder = tmp_path / "fixtures"
    folder.mkdir()
    (folder / "airplay-watched.json").write_text(json.dumps(household), encoding="utf-8")
    monkeypatch.setenv("COUCHLOOM_CAST_FIXTURES", str(folder))
    receiver = castd("airplay-watched")
    _app, engine, model, _backend = build(parse_args(["--socket", str(receiver.socket), "--windowed"]))
    engine.load(str(QML_DIR / "Main.qml"))
    window = engine.rootObjects()[0].property("window")
    model.start()
    assert pump(10, lambda: model.ready and model.connection == "online")
    got = model.snapshot["receiver"]["airplay"]["health"]
    assert got == {**health, "checked_at": None}  # nothing looks after the sample household's
    QMetaObject.invokeMethod(window, "openSettings", Q_ARG("int", 0))
    assert pump(5, lambda: window.findChild(QObject, "connection_airplay") is not None)
    QMetaObject.invokeMethod(window.findChild(QObject, "connection_airplay"), "clicked")
    header = window.findChild(QObject, "connectionMenuHeader")
    assert pump(5, lambda: "Restarts: 2, last " in header.property("subtitle"))
    assert header.property("subtitle").endswith("UxPlay 1.73.7")
    engine.deleteLater()


def test_a_failed_update_and_the_setting_reach_the_update_rows(qapp, castd, tmp_path):
    """The updater's state.json through the real receiver to the words on T16's update rows."""
    from PySide6.QtCore import QObject

    folder = tmp_path / "data/couchloom-cast/update"
    folder.mkdir(parents=True)
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    last = {"outcome": "failed", "reason": "offline", "trigger": "timer", "at": at}
    state = {"phase": "idle", "phase_at": at, "version": "0.1.0", "install": "user", "last": last}
    (folder / "state.json").write_text(json.dumps(state))
    receiver = castd("household-owner")
    engine, model, _finished, _press = start_app(receiver, "T16")
    window = engine.rootObjects()[0].property("window")
    assert pump(5, lambda: window.findChild(QObject, "autoUpdate") is not None)
    auto, now = (window.findChild(QObject, name) for name in ("autoUpdate", "updateNow"))
    assert pump(5, lambda: "Failed: GitHub could not be reached" in now.property("description"))
    assert auto.property("description").startswith("Tries again at start-up, never")
    model.send("settings.set", {"key": "update.auto", "value": False})
    assert pump(5, lambda: auto.property("description") == "Every night, never while something plays")
    engine.deleteLater()


def cast_an_album(receiver, model) -> None:
    asked = {"kind": "immich", "album_id": "al-italian-summer", "asset_ids": [], "start_index": 0}
    preview = call(receiver.socket, "resolve", input=asked)["preview_id"]
    body = {"command_id": "photos-0001", "tv_id": model.snapshot["tv"]["id"], "preview_id": preview}
    call(receiver.socket, "commands.submit", action="play_now", candidate=0, **body)


def test_a_plain_start_gives_home_the_remote(qapp, castd):
    from PySide6.QtCore import Qt

    engine, _model, _finished, press = start_app(castd("household-owner"), None)
    assert press() == "pairButton"
    assert press(Qt.Key.Key_Right) == "guestButton"
    engine.rootObjects()[0].property("window").close()
    engine.deleteLater()


def test_photos_can_be_stopped_during_the_first_one(qapp, castd):
    receiver = castd("household-owner")
    model, _finished, _resyncs = connect(receiver.socket)
    cast_an_album(receiver, model)

    def now() -> dict:
        return model.snapshot.get("now_playing") or {}

    assert pump(3, lambda: now().get("command_id") == "photos-0001")
    assert pump(3, lambda: "stop" in now()["capabilities"]), now()
    call(receiver.socket, "control", command_id="stop-0001", item_id=now()["item_id"], action="stop")
    assert pump(5, lambda: now().get("command_id") != "photos-0001"), now()


@pytest.mark.parametrize("home", [True, False])
def test_declining_a_cast_over_photos_leaves_what_is_shown(qapp, castd, home):
    """Home over the question stays; without it the photos have the keys again."""
    receiver = castd("guest-request")
    engine, model, _finished, _press = start_app(receiver, "T01")
    entry = engine.rootObjects()[0]
    window, surface = entry.property("window"), entry.property("surfaceWindow")
    assert pump(5, surface.isVisible)
    assert surface.property("appWasActive")
    cast_an_album(receiver, model)
    assert pump(5, lambda: (model.snapshot.get("now_playing") or {}).get("command_id") == "photos-0001")
    assert not pump(1, lambda: not surface.isActive())  # the photos are under it, and the keys stay its own
    if home:
        engine.rootContext().contextProperty("windowWatch").exposedChanged.emit(window, False)
    call(receiver.socket, "request.decide", request_id="r-coast", decision="decline")
    assert pump(5, lambda: not surface.isVisible())
    assert pump(2, window.isActive) is not home
    engine.deleteLater()
