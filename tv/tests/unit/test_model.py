"""The model on an in-memory backend: snapshots, events, commands, time, playback and artwork.

The backend's signals are delivered directly (one thread), so no event loop runs here; the model
on a real socket is in tests/component."""

from __future__ import annotations

import base64
import copy
import logging
from datetime import UTC, datetime

import pytest
from conftest import owner_snapshot

from couchloom_cast_tv.images import ArtStore
from couchloom_cast_tv.model import APPS, COMMANDS, CastModel
from couchloom_cast_tv.uisocket import Backend

NOW = datetime(2026, 12, 21, 20, 42, tzinfo=UTC)


class MemoryBackend(Backend):
    """Records what the model sends; the test plays the receiver by emitting messages."""

    def __init__(self, accept: bool = True) -> None:
        super().__init__()
        self.accept = accept
        self.sent: list[dict] = []
        self.started = 0
        self.resyncs = 0

    def start(self) -> None:
        self.started += 1

    def send(self, payload: dict) -> bool:
        self.sent.append(payload)
        return self.accept

    def resync(self) -> None:
        self.resyncs += 1

    def commands(self, name: str) -> list[dict]:
        return [m for m in self.sent if m["command"] == name]

    def reply(self, name: str, ok: bool = True, result=None, error=None, index: int = -1) -> None:
        request = self.commands(name)[index]
        self.message.emit({"id": request["id"], "ok": ok, "result": result, "error": error})


class RetryingBackend(MemoryBackend):
    def __init__(self) -> None:
        super().__init__()
        self.retries = 0

    def retry_now(self) -> None:
        self.retries += 1


@pytest.fixture
def backend(qapp):
    return MemoryBackend()


@pytest.fixture
def model(backend):
    return CastModel(backend, clock=NOW)


@pytest.fixture
def online(model, backend):
    """The model after the owner snapshot arrived."""
    backend.message.emit(owner_snapshot())
    return model


def finished_of(model) -> list[tuple]:
    calls: list[tuple] = []
    model.commandFinished.connect(lambda *args: calls.append(args))
    return calls


def event(model, name: str, data, step: int = 1, **extra) -> dict:
    return {
        "type": "event",
        "revision": model.snapshot["revision"] + step,
        "event": name,
        "data": data,
        **extra,
    }


# -- connection, snapshot and hello --------------------------------------------------------------------


def test_start_starts_the_backend(model, backend):
    model.start()
    assert backend.started == 1
    assert (model.connection, model.ready, model.surface) == ("connecting", False, None)


def test_the_snapshot_makes_it_online_and_it_says_hello_once(model, backend):
    changes = []
    model.connectionChanged.connect(lambda: changes.append(model.connection))
    snap = owner_snapshot()
    backend.message.emit(snap)
    assert (
        model.ready and {**model.snapshot, "history": model.history} == snap and model.connection == "online"
    )
    assert changes == ["online"]
    assert backend.commands("hello") == [{"id": backend.sent[0]["id"], "command": "hello", "client": "tv"}]
    backend.message.emit(owner_snapshot())  # a fresh snapshot on the same connection
    assert len(backend.commands("hello")) == 1 and changes == ["online"]


def test_hello_again_after_the_connection_was_lost(online, backend):
    changes = []
    online.connectionChanged.connect(lambda: changes.append(online.connection))
    backend.stateChanged.emit("offline")
    backend.stateChanged.emit("offline")  # no change, no signal
    backend.stateChanged.emit("online")
    assert changes == ["offline", "online"]
    backend.message.emit(owner_snapshot())
    assert len(backend.commands("hello")) == 2


def test_a_refused_hello_is_tried_with_the_next_snapshot(qapp):
    backend = MemoryBackend(accept=False)
    model = CastModel(backend, clock=NOW)
    notices = []
    model.notice.connect(lambda *args: notices.append(args))
    backend.message.emit(owner_snapshot())
    backend.accept = True
    backend.message.emit(owner_snapshot())
    assert len(backend.commands("hello")) == 2
    assert notices == []  # hello is quiet
    assert model.pending("hello")  # until the receiver answers it
    backend.reply("hello", result={})
    assert not model.pending("hello")


