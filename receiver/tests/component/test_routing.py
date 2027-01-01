"""Which player a cast goes to, and how truthfully its progress reaches the phone."""

from __future__ import annotations

import asyncio
import logging
import uuid

import pytest
from couchloom_protocol import schemas
from couchloom_protocol.ports import (
    Availability,
    Candidate,
    ControlResult,
    Media,
    PlayerInfo,
    Problem,
    Resolution,
)

from couchloom_receiver import core as core_module
from couchloom_receiver.util import ApiError

from ..conftest import YT, cast, fakes_of, guest, pair, settle, trust

SONG = "https://music.apple.com/us/song/violet-hour"
QUERY = "June Vale Violet Hour"
SEARCH = Media("music_search", {"query": QUERY}, "Violet Hour", "June Vale", "Spotify")
UNCONTROLLABLE = Availability("uncontrollable", "Stremio TV is installed but cannot be controlled")


class Links:
    """A resolver that answers with what a test gives it."""

    id = "links"

    def __init__(self, *candidates, ambiguous=False, label=None):
        self.resolution = Resolution(list(candidates), ambiguous=ambiguous)
        if label:
            self.label = lambda url: label

    def claims(self, url):
        return url.startswith("https://links.example/")

    async def resolve(self, url, *, room):
        return self.resolution


def answer(rx, *candidates, **kw):
    rx.registry.add_resolver(Links(*candidates, **kw), priority=10)
    return "https://links.example/private-path"


def movie():
    return Candidate(Media("movie", {"imdb_id": "tt9000001"}, "The Crossing"), player_ids=("stremio",))


def song(*notes):
    ref = {"uri": "ytmusic://track/violet", "provider": "ytmusic", "item_id": "violet"}
    return Candidate(Media("music_track", ref, "Violet Hour"), player_ids=("couchside",), notes=notes)


def search():
    return Candidate(SEARCH, player_ids=("couchside",))


async def trusted(rx):
    alex, _ = await pair(rx)
    return trust(rx, alex, interrupt="play_now")


def details(rx, principal):
    """Every ``command`` event the principal's phone receives, in order."""
    sub, _ = rx.subscribe(principal, "ws")

    def read():
        out = []
        while not sub.queue.empty():
            message = sub.queue.get_nowait()
            if message and message.get("event") == "command":
                out.append((message["data"]["status"], message["data"]["detail"]))
        return out

    return read


# -- availability -------------------------------------------------------------------------------------


async def test_an_app_that_cannot_be_reached_is_never_the_default(rx):
    """Reported: ``{"id": "stremio", "default": true, "reachable": false}``."""
    fakes_of(rx).players["stremio"].reachable = False
    players, _notes = await rx.players_for("movie")
    assert [(p["id"], p["reachable"]) for p in players] == [("stremio", False)]
    assert players[0]["default"] is False


@pytest.mark.parametrize(
    ("state", "default", "problem"),
    [
        ("ready", True, None),
        ("launchable", True, None),
        ("unreachable", False, "player_unreachable"),
        ("uncontrollable", False, "player_unreachable"),
        ("missing", None, "player_missing"),
    ],
)
async def test_availability_decides_the_default_and_the_problem(rx, state, default, problem):
    alex = await trusted(rx)
    code = "player_missing" if state == "missing" else "player_unreachable"
    note = None if state in ("ready", "launchable") else "The reason, in plain words"
    fakes_of(rx).players["stremio"].availability = Availability(state, note, code)
    preview = await rx.resolve(alex, {"input": {"kind": "url", "url": answer(rx, movie())}})
    schemas.validate("resolved", preview)
    players = preview["candidates"][0]["players"]
    if default is None:
        assert players == []
    else:
        assert [(p["availability"], p["default"], p["note"]) for p in players] == [(state, default, note)]
        assert set(players[0]) == {"id", "name", "verified", "default", "note", "availability"}
    assert (preview["problem"] or {}).get("code") == problem
    if state in ("unreachable", "uncontrollable"):
        assert preview["problem"]["message"] == note
    listed = await rx.players_list(alex, "movie")
    schemas.validate("players", listed)
    assert [p["availability"] for p in listed["players"]] == [state]


