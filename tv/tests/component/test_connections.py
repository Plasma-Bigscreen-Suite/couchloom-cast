"""T13 Connections, T14's music row and T18 when Couchside's screen did not open: what the menus
offer for each service in each state, that it is true, what they send and where the focus goes."""

from __future__ import annotations

import copy

import pytest
from conftest import pump
from test_ui import Running

HINT = "couchloom-cast-connect immich"


class Pane(Running):
    """Settings, Connections, with the services as the receiver would list them."""

    def __init__(self, screen: str = "T13", fixture: str = "household-owner", **changes) -> None:
        super().__init__(fixture, screen)
        self.backend.responses = copy.deepcopy(self.backend.responses)
        self.change(**changes)

    def service(self, sid: str) -> dict:
        return next(c for c in self.backend.responses["connections.list"] if c["id"] == sid)

    def change(self, **changes) -> None:
        for sid, values in changes.items():
            self.service(sid).update(values)
        if changes:
            self.reload()

    def set_field(self, sid: str, key: str, **values) -> None:
        next(f for f in self.service(sid)["fields"]["fields"] if f["key"] == key).update(values)
        self.reload()

    def reload(self) -> None:
        from PySide6.QtCore import QMetaObject

        QMetaObject.invokeMethod(self.find("connectionsPane"), "load")
        pump(0.2)

    def open(self, sid: str) -> None:
        row = self.find("connection_" + sid)
        row.forceActiveFocus()
        pump(0.05)
        self.press("ok", settle=0.6)

    def item(self, name: str):
        return next((i for i in self.items(self.window) if i.objectName() == name), None)

    def shown(self, name: str) -> bool:
        item = self.item(name)
        return item is not None and item.isVisible()

    def texts(self) -> str:
        return "\n".join(
            str(i.property("text")) for i in self.items(self.window) if i.isVisible() and i.property("text")
        )

    def menu(self) -> list[str]:
        names = (
            "testConnection",
            "musicSpeaker",
            "couchsideSignIn",
            "shareWithHomeAssistant",
            "setupHint",
            "disconnect",
            "airplayAccess",
        )
        return [n for n in names if self.shown(n)]

    def toast(self) -> str:
        return self.texts()


@pytest.fixture
def pane(qapp):
    opened: list[Pane] = []

    def start(*args, **changes) -> Pane:
        opened.append(Pane(*args, **changes))
        return opened[-1]

    yield start
    for app in opened:
        app.close()


OFF = {"state": "not_configured", "detail": None}


@pytest.mark.parametrize(
    "service, change, rows, focus",
    [
        (
            "music_assistant",
            {},
            ["testConnection", "musicSpeaker", "couchsideSignIn", "disconnect"],
            "testConnection",
        ),
        ("music_assistant", OFF, ["couchsideSignIn"], "couchsideSignIn"),
        ("immich", {}, ["testConnection", "setupHint", "disconnect"], "testConnection"),
        ("immich", OFF, ["setupHint"], "closeConnectionMenu"),
        (
            "home_assistant",
            {},
            ["testConnection", "shareWithHomeAssistant", "disconnect"],
            "testConnection",
        ),
        ("home_assistant", {"state": "off"}, ["shareWithHomeAssistant"], "shareWithHomeAssistant"),
        ("home_assistant", {"fields": {}}, ["testConnection", "disconnect"], "testConnection"),
    ],
)
def test_the_menu_offers_what_is_true_for_the_service(pane, service, change, rows, focus):
    app = pane(**{service: change})
    app.open(service)
    assert app.menu() == rows
    assert app.focus_name() == focus and app.focus().isVisible()
    assert "phone" not in "\n".join(
        line for line in app.texts().splitlines() if "Connections" in line or "Set up" in line
    )
    assert (HINT in app.texts()) == (service == "immich")
    app.press("back", settle=0.6)
    assert app.focus_name() == "connection_" + service


def test_the_airplay_menu_starts_on_who_may_use_it_and_keeps_the_keys(pane):
    """After a choice from the list the D-pad stays in the drawer, not on the page under it."""
    app = pane("T13", "airplay-ready")
    app.open("airplay")
    assert app.menu() == ["airplayAccess"] and app.focus_name() == "airplayAccess"
    for leave in (("up", "ok"), ("back",)):  # chosen, and thought better of
        app.press("ok", settle=0.6)
        assert app.focus_name() != "airplayAccess"  # the list has the keys
        for key in leave:
            app.press(key, settle=0.6)
        assert app.focus_name() == "airplayAccess"
    app.press("down", settle=0.3)
    assert app.focus_name() == "airplayGuide"
    app.press("back", settle=0.6)
    assert app.focus_name() == "connection_airplay"