# -- events --------------------------------------------------------------------------------------------


def test_events_before_the_first_snapshot_are_ignored(model, backend):
    backend.message.emit({"type": "event", "revision": 9, "event": "queue", "data": {}})
    assert not model.ready and backend.resyncs == 0


def test_an_event_is_applied(online, backend):
    changed = []
    online.snapshotChanged.connect(lambda: changed.append(1))
    top = {"kind": "incoming_cast", "id": "r-1"}
    backend.message.emit(event(online, "surface", {"surface": top}, session_id="fixture-household"))
    assert online.surface == top and changed == [1]
    assert backend.resyncs == 0


def test_an_event_of_another_session_takes_a_new_snapshot(online, backend):
    before = online.snapshot
    backend.message.emit(event(online, "queue", {"items": []}, session_id="another-session"))
    assert backend.resyncs == 1 and online.snapshot is before


def test_an_event_that_cannot_be_applied_takes_a_new_snapshot(online, backend, caplog):
    caplog.set_level(logging.INFO, "couchloom_cast_tv.model")
    backend.message.emit(event(online, "queue", {"items": []}, step=5))
    assert backend.resyncs == 1
    assert "Taking a new snapshot: revision gap" in caplog.text


def test_a_history_event_asks_for_the_list(online, backend):
    rows = [{"history_id": "h-1", "at": "2026-12-21T20:00:00Z", "title": "Alpine Light"}]
    backend.message.emit(event(online, "history", {"changed": True}))
    assert backend.commands("history.list")[-1] == {"id": backend.sent[-1]["id"], "command": "history.list"}
    finished = finished_of(online)
    backend.reply("history.list", result={"enabled": True, "items": rows})
    assert online.history == rows
    assert finished == []  # the list is the model's own business


def test_the_history_is_read_only_by_who_shows_it(online, backend):
    """Every binding on the snapshot gets a copy of the whole at each event: 500 entries took a TV box a
    second, and a remote's key waited for ten."""
    assert online.history == owner_snapshot()["history"] and online.history
    assert "history" not in online.snapshot
    told = []
    online.historyChanged.connect(lambda: told.append("history"))
    online.snapshotChanged.connect(lambda: told.append("snapshot"))
    backend.message.emit(event(online, "queue", {"items": []}))
    assert told == ["snapshot"]
    backend.message.emit(event(online, "history", {"changed": True}))
    told.clear()
    backend.reply("history.list", result={"enabled": True, "items": [{"history_id": "h-1"}] * 500})
    assert told == ["history"] and len(online.history) == 500
    assert "history" not in online.snapshot


@pytest.mark.parametrize(
    "ok, result", [(False, None), (True, None), (True, {"enabled": False}), (True, {"items": "x"})]
)
def test_a_history_list_that_is_not_one_changes_nothing(online, backend, ok, result):
    before = copy.deepcopy(online.history)
    backend.message.emit(event(online, "history", {"changed": True}))
    backend.reply("history.list", ok=ok, result=result)
    assert online.history == before


def test_messages_of_no_known_kind_are_ignored(online, backend):
    finished = finished_of(online)
    before = online.snapshot
    backend.message.emit({"type": "pong"})
    backend.message.emit({"id": "x"})  # no "ok": not a response
    assert online.snapshot is before and finished == []


# -- commands ------------------------------------------------------------------------------------------


def test_a_command_is_sent_with_an_id_and_answered(online, backend):
    finished = finished_of(online)
    request_id = online.send("request.decide", {"request_id": "r-9", "decision": "queue"})
    assert len(request_id) == 12
    assert backend.sent[-1] == {
        "id": request_id,
        "command": "request.decide",
        "request_id": "r-9",
        "decision": "queue",
    }
    assert online.pending("request.decide")
    backend.reply("request.decide", result={"status": "queued"})
    assert finished == [(request_id, "request.decide", True, {"status": "queued"}, None)]
    assert not online.pending("request.decide")