async def test_a_closed_app_is_opened(rx):
    alex = await trusted(rx)
    stremio = fakes_of(rx).players["stremio"]
    stremio.availability, stremio.shown = Availability("launchable"), "item"
    result = await cast(rx, alex, answer(rx, movie()))
    await settle(rx)
    status = rx.command_status(alex, result["command_id"])
    assert status["status"] == "ready"
    assert (status["detail"]["phase"], status["detail"]["shown"]) == ("shown", "item")
    assert len(stremio.opens) == 1


async def test_a_usual_player_that_cannot_open_it_gives_way(rx):
    alex = await trusted(rx)
    rx.settings.set("players.default.webpage", "direct")
    fakes_of(rx).players["direct"].reachable = False
    players, notes = await rx.players_for("webpage")
    assert {p["id"]: p["default"] for p in players} == {"direct": False, "browser": True}
    assert notes and "usual player" in notes[0]
    assert (await rx.players_list(alex, None))["defaults"] == {"webpage": "direct"}  # the choice is kept


async def test_an_uncontrollable_app_fails_in_the_queue_instead_of_blocking_it(rx):
    alex = await trusted(rx)
    stremio = fakes_of(rx).players["stremio"]
    url = answer(rx, movie())
    await cast(rx, alex, YT)
    await settle(rx)
    film = await cast(rx, alex, url, action="queue")
    song_ = await cast(rx, alex, SONG, action="queue")
    stremio.availability = UNCONTROLLABLE
    fakes_of(rx).players["vacuumtube"].end()
    await settle(rx)
    failed = rx.command_status(alex, film["command_id"])
    assert failed["status"] == "failed" and failed["detail"]["message"] == UNCONTROLLABLE.note
    assert rx.command_status(alex, song_["command_id"])["status"] == "playing"
    assert stremio.opens == [] and rx.paused_reason is None


async def test_availability_can_differ_by_kind_of_media(rx):
    """Couchside can show a search while Music Assistant is not connected, but cannot play."""
    alex = await trusted(rx)
    couchside = fakes_of(rx).players["couchside"]
    note = "Music Assistant is not connected on this TV"
    couchside.per_type = {"music_track": Availability("uncontrollable", note, "provider_unavailable")}
    preview = await rx.resolve(alex, {"input": {"kind": "url", "url": SONG}})
    assert preview["problem"]["code"] == "provider_unavailable" and preview["problem"]["message"] == note
    result = await cast(rx, alex, answer(rx, search()))
    await settle(rx)
    status = rx.command_status(alex, result["command_id"])
    assert status["status"] == "ready" and status["detail"]["shown"] == "search"


async def test_no_app_for_any_match_is_a_clear_error_and_a_choice_still_works(rx):
    alex = await trusted(rx)
    fakes_of(rx).players["stremio"].availability = UNCONTROLLABLE
    video = Candidate(Media("youtube_video", {"video_id": "ALPINELIGHT"}, "Alpine Light"))
    url = answer(rx, movie(), video, ambiguous=True)
    result = await cast(rx, alex, url, candidate=None)
    assert result["status"] == "awaiting_approval"
    fakes_of(rx).players["vacuumtube"].installed = True
    rx.match_choose(rx.owner(), result["command_id"], 1)
    await settle(rx)
    assert rx.now["player"]["id"] == "vacuumtube"
    again = await cast(rx, alex, url, candidate=None)
    rx.match_choose(rx.owner(), again["command_id"], 0)  # a person insists: the reason is told
    await settle(rx)
    status = rx.command_status(alex, again["command_id"])
    assert status["status"] == "failed" and status["detail"]["message"] == UNCONTROLLABLE.note


async def test_a_match_without_any_app_cannot_be_chosen(rx):
    alex = await trusted(rx)
    fakes_of(rx).players["stremio"].installed = False
    video = Candidate(Media("youtube_video", {"video_id": "ALPINELIGHT"}, "Alpine Light"))
    result = await cast(rx, alex, answer(rx, movie(), video, ambiguous=True), candidate=None)
    with pytest.raises(ApiError) as refused:
        rx.match_choose(rx.owner(), result["command_id"], 0)
    assert refused.value.extra["problem"]["code"] == "player_missing"
    assert rx.match is not None  # still open: the other one can be chosen