def test_couchsides_sign_in_connects_music_assistant_without_typing(pane):
    app = pane(music_assistant=OFF)
    app.open("music_assistant")
    assert "Not set up" in app.texts()
    app.service("music_assistant").update(state="connected", detail="Speaker: Living Room TV")
    app.press("ok", settle=0.6)
    sent = app.sent("connections.import")
    assert [{k: v for k, v in m.items() if k != "id"} for m in sent] == [
        {"command": "connections.import", "connection": "music_assistant", "source": "couchside"}
    ]
    assert "Music Assistant works." in app.toast()
    assert app.item("connection_music_assistant").property("value") == "Connected"
    assert app.focus_name() == "connection_music_assistant"  # also after the list came again


def test_a_sign_in_that_does_not_work_says_why(pane):
    app = pane(music_assistant=OFF)
    app.backend.responses["connections.import"] = {
        "id": "music_assistant",
        "name": "Music Assistant",
        "state": "error",
        "detail": "Music Assistant cannot be reached",
    }
    app.open("music_assistant")
    app.press("ok", settle=0.6)
    assert "Music Assistant cannot be reached" in app.toast()
    assert app.item("connection_music_assistant").property("value") == "Set up"


def test_the_token_is_never_on_screen(pane):
    app = pane()
    app.set_field("music_assistant", "token", value="tok-should-never-be-here")
    app.open("music_assistant")
    assert "tok-should" not in app.texts()


def test_the_speaker_is_picked_from_the_ones_music_assistant_knows(pane):
    app = pane()
    app.open("music_assistant")
    speaker = app.item("musicSpeaker")
    assert [s["name"] for s in speaker.property("model").toVariant()] == [
        "This TV’s own speaker",
        "Living Room TV",
        "Kitchen",
        "Bedroom",
    ]
    assert speaker.property("displayText") == "Living Room TV"
    app.press("down")
    assert app.focus_name() == "musicSpeaker"
    # the library's choice dialog: the next one down is the kitchen
    app.press("ok", settle=0.6)
    app.press("down")
    next(f for f in app.service("music_assistant")["fields"]["fields"] if f["key"] == "player_id")[
        "value"
    ] = "kitchen"
    app.press("ok", settle=0.8)
    assert [m["values"] for m in app.sent("connections.configure")] == [{"player_id": "kitchen"}]
    assert app.item("musicSpeaker").property("displayText") == "Kitchen"
    assert app.focus_name() == "musicSpeaker"  # the menu is still there and has the keys
    app.press("back", settle=0.6)
    assert app.focus_name() == "connection_music_assistant"


def test_the_tvs_own_speaker_is_the_default_and_a_lost_one_is_said(pane):
    app = pane()
    app.set_field("music_assistant", "player_id", value=None)
    app.open("music_assistant")
    assert app.item("musicSpeaker").property("displayText") == "This TV’s own speaker"
    app.set_field("music_assistant", "player_id", value="garage")  # the open menu follows the list
    assert app.item("musicSpeaker").property("displayText") == "Not in Music Assistant"


def test_a_speaker_that_is_refused_goes_back_to_the_old_one(pane):
    app = pane()
    app.backend.responses["connections.configure"] = {
        "id": "music_assistant",
        "name": "Music Assistant",
        "state": "error",
        "detail": "Connected, but this room's speaker is not in Music Assistant",
    }
    app.open("music_assistant")
    app.press("down")
    app.press("ok", settle=0.6)
    app.press("down")
    app.press("ok", settle=0.8)
    assert "speaker is not in Music Assistant" in app.toast()
    assert app.item("musicSpeaker").property("displayText") == "Living Room TV"


def test_home_assistant_is_shared_and_unshared_here(pane):
    app = pane()
    app.open("home_assistant")
    app.press("down")
    assert app.focus_name() == "shareWithHomeAssistant" and app.focus().property("checked")
    app.press("ok")
    assert [m["values"] for m in app.sent("connections.configure")] == [{"enabled": "false"}]