def test_a_refused_command_reports_its_error(online, backend, caplog):
    caplog.set_level(logging.INFO, "couchloom_cast_tv.model")
    finished = finished_of(online)
    request_id = online.send("pairing.decide", {"pairing_id": "p-1", "allow": True})
    error = {"code": "conflict", "message": "Already done"}
    backend.reply("pairing.decide", ok=False, error=error)
    assert finished == [(request_id, "pairing.decide", False, None, error)]
    assert "Command pairing.decide failed: conflict" in caplog.text


def test_a_failure_without_details_is_reported_too(online, backend):
    finished = finished_of(online)
    online.send("queue.clear", None)
    assert backend.sent[-1]["command"] == "queue.clear"
    backend.reply("queue.clear", ok=False)
    assert finished[0][1:] == ("queue.clear", False, None, None)


def test_an_answer_nobody_asked_for_is_passed_on_without_a_command(online, backend):
    finished = finished_of(online)
    backend.message.emit({"id": "unknown", "ok": True, "result": {}})
    assert finished == [("unknown", "", True, {}, None)]


def test_unknown_commands_never_reach_the_backend(online, backend, caplog):
    count = len(backend.sent)
    assert online.send("rm.everything", {}) == ""
    assert len(backend.sent) == count
    assert "Refusing an unknown command rm.everything" in caplog.text
    assert {"hello", "art.get", "control.seek", "history.replay"} <= COMMANDS


def test_an_unreachable_receiver_is_said_once_per_command(qapp):
    backend = MemoryBackend(accept=False)
    model = CastModel(backend, clock=NOW)
    notices = []
    model.notice.connect(lambda *args: notices.append(args))
    assert model.send("queue.skip", {}) == ""
    assert notices == [("The receiver isn’t reachable. Try again in a moment.", "network-disconnect")]
    assert not model.pending("queue.skip")


def test_retry_reconnects_now_or_resyncs(model, backend, qapp):
    model.retry()
    assert backend.resyncs == 1
    retrying = RetryingBackend()
    CastModel(retrying).retry()
    assert (retrying.retries, retrying.resyncs) == (1, 0)


# -- time ----------------------------------------------------------------------------------------------


def test_time_texts_on_the_fixed_clock(model):
    assert model.clockText == "8:42 PM"
    assert model.timeOf("2026-12-21T09:05:00Z") == "9:05 AM"
    assert model.timeOf("not a time") == ""
    assert model.countdown("2026-12-21T20:44:05Z") == "2:05"
    assert model.countdown("") == ""
    assert model.secondsUntil("2026-12-21T20:43:00Z") == 60.0
    assert model.secondsUntil("2026-12-21T20:00:00Z") == 0.0
    assert model.secondsUntil("") == 0.0
    assert model.durationText(2707.0) == "45:07"
    assert model.durationText(5) == "0:05"
    assert model.durationText("45") == ""
    assert model.durationText(None) == ""


def test_days_ago_counts_calendar_days(model):
    assert model.daysAgo("2026-12-21T00:01:00Z") == 0
    assert model.daysAgo("2026-12-20T23:59:00Z") == 1
    assert model.daysAgo("2026-12-14T12:00:00Z") == 7
    assert model.daysAgo("") == -1


def test_dates_are_in_the_tvs_language(qapp, backend):
    from PySide6.QtCore import QLocale

    fixture = CastModel(backend, fixture_mode=True, clock=NOW)
    previous = QLocale()
    QLocale.setDefault(QLocale(QLocale.Language.English, QLocale.Country.UnitedKingdom))
    try:
        assert fixture.dateText("2026-12-20T18:00:00Z") == "Sunday, 20 December"
        assert fixture.dateText("bad") == ""
        assert fixture.shortDate("2026-12-20T18:00:00Z") == "20 Dec"
        QLocale.setDefault(QLocale(QLocale.Language.German, QLocale.Country.Germany))
        assert fixture.dateText("2026-12-20T18:00:00Z") == "Sonntag, 20 Dezember"
    finally:
        QLocale.setDefault(previous)