# -- searches instead of an exact item ------------------------------------------------------------------


async def test_a_search_comes_first_and_plays_nothing(rx):
    alex = await trusted(rx)
    url = answer(rx, search(), song("substitute", "The same song from YouTube Music"))
    preview = await rx.resolve(alex, {"input": {"kind": "url", "url": url}})
    assert preview["problem"] is None and preview["ambiguous"] is False
    assert [c["media"]["type"] for c in preview["candidates"]] == ["music_search", "music_track"]
    await cast(rx, alex, SONG)
    await settle(rx)
    couchside = fakes_of(rx).players["couchside"]
    result = await cast(rx, alex, url)
    await settle(rx)
    status = rx.command_status(alex, result["command_id"])
    assert status["status"] == "ready" and status["detail"]["shown"] == "search"
    assert ("stop", None) in [c[:2] for c in couchside.controls]  # showing a search does not stop the song
    assert rx.queue == []


async def test_a_search_that_cannot_be_shown_gives_way_to_real_matches(rx):
    alex = await trusted(rx)
    couchside = fakes_of(rx).players["couchside"]
    couchside.per_type = {"music_search": Availability("missing")}
    url = answer(rx, search(), song("substitute", "The same song from YouTube Music"))
    preview = await rx.resolve(alex, {"input": {"kind": "url", "url": url}})
    assert [c["media"]["type"] for c in preview["candidates"]] == ["music_track"]
    assert preview["ambiguous"] is True  # a substitute is never played without a person


# -- progress -------------------------------------------------------------------------------------------


async def test_progress_is_told_step_by_step(rx):
    alex = await trusted(rx)
    read = details(rx, alex)
    await cast(rx, alex, SONG)
    await settle(rx)
    seen = [(status, detail["phase"], detail.get("shown")) for status, detail in read()]
    assert seen == [
        ("opening", "resolving", None),
        ("opening", "opening_app", None),
        ("playing", "playing", None),
        ("playing", "playing", "now_playing"),
    ]
    assert (
        rx.info()["capabilities"].items() >= {"command_progress": True, "player_availability": True}.items()
    )
    schemas.validate("info", rx.info())


async def test_the_player_that_accepts_and_fails_reaches_the_phone(rx):
    alex = await trusted(rx)
    fakes_of(rx).players["vacuumtube"].accept_only = True
    result = await cast(rx, alex, YT)
    await settle(rx)
    opening = rx.command_status(alex, result["command_id"])
    assert opening["status"] == "opening" and opening["detail"]["phase"] == "opening_app"
    problem = Problem("drm", "This video cannot be played here")
    fakes_of(rx).players["vacuumtube"].emit(status="failed", item_key="ALPINELIGHT", problem=problem)
    await settle(rx)
    failed = rx.command_status(alex, result["command_id"])
    assert failed["status"] == "failed" and failed["detail"]["code"] == "drm"
    assert "phase" not in failed["detail"]


@pytest.mark.parametrize("shown", ["item", None])
async def test_an_accepted_item_that_never_plays_is_told_in_bounded_time(rx, monkeypatch, shown):
    monkeypatch.setattr(core_module, "CONFIRM_TIMEOUT", 0.02)
    alex = await trusted(rx)
    player = fakes_of(rx).players["vacuumtube"]
    player.accept_only, player.shown = True, shown
    result = await cast(rx, alex, YT)
    await asyncio.sleep(0.05)
    await settle(rx)
    status = rx.command_status(alex, result["command_id"])
    if shown is None:
        assert status["status"] == "opening" and status["detail"]["code"] == "uncertain"
        assert "has not confirmed" in status["detail"]["message"]
        return
    assert status["status"] == "ready" and "has not started playing" in status["detail"]["message"]
    player.emit(status="opening", item_key="ALPINELIGHT")  # still loading: nothing new to say
    await settle(rx)
    assert rx.command_status(alex, result["command_id"])["status"] == "ready"
    player.emit(status="playing", item_key="ALPINELIGHT")
    await settle(rx)
    playing = rx.command_status(alex, result["command_id"])
    assert playing["status"] == "playing" and playing["detail"]["phase"] == "playing"