@pytest.mark.parametrize(
    "service, words",
    [
        ("music_assistant", "Couchside’s sign-in again"),
        ("immich", "in a terminal"),
        ("home_assistant", "share it again here"),
    ],
)
def test_the_question_before_disconnecting_says_how_to_connect_again(pane, service, words):
    app = pane()
    app.open(service)
    app.press(*["down"] * (app.menu().index("disconnect") - ("setupHint" in app.menu())))
    assert app.focus_name() == "disconnect"
    app.press("ok", settle=0.8)
    assert words in app.texts() and "phone" not in app.texts().split("Disconnect ")[-1]


def test_a_row_says_checking_until_the_receiver_answers(pane):
    app = pane()
    app.backend.send = lambda payload: (app.backend.sent.append(payload), True)[1]  # no answer yet
    app.open("immich")
    app.press("ok", settle=0.6)
    row = app.item("connection_immich")
    assert row.property("value") == "Checking…"
    error = {"code": "unavailable", "message": "Not now"}
    app.backend.message.emit({"id": app.sent("connections.test")[0]["id"], "ok": False, "error": error})
    pump(0.2)
    assert row.property("value") == "Connected" and "Not now" in app.toast()
    # nothing waits for an answer that went with the connection, or for one that was never asked
    app.open("immich")
    app.press("ok", settle=0.6)
    assert row.property("value") == "Checking…"
    app.backend.stateChanged.emit("offline")
    pump(0.1)
    assert row.property("value") == "Connected"
    app.backend.send = lambda payload: False
    app.open("immich")
    app.press("ok", settle=0.6)
    assert row.property("value") == "Connected"


def test_music_searches_go_where_music_goes(pane):
    app = pane("T14")
    app.find("players_music").forceActiveFocus()
    pump(0.1)
    app.press("ok", settle=0.6)
    app.press("ok", settle=0.6)
    sent = [m["type"] for m in app.sent("players.set_default")]
    assert sent == ["music_track", "music_album", "music_playlist", "music_search"]


# -- T18: the music plays, Couchside's screen did not open -----------------------------------------------

PARTIAL = "Music is playing, but Couchside could not be opened."


def test_a_couchside_that_did_not_open_is_said_and_opened_again(pane):
    app = pane("T18", "music")
    command = app.model.snapshot["now_playing"]["command_id"]
    assert [m["command_id"] for m in app.sent("commands.get")] == [command]
    line = app.item("playingIn")
    assert line.property("text") == "Playing in Couchside"

    def told(detail, command_id=command):
        data = {"command_id": command_id, "status": "playing", "detail": detail}
        app.backend.message.emit(
            {
                "type": "event",
                "event": "command",
                "revision": app.model.snapshot["revision"] + 1,
                "data": data,
            }
        )
        pump(0.1)

    partial = {"code": "ui_not_opened", "message": PARTIAL, "retry": "show"}
    told({"code": "playing", "message": PARTIAL, "partial": partial}, "another-cast")
    assert line.property("text") == "Playing in Couchside"
    told({"code": "playing", "message": PARTIAL, "partial": partial})
    assert line.property("text") == PARTIAL
    assert app.focus_name() == "openCouchside"
    app.press("ok")
    assert [m["command_id"] for m in app.sent("commands.show")] == [command]
    assert app.model.launched == []  # the receiver opens it, and tells how that went
    told({"code": "playing", "message": "Playing in Couchside", "shown": "now_playing"})
    assert line.property("text") == "Playing in Couchside"
    app.press("ok")
    assert app.model.launched == ["io.github.shreyasajj.Couchside"] and len(app.sent("commands.show")) == 1


def test_the_list_is_asked_for_when_it_is_looked_at_and_again_on_a_new_connection(pane):
    app = pane("T02")
    assert app.sent("connections.list") == []
    from PySide6.QtCore import Q_ARG, QMetaObject

    assert QMetaObject.invokeMethod(app.window, "showScreen", Q_ARG("QString", "T13"))
    pump(0.3)
    assert len(app.sent("connections.list")) == 1 and app.item("connection_immich").isVisible()
    app.backend.stateChanged.emit("offline")
    app.backend.stateChanged.emit("online")
    pump(0.2)
    assert len(app.sent("connections.list")) == 2