def test_fixtures_show_instants_as_written_and_live_mode_in_local_time(qapp, backend, monkeypatch):
    monkeypatch.setenv("TZ", "Pacific/Auckland")
    import time

    time.tzset()
    try:
        fixture = CastModel(backend, fixture_mode=True, clock=NOW)
        live = CastModel(backend, clock=NOW)
        assert fixture.clockText == "8:42 PM"
        assert live.clockText == "9:42 AM"  # 13 hours ahead of UTC in December
        assert live.timeOf("2026-12-21T20:42:00Z") == "9:42 AM"
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


def test_the_clock_ticks_only_outside_fixture_mode(qapp, backend):
    live = CastModel(backend)
    assert live._clock_timer.isActive() and live._clock_timer.interval() == 1000
    assert abs((live.now() - datetime.now(UTC)).total_seconds()) < 5
    assert not CastModel(backend, fixture_mode=True, clock=NOW)._clock_timer.isActive()


# -- playback: seconds on the wire, milliseconds for QML -----------------------------------------------


def now_playing(**changes) -> dict:
    value = {
        "item_id": "i-alpine",
        "status": "paused",
        "rate": 0,
        "position": 754.25,
        "position_at": "2026-12-21T20:41:00Z",
        "duration": 2707.0,
        "capabilities": ["play", "pause", "seek"],
        "media": {"type": "youtube_video", "title": "Alpine Light", "duration": 2700.0, "live": False},
    }
    value.update(changes)
    return value


def test_positions_and_durations_are_milliseconds(online, backend):
    backend.message.emit(event(online, "now_playing", now_playing()))
    assert online.positionMs == 754_250  # paused: no interpolation
    assert online.durationMs == 2_707_000
    assert (online.playing, online.seekable, online.live) == (False, True, False)
    assert online.can("seek") and not online.can("next")
    assert not online._ticker.isActive()


def test_a_playing_item_runs_its_position_and_the_ticker(online, backend):
    backend.message.emit(event(online, "now_playing", now_playing(status="playing", rate=1)))
    assert online.positionMs == 814_250  # 60 s after position_at
    assert online.playing and online._ticker.isActive()
    backend.message.emit(event(online, "now_playing", now_playing(status="playing", rate=1, position=800)))
    assert online._ticker.isActive()  # kept running
    backend.message.emit(event(online, "now_playing", now_playing(status="playing", rate=0)))
    assert not online.playing and not online._ticker.isActive()


def test_fixture_mode_never_runs_the_ticker(qapp):
    backend = MemoryBackend()
    model = CastModel(backend, fixture_mode=True, clock=NOW)
    backend.message.emit({**owner_snapshot(), "now_playing": now_playing(status="playing", rate=1)})
    assert model.playing and not model._ticker.isActive()


def test_the_duration_comes_from_the_media_when_the_item_has_none(online, backend):
    backend.message.emit(event(online, "now_playing", now_playing(duration=None)))
    assert online.durationMs == 2_700_000
    backend.message.emit(event(online, "now_playing", now_playing(duration=None, media={"live": False})))
    assert online.durationMs == 0 and not online.seekable and online.live
    backend.message.emit(event(online, "now_playing", now_playing(duration="long")))
    assert online.durationMs == 0


def test_seek_sends_seconds_clamped_to_the_duration(online, backend):
    backend.message.emit(event(online, "now_playing", now_playing()))
    request_id = online.seekMs(1_234_500)
    sent = backend.sent[-1]
    assert sent["id"] == request_id and sent["command"] == "control.seek"
    assert (sent["value"], sent["item_id"]) == (1234.5, "i-alpine") and len(sent["command_id"]) == 36
    online.seekMs(9_999_999)
    assert backend.sent[-1]["value"] == 2707.0