async def test_an_item_that_plays_in_time_is_left_alone(rx, monkeypatch):
    monkeypatch.setattr(core_module, "CONFIRM_TIMEOUT", 0.05)
    alex = await trusted(rx)
    fakes_of(rx).players["vacuumtube"].accept_only = True
    result = await cast(rx, alex, YT)
    await settle(rx)
    fakes_of(rx).players["vacuumtube"].emit(status="playing", item_key="ALPINELIGHT")
    await asyncio.sleep(0.08)
    assert rx.command_status(alex, result["command_id"])["detail"]["code"] == "playing"


async def test_an_open_confirmed_late_still_gets_its_screen(rx):
    alex = await trusted(rx)
    couchside = fakes_of(rx).players["couchside"]
    couchside.uncertain_next = True
    result = await cast(rx, alex, SONG)
    await settle(rx)
    status = rx.command_status(alex, result["command_id"])
    assert status["status"] == "playing" and status["detail"]["shown"] == "now_playing"
    assert len(couchside.opens) == 1 and couchside.shows == 1


@pytest.mark.parametrize(("media", "shown"), [(search(), "search"), (movie(), "item")])
async def test_a_late_confirmation_of_something_shown(rx, media, shown):
    alex = await trusted(rx)
    player = fakes_of(rx).players[media.player_ids[0]]
    player.uncertain_next = True
    result = await cast(rx, alex, answer(rx, media))
    await settle(rx)
    status = rx.command_status(alex, result["command_id"])
    assert (status["status"], status["detail"]["shown"]) == ("ready", shown)


async def test_a_choice_that_was_not_saved_is_still_said_while_it_plays(rx):
    alex, _ = await pair(rx)
    result = await cast(rx, alex, YT, player="vacuumtube", remember_player=True)
    assert result["detail"]["code"] == "not_saved" and result["detail"]["phase"] == "resolving"
    await settle(rx)
    detail = rx.command_status(alex, result["command_id"])["detail"]
    assert detail["code"] == "not_saved" and detail["phase"] == "playing"


# -- the app's screen, and its retry --------------------------------------------------------------------


async def test_music_that_plays_without_its_screen_is_a_partial_success(rx):
    alex = await trusted(rx)
    couchside = fakes_of(rx).players["couchside"]
    couchside.show_problem = Problem("player_unreachable", "Couchside did not become ready")
    result = await cast(rx, alex, SONG)
    await settle(rx)
    status = rx.command_status(alex, result["command_id"])
    schemas.validate("command_result", status)
    assert status["status"] == "playing"
    assert status["detail"]["partial"] == {
        "code": "ui_not_opened",
        "message": "Music is playing, but Couchside could not be opened.",
        "retry": "show",
    }
    couchside.show_problem = None
    read = details(rx, alex)
    first = rx.command_show(alex, result["command_id"])
    assert first["status"] == "playing" and first["detail"]["phase"] == "opening_app"
    assert first == rx.command_status(alex, result["command_id"]) and first["revision"] > status["revision"]
    assert (first["detail"]["player"], first["detail"]["player_name"]) == ("couchside", "Couchside")
    assert read() == [("playing", first["detail"])]  # and as an event
    rx.command_show(alex, result["command_id"])  # a second tap while the first is under way
    await settle(rx)
    done = rx.command_status(alex, result["command_id"])
    assert done["detail"]["shown"] == "now_playing" and "partial" not in done["detail"]
    assert len(couchside.opens) == 1 and couchside.shows == 2  # never another play