def test_live_items_and_items_without_seek_do_not_seek(online, backend):
    backend.message.emit(event(online, "now_playing", now_playing(media={"live": True})))
    assert online.live and not online.seekable
    assert online.seekMs(1000) == ""
    backend.message.emit(event(online, "now_playing", now_playing(capabilities=["pause"])))
    assert online.live and online.seekMs(1000) == ""
    assert not backend.commands("control.seek")


def test_controls_need_something_playing(online, backend):
    backend.message.emit(event(online, "now_playing", None))
    assert online.control("pause") == ""
    assert (online.positionMs, online.durationMs, online.live, online.playing) == (0, 0, False, False)
    backend.message.emit(event(online, "now_playing", now_playing()))
    online.control("play")
    assert "value" not in backend.sent[-1] and backend.sent[-1]["command"] == "control.play"
    online.control("seek_by", -10)
    assert backend.sent[-1]["value"] == -10


# -- artwork, QR codes and other apps ------------------------------------------------------------------


def picture() -> str:
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QColor, QImage

    image = QImage(4, 4, QImage.Format.Format_RGB32)
    image.fill(QColor("#2f8f83"))
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return base64.b64encode(bytes(buffer.data())).decode()


def test_art_is_asked_for_once_and_then_served(online, backend):
    changed = []
    online.artChanged.connect(lambda: changed.append(online.artRevision))
    assert online.art("/api/v1/art/abc def") == ""
    assert online.art("/api/v1/art/abc def") == ""  # asked already
    assert [m["path"] for m in backend.commands("art.get")] == ["/api/v1/art/abc def"]
    backend.reply("art.get", result={"mime": "image/png", "data": picture()})
    assert changed == [1]
    assert online.art("/api/v1/art/abc def") == "image://art/%2Fapi%2Fv1%2Fart%2Fabc%20def"
    assert len(backend.commands("art.get")) == 1


@pytest.mark.parametrize("ref", [None, "", 7, {"path": "/x"}])
def test_no_reference_no_picture(online, backend, ref):
    assert online.art(ref) == ""
    assert not backend.commands("art.get")


def test_at_most_sixteen_pictures_are_asked_for_at_once(online, backend):
    for i in range(20):
        online.art(f"/api/v1/art/{i}")
    assert len(backend.commands("art.get")) == 16


def test_a_picture_that_cannot_be_asked_for_is_asked_again_later(qapp):
    backend = MemoryBackend(accept=False)
    model = CastModel(backend, clock=NOW)
    assert model.art("/api/v1/art/a") == "" and model._art_requests == {}
    backend.accept = True
    model.art("/api/v1/art/a")
    assert len(backend.commands("art.get")) == 2 and list(model._art_requests.values()) == ["/api/v1/art/a"]


@pytest.mark.parametrize(
    "ok, result, error",
    [
        (True, {"data": base64.b64encode(b"not a picture").decode()}, None),
        (True, {"mime": "image/png"}, None),
        (True, None, None),
        (False, None, {"code": "not_found", "message": "No such picture"}),
        (False, None, "broken"),
    ],
)
def test_a_picture_that_does_not_arrive_changes_nothing(online, backend, ok, result, error):
    changed = []
    online.artChanged.connect(lambda: changed.append(1))
    online.art("/api/v1/art/x")
    backend.reply("art.get", ok=ok, result=result, error=error)
    assert changed == [] and online.artRevision == 0
    assert not online._art_unsupported


def test_pictures_lost_with_the_connection_are_asked_for_again(online, backend):
    for i in range(16):
        online.art(f"/api/v1/art/{i}")
    asked = []
    online.artChanged.connect(lambda: asked.append(online.art("/api/v1/art/0")))
    backend.stateChanged.emit("connecting")
    backend.message.emit(owner_snapshot())
    assert asked == [""] and len(backend.commands("art.get")) == 17
    assert list(online._art_requests.values()) == ["/api/v1/art/0"]


def test_an_older_receiver_without_art_gets_placeholders(online, backend, caplog):
    caplog.set_level(logging.INFO, "couchloom_cast_tv.model")
    online.art("/api/v1/art/a")
    online.art("/api/v1/art/b")
    unknown = {"code": "invalid_request", "message": "Unknown command"}
    backend.reply("art.get", ok=False, error=unknown, index=0)
    backend.reply("art.get", ok=False, error=unknown, index=1)
    assert online._art_unsupported
    assert caplog.text.count("cannot send pictures") == 1
    assert online.art("/api/v1/art/c") == ""
    assert len(backend.commands("art.get")) == 2


def test_an_answer_for_a_forgotten_picture_is_dropped(online, backend):
    online._pending["late"] = "art.get"
    backend.message.emit({"id": "late", "ok": True, "result": {"data": picture()}})
    assert online.artRevision == 0


def test_fixture_pictures_are_served_at_once(qapp, tmp_path):
    backend = MemoryBackend()
    model = CastModel(backend, fixture_mode=True, clock=NOW, art_store=ArtStore(tmp_path))
    assert model.art("fixture:alpine-light.jpg") == "image://art/fixture%3Aalpine-light.jpg"
    assert backend.sent == []
    assert model.fixtureMode and not CastModel(backend).fixtureMode


def test_qr_codes_are_image_urls(model):
    assert model.qr("") == ""
    assert model.qr("https://cast.home.example/g#i=abc") == (
        "image://qr/https%3A%2F%2Fcast.home.example%2Fg%23i%3Dabc"
    )


def test_fixture_mode_records_app_launches(qapp):
    model = CastModel(MemoryBackend(), fixture_mode=True, clock=NOW)
    assert model.appInstalled("couchside") and model.appInstalled("stremio")
    assert not model.appInstalled("browser")
    assert model.launchApp("couchside") is True
    assert model.launchApp("browser") is False
    assert model.launched == [APPS["couchside"]]


# -- how a cast went, and the terminal's command --------------------------------------------------------


def test_the_detail_of_the_followed_cast(online, backend):
    seen = []
    online.commandDetailChanged.connect(lambda: seen.append(online.commandDetail))
    finished = finished_of(online)
    online.followCommand("c-1")
    asked = backend.sent[-1]
    assert (asked["command"], asked["command_id"], seen) == ("commands.get", "c-1", [{}])
    answer = {"command_id": "c-1", "status": "playing", "detail": {"code": "playing"}}
    backend.message.emit({"id": asked["id"], "ok": True, "result": answer})
    assert online.commandDetail == {"code": "playing"} and finished == []
    backend.message.emit(event(online, "command", {**answer, "command_id": "c-2", "detail": {"code": "x"}}))
    assert online.commandDetail == {"code": "playing"}
    backend.message.emit(event(online, "command", {**answer, "detail": None}))
    assert online.commandDetail == {}
    # a new connection: asked again, and a receiver that no longer knows it says nothing new
    backend.message.emit(owner_snapshot())
    asked = backend.sent[-1]
    assert (asked["command"], asked["command_id"]) == ("commands.get", "c-1")
    backend.message.emit({"id": asked["id"], "ok": False, "error": {"code": "not_found", "message": "?"}})
    assert online.commandDetail == {} and finished == []
    count = len(backend.sent)
    online.followCommand("")
    assert len(backend.sent) == count


def test_the_terminal_command_fits_the_install(model, monkeypatch):
    assert model.connectCommand == "couchloom-cast-connect"
    monkeypatch.setattr("couchloom_cast_tv.model.flatpak_id", lambda: "org.example.Cast")
    assert model.connectCommand == "flatpak run --command=couchloom-cast-connect org.example.Cast"