async def test_showing_again_is_for_the_sender_and_what_is_on_the_tv(rx):
    alex = await trusted(rx)
    maya, _ = await pair(rx, "Maya’s iPhone")
    result = await cast(rx, alex, SONG)
    await settle(rx)
    for who, command_id in ((maya, result["command_id"]), (alex, uuid.uuid4().hex)):
        with pytest.raises(ApiError) as unknown:
            rx.command_show(who, command_id)
        assert unknown.value.code == "not_found"
    assert rx.command_show(rx.owner(), result["command_id"])["status"] == "playing"
    await settle(rx)
    await cast(rx, alex, YT)
    await settle(rx)
    with pytest.raises(ApiError) as gone:
        rx.command_show(alex, result["command_id"])
    assert gone.value.code == "conflict"
    current = rx.now["command_id"]
    assert rx.command_show(alex, current)["status"] == "playing"
    await settle(rx)
    assert rx.command_status(alex, current)["detail"]["shown"] == "app"  # no screen of its own: focused


@pytest.mark.parametrize(
    ("error", "code"), [(TimeoutError(), "timeout"), (OSError("socket"), "OSError"), (None, "internal")]
)
async def test_a_screen_that_breaks_never_breaks_the_music(rx, caplog, error, code):
    alex = await trusted(rx)
    couchside = fakes_of(rx).players["couchside"]

    async def show():
        if error:
            raise error
        return ControlResult(False)

    couchside.show = show
    result = await cast(rx, alex, SONG)
    await settle(rx)
    assert rx.command_status(alex, result["command_id"])["detail"]["partial"]["retry"] == "show"
    assert f"the couchside screen was not opened: {code}" in caplog.text


async def test_a_screen_that_opens_too_late_says_nothing(rx):
    alex = await trusted(rx)
    couchside = fakes_of(rx).players["couchside"]
    release = asyncio.Event()

    async def show():
        await release.wait()
        return ControlResult(True)

    couchside.show = show
    result = await cast(rx, alex, SONG)
    await asyncio.sleep(0.05)
    couchside.end()
    await asyncio.sleep(0.05)
    release.set()
    await settle(rx)
    assert rx.command_status(alex, result["command_id"])["status"] == "ended"


async def test_the_screen_of_a_player_that_is_gone(rx):
    alex = await trusted(rx)
    result = await cast(rx, alex, SONG)
    await settle(rx)
    del rx.registry.players["couchside"]
    rx.command_show(alex, result["command_id"])
    await settle(rx)
    detail = rx.command_status(alex, result["command_id"])["detail"]
    assert detail["partial"]["message"] == "Music is playing, but Couchside could not be opened."


# -- guests, duplicates, logs ---------------------------------------------------------------------------


async def test_a_guest_waits_for_the_tv_before_any_app_opens(rx):
    jules, _ = await guest(rx)
    result = await cast(rx, jules, answer(rx, movie()))
    await settle(rx)
    stremio = fakes_of(rx).players["stremio"]
    assert result["status"] == "awaiting_approval" and stremio.opens == []
    rx.decide_request(rx.owner(), result["request_id"], "play_now")
    await settle(rx)
    assert rx.command_status(jules, result["command_id"])["status"] == "ready" and len(stremio.opens) == 1


async def test_links_are_logged_by_service_and_kind_and_not_without_end(rx, caplog, monkeypatch):
    monkeypatch.setattr(core_module, "RESOLVE_LOG_LINES", 2)
    alex = await trusted(rx)
    url = answer(rx, movie(), label="film page")
    with caplog.at_level(logging.INFO, logger="couchloom_receiver"):
        for _ in range(5):
            await rx.resolve(alex, {"input": {"kind": "url", "url": url}})
    lines = [r.getMessage() for r in caplog.records]
    assert sum(line.startswith("It was a film page, read in") for line in lines) == 2
    assert sum(line.startswith("More links than usual") for line in lines) == 1
    assert not any("private-path" in line for line in lines)


async def test_only_changes_of_availability_are_logged(rx, caplog):
    fakes_of(rx).players["stremio"].reachable = False
    with caplog.at_level(logging.INFO, logger="couchloom_receiver"):
        await rx.players_for("movie")
        await rx.players_for("movie")
    assert [r.getMessage() for r in caplog.records].count("Player stremio is unreachable") == 1


def test_an_older_adapter_is_understood():
    info = PlayerInfo("x", "X", True, False, ("movie",), note="Starting")
    assert info.available("movie") == Availability("unreachable", "Starting")
