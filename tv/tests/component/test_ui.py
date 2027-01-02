"""Component tests of the real app (KDE Bigscreen UI, offscreen): D-pad walks, Back, modals and
focus return, the focus ring never clipped, decision surfaces, long strings, right-to-left,
reduced motion and the 720p / 1080p / 4K pictures.

One app per test: PySide6 can abort when a process opens a second one, so CI runs every test of
this file in a process of its own (tools/ci-tests.sh)."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest
from conftest import TV, pump

SCREENS = json.loads((TV / "tests" / "screens.json").read_text(encoding="utf-8"))
KEYS = {
    "down": "Key_Down",
    "up": "Key_Up",
    "left": "Key_Left",
    "right": "Key_Right",
    "ok": "Key_Return",
    "back": "Key_Escape",
}


class Running:
    """One app instance on a fixture, with helpers to press remote keys and look at focus."""

    def __init__(self, fixture: str, screen: str | None = None, extra: list[str] | None = None) -> None:
        from couchloom_cast_tv.app import QML_DIR, build, parse_args

        argv = ["--fixture", fixture, *(["--screen", screen] if screen else []), *(extra or [])]
        _app, self.engine, self.model, self.backend = build(parse_args(argv))
        self.engine.load(str(QML_DIR / "Main.qml"))
        roots = self.engine.rootObjects()
        assert roots, "Main.qml did not load"
        self.entry = roots[0]
        assert not self.entry.property("failed"), self.entry.property("reason")
        self.window = self.entry.property("window")
        self.surface = self.entry.property("surfaceWindow")
        self.model.start()
        pump(1.2)

    # -- keys and focus --------------------------------------------------------------------------

    @property
    def target(self):
        return self.surface if self.surface is not None and self.surface.isVisible() else self.window

    def press(self, *names: str, settle: float = 0.3) -> None:
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        for name in names:
            target = self.target
            target.requestActivate()
            pump(0.05)
            QTest.keyClick(target, getattr(Qt.Key, KEYS[name]))
            pump(settle)

    def focus(self):
        return self.target.activeFocusItem()

    def focus_name(self) -> str:
        item = self.focus()
        return item.objectName() if item is not None else ""

    def find(self, name: str, window=None):
        root = (window or self.window).contentItem()
        stack = [root]
        while stack:
            item = stack.pop()
            if item.objectName() == name:
                return item
            stack.extend(item.childItems())
        return None

    def items(self, window=None):
        stack = [(window or self.target).contentItem()]
        while stack:
            item = stack.pop()
            yield item
            stack.extend(item.childItems())

    def sent(self, command: str) -> list[dict]:
        return [m for m in self.backend.sent if m.get("command") == command]

    def close(self) -> None:
        for w in (self.surface, self.window):
            if w is not None:
                w.close()
        self.engine.deleteLater()
        pump(0.1)


@pytest.fixture
def run(qapp):
    opened: list[Running] = []

    def start(fixture: str, screen: str | None = None, extra: list[str] | None = None) -> Running:
        app = Running(fixture, screen, extra)
        opened.append(app)
        return app

    yield start
    for app in opened:
        app.close()


# -- the focus ring ------------------------------------------------------------------------------------


def ring_outset(item) -> float:
    """How far the item's focus mark reaches outside it: our FocusRing, else the library's own."""
    stack = list(item.childItems())
    while stack:
        child = stack.pop()
        outset = child.property("outset")
        if isinstance(outset, (int, float)) and child.isVisible():
            return float(outset)
        stack.extend(child.childItems())
    return 0.0


def assert_ring_not_clipped(item, window) -> None:
    from PySide6.QtCore import QRectF

    outset = ring_outset(item)
    rect = item.mapRectToScene(QRectF(0, 0, item.width(), item.height()))
    rect = rect.adjusted(-outset, -outset, outset, outset)
    tolerance = 0.75
    parent = item.parentItem()
    while parent is not None:
        if parent.clip():
            box = parent.mapRectToScene(QRectF(0, 0, parent.width(), parent.height()))
            assert box.adjusted(-tolerance, -tolerance, tolerance, tolerance).contains(rect), (
                f"{item.objectName() or item.metaObject().className()} ring {rect} clipped by "
                f"{parent.objectName() or parent.metaObject().className()} {box}"
            )
        parent = parent.parentItem()
    size = window.contentItem()
    screen = QRectF(0, 0, size.width(), size.height()).adjusted(-tolerance, -tolerance, tolerance, tolerance)
    assert screen.contains(rect), f"{item.objectName()} ring {rect} leaves the screen"


WALKS = [
    ("household-owner", "T02", ["down", "right", "right", "down", "left", "up"]),
    ("household-owner", "T07", ["down", "down", "right", "up", "left"]),
    ("photos", "T09", ["down", "right", "right", "down", "left", "up", "up"]),
    ("household-owner", "T13", ["down", "down", "right", "down", "down", "left", "down"]),
    ("household-owner", "T14", ["right", "down", "down", "down"]),
    ("household-owner", "T15", ["down", "down", "right", "down", "down", "down"]),
    # every row of TV preferences, down to Automatic updates and Update now at the bottom
    ("household-owner", "T16", ["down", "down", "down", "right", *["down"] * 9, "up", "left"]),
    # every row of Browser access, down to Turn off
    ("browser-ready", "T23", [*["down"] * 5, "up", "left", "up", "down", "right"]),
    # the configuration scrolls before the focus leaves it
    ("browser-ready", "T24", ["up", "up", "down", "down", "right", "right", "left"]),
    ("browser-problem", "T25", ["right", "left", "down"]),
    ("pairing-offer", "T03", ["down", "right", "left", "up"]),
    ("guest-access", "T04", ["right", "left", "down"]),
    ("music", "T18", ["right", "right", "left"]),
    ("household-owner", "T19", ["right", "left"]),
    ("direct-player", "T06", ["down", "right", "right", "up"]),
]


@pytest.mark.parametrize("fixture, screen, keys", WALKS, ids=[w[1] for w in WALKS])
def test_dpad_walk_keeps_focus_and_the_ring_whole(run, fixture, screen, keys):
    app = run(fixture, screen)
    assert app.focus() is not None, f"{screen}: nothing has focus at the start"
    for key in keys:
        app.press(key)
        item = app.focus()
        assert item is not None and item.isVisible(), f"{screen}: focus lost after {key}"
        assert_ring_not_clipped(item, app.target)


# -- Back, layers and focus return ------------------------------------------------------------------


def test_a_plain_start_gives_home_the_keys(run):
    app = run("household-owner")
    assert app.focus_name() == "pairButton"
    app.press("right")
    assert app.focus_name() == "guestButton"


def test_a_window_without_the_keyboard_does_not_take_it_at_the_start(run):
    """A question is there from the start: it has the keys, and Home has them when it is gone."""
    app = run("guest-request")
    assert app.surface.isVisible() and app.surface.isActive()
    app.window.requestActivate()  # this window may have the keyboard for a moment: OK opens nothing
    assert pump(2, app.window.isActive)
    assert app.window.activeFocusItem() is app.window.contentItem()
    app.surface.requestActivate()
    app.press("back", settle=0.6)
    assert app.window.activeFocusItem().objectName() == "pairButton"


def test_back_pops_one_view_and_focus_returns_to_the_opener(run):
    app = run("household-owner", "T02")
    pair = app.find("pairButton")
    pair.forceActiveFocus()
    pump(0.1)
    app.press("ok", settle=0.6)
    assert app.find("pairPage") is not None or app.focus_name() != "pairButton"
    app.press("back", settle=0.6)
    assert app.focus_name() == "pairButton"


def test_back_closes_the_drawer_first_then_the_page(run):
    app = run("photos", "T09")
    options = app.find("optionsButton")
    options.forceActiveFocus()
    pump(0.1)
    app.press("ok", settle=0.6)
    drawer = app.find("slideshowOptions") or next(
        (i for i in app.items(app.window) if i.objectName() == "photoDuration"), None
    )
    assert drawer is not None
    assert app.focus_name() != "optionsButton"
    app.press("back", settle=0.6)
    assert app.focus_name() == "optionsButton"


def test_choosing_in_the_drawer_keeps_the_keys_in_the_drawer(run):
    app = run("photos", "T11")
    assert app.focus_name() == "photoDuration"
    app.press("ok", settle=0.6)
    app.press("down")
    app.press("ok", settle=0.8)
    assert app.sent("photos.options") and app.focus_name() == "photoDuration"
    app.press("down")
    assert app.focus_name() == "transition"


# -- the slideshow's crossfade ------------------------------------------------------------------------


class Slides:
    """The slideshow, with every crossfade of it counted."""

    def __init__(self, run) -> None:
        self.app = run("photos", "T10")
        self.page = self.app.find("slideshowPage")
        self.below = self.app.find("slidePhoto")
        siblings = self.below.parentItem().childItems()
        self.over = siblings[siblings.index(self.below) + 1]
        pump(1)
        self.swaps = 0
        self.halfway = False
        self.page.flipChanged.connect(self._swapped)
        self.dark = False  # a layer that can be seen had no picture
        for layer in (self.below, self.over):
            layer.opacityChanged.connect(self._look)
            layer.sourceChanged.connect(self._look)

    def _swapped(self) -> None:
        self.swaps += 1

    def _look(self) -> None:
        self.halfway = self.halfway or 0.2 < self.below.opacity() < 0.8
        seen = [layer for layer in (self.below, self.over) if layer.opacity() > 0.02]
        self.dark = self.dark or any(layer.property("source").isEmpty() for layer in seen)

    def front(self):
        return max(self.below, self.over, key=lambda layer: layer.opacity())

    def event(self, **photos) -> None:
        """What one event of the receiver does: a new snapshot, in it only what changed."""
        snap = self.app.model.snapshot
        changes = {"photos": {**snap["photos"], **photos}} if photos else {}
        self.app.model._set_snapshot({**snap, **changes, "revision": snap["revision"] + 1})

    def show(self, thumb: str) -> None:
        photos = self.app.model.snapshot["photos"]
        self.event(items=[*photos["items"][:-1], {**photos["items"][-1], "thumb": thumb}], index=8)

    def arrives(self, ref: str) -> None:
        model = self.app.model
        model._art._images[ref] = model._art.get(self.front().property("ref"))
        model._art_revision += 1
        model.artChanged.emit()


@pytest.mark.parametrize("before, after", [(0, 0), (0, 1), (1, 0), (1, 1), (2, 3)])
def test_a_photo_change_is_one_crossfade_whatever_else_is_told(run, before, after):
    slides = Slides(run)
    for index in (4, 5):
        slides.swaps, slides.halfway = 0, False
        for _ in range(before):
            slides.event()
        slides.event(index=index)
        for _ in range(after):
            slides.event()
        pump(1.2)
        photo = slides.app.model.snapshot["photos"]["items"][index]
        assert (slides.swaps, slides.halfway) == (1, True)
        assert slides.front().property("ref") == photo["thumb"] and slides.front().opacity() == 1


def test_an_event_without_another_photo_fades_nothing(run):
    slides = Slides(run)
    for change in ({}, {"playing": False}, {"playing": True}, {}):
        slides.event(**change)
        pump(0.2)
    assert slides.swaps == 0 and slides.below.opacity() in (0, 1)


def test_the_photo_stays_until_the_next_one_is_there(run):
    slides = Slides(run)
    shown = slides.front().property("ref")
    slides.show("late.jpg")
    assert not pump(0.5, lambda: slides.swaps > 0) and slides.front().property("ref") == shown
    slides.arrives("late.jpg")
    assert pump(2, lambda: slides.swaps == 1 and slides.front().property("ref") == "late.jpg")


def test_a_slow_photo_is_waited_for_and_nothing_goes_dark(run):
    slides = Slides(run)
    slides.show("late.jpg")
    assert not pump(4, lambda: slides.swaps > 0 or slides.dark)


def test_a_missing_photo_is_passed_over(run):
    """The last one stays until the receiver goes on to one that is there."""
    slides = Slides(run)
    shown = slides.front().property("ref")
    slides.show("gone.jpg")
    assert not pump(4, lambda: slides.swaps > 0) and slides.front().property("ref") == shown
    slides.event(index=0)
    pump(1.2)
    first = slides.app.model.snapshot["photos"]["items"][0]["thumb"]
    assert slides.swaps == 1 and slides.front().property("ref") == first and not slides.dark


def test_the_end_of_the_slideshow_takes_the_photo_away(run):
    slides = Slides(run)
    slides.event(items=[])
    assert pump(2, lambda: slides.swaps == 1 and slides.front().property("ref") is None)


@pytest.mark.parametrize("changes", [0, 1])
def test_nothing_is_behind_the_words_at_the_end_of_the_slideshow(run, changes):
    """Either layer can be the one at the front then, and neither shows its stand-in for a picture."""
    slides = Slides(run)
    for index in range(changes):
        slides.event(index=index)
        pump(1.2)
    slides.event(items=[])
    pump(1.2)
    assert slides.swaps == changes + 1 and slides.front() is (slides.below if changes else slides.over)
    icons = [layer.childItems()[-1] for layer in (slides.below, slides.over) if layer.opacity() > 0]
    assert [icon.property("source") for icon in icons] == [""]


def bar_is_shown(app) -> bool:
    return app.find("slideshowBar").opacity() > 0.5


@pytest.mark.parametrize("keys", [("right", "right"), ("left", "left"), ("down", "down")], ids=lambda k: k[0])
def test_the_bar_stays_while_the_remote_is_on_it(run, keys):
    """Each key starts its 6 s again, also one that has nowhere to go."""
    app = run("photos", "T10")
    for key in keys:
        pump(3.5)
        assert bar_is_shown(app)
        app.press(key)
    pump(3.5)
    assert bar_is_shown(app) and app.focus_name() != "slideshowWake"
    assert not app.sent("photos.next") and not app.sent("photos.previous")
    assert pump(4, lambda: not bar_is_shown(app)) and app.focus_name() == "slideshowWake"


def test_the_bar_stays_while_the_slideshow_is_paused(run):
    slides = Slides(run)
    app = slides.app
    slides.event(playing=False)
    app.press("right", "ok")
    assert app.sent("photos.next")
    assert not pump(7, lambda: not bar_is_shown(app))
    slides.event(playing=True)
    assert not pump(5, lambda: not bar_is_shown(app)) and pump(3, lambda: not bar_is_shown(app))


def test_a_key_brings_the_bar_back_for_good_while_paused(run):
    slides = Slides(run)
    app = slides.app
    assert pump(8, lambda: not bar_is_shown(app))
    slides.event(playing=False)
    app.press("down")
    assert app.focus_name() == "playPausePhotos" and not pump(7, lambda: not bar_is_shown(app))


@pytest.mark.parametrize("into", [0.1, 0.3])
def test_quick_changes_never_go_dark(run, into):
    """Other photos are wanted while the last fade goes on, and their pictures come a moment later."""
    slides = Slides(run)
    slides.show("one.jpg")
    slides.arrives("one.jpg")
    assert pump(3, lambda: slides.swaps == 1)
    pump(into)
    assert 0 < slides.below.opacity() < 1
    for ref in ("two.jpg", "three.jpg"):
        slides.show(ref)
        pump(0.1)
        slides.arrives(ref)
    assert pump(5, lambda: slides.front().property("ref") == "three.jpg" and slides.front().opacity() == 1)
    assert not slides.dark


def test_the_remote_reaches_every_button_of_the_slideshow(run):
    app = run("photos", "T10")
    assert app.focus_name() == "playPausePhotos"
    for key, name in [
        ("right", "nextPhoto"),
        ("right", "slideshowOptionsButton"),
        ("left", "nextPhoto"),
        ("left", "playPausePhotos"),
        ("left", "previousPhoto"),
        ("right", "playPausePhotos"),
    ]:
        app.press(key)
        assert app.focus_name() == name


@pytest.mark.parametrize("last, button", [(8, "nextPhoto"), (0, "previousPhoto")])
def test_the_end_of_the_album_leaves_the_remote_a_button(run, last, button):
    slides = Slides(run)
    app, photos = slides.app, slides.app.model.snapshot["photos"]
    slides.event(options={**photos["options"], "loop": False})
    app.find(button).forceActiveFocus()
    slides.event(index=last)
    pump(0.2)
    assert not app.find(button).isEnabled() and app.focus_name() == "playPausePhotos"
    app.press("right")
    assert app.focus_name() == ("slideshowOptionsButton" if last else "nextPhoto")


def stop(slides) -> None:
    """A phone stops the slideshow, or the receiver starts again: there are no photos any more."""
    snap = slides.app.model.snapshot
    slides.app.model._set_snapshot({**snap, "photos": None, "now_playing": None})


def within(app, name: str) -> bool:
    item = app.focus()
    while item is not None and item.objectName() != name:
        item = item.parentItem()
    return item is not None


def assert_only_back_is_there(app) -> None:
    """It has the remote and looks like it, no key does anything to the photos, and OK presses it."""
    before = len([m for m in app.backend.sent if m["command"].startswith("photos.")])
    for key in (None, "right", "left", "down", "up", "left"):
        if key:
            app.press(key)
        assert within(app, "slideshowEmpty") and app.focus().property("text") == "Back"
        assert app.focus().hasActiveFocus() and app.focus().isVisible()
    app.press("ok", settle=1)
    assert len([m for m in app.backend.sent if m["command"].startswith("photos.")]) == before
    assert within(app, "homePage")


@pytest.mark.parametrize(
    "button", ["previousPhoto", "playPausePhotos", "nextPhoto", "slideshowOptionsButton"]
)
def test_back_has_the_remote_when_the_slideshow_has_ended(run, button):
    slides = Slides(run)
    slides.app.find(button).forceActiveFocus()
    stop(slides)
    pump(0.3)
    assert_only_back_is_there(slides.app)


def test_back_has_the_remote_also_when_the_bar_was_hidden(run):
    slides = Slides(run)
    assert pump(8, lambda: slides.app.focus_name() == "slideshowWake")
    stop(slides)
    pump(0.3)
    assert_only_back_is_there(slides.app)


@pytest.mark.parametrize("opened", ["drawer", "choices", "question"])
def test_the_options_go_with_the_slideshow(run, opened):
    slides = Slides(run)
    app = slides.app
    app.press("right", "right", "ok", settle=0.6)
    assert app.focus_name() == "photoDuration"
    if opened == "choices":
        app.press("ok", settle=0.6)
    elif opened == "question":
        app.find("liveAlbum").forceActiveFocus()
        app.press("ok", settle=0.6)
        assert app.focus_name() == "keepButton"
        app.press("right")
    stop(slides)
    pump(1.2)
    assert_only_back_is_there(app)


def test_an_album_that_does_not_loop_keeps_its_last_photo(run):
    """That is not the end of the slideshow: it can be played again, until it is stopped."""
    slides = Slides(run)
    app, options = slides.app, slides.app.model.snapshot["photos"]["options"]
    assert pump(8, lambda: app.focus_name() == "slideshowWake")
    slides.event(index=8, playing=False, options={**options, "loop": False})
    pump(0.3)
    assert not app.find("slideshowEmpty").isVisible()
    app.press("ok")
    assert app.focus_name() == "playPausePhotos" and bar_is_shown(app)
    app.press("ok")
    assert app.sent("photos.play")
    stop(slides)
    pump(0.3)
    assert_only_back_is_there(app)


def test_photos_that_come_after_the_end_have_the_bar(run):
    slides = Slides(run)
    app, photos = slides.app, slides.app.model.snapshot["photos"]
    assert pump(8, lambda: app.focus_name() == "slideshowWake")
    stop(slides)
    pump(0.3)
    assert within(app, "slideshowEmpty")
    app.model._set_snapshot({**app.model.snapshot, "photos": photos})
    pump(0.3)
    assert app.focus_name() == "playPausePhotos" and bar_is_shown(app)
    assert pump(8, lambda: app.focus_name() == "slideshowWake")


def test_back_to_the_photo_on_screen_before_the_next_came(run):
    slides = Slides(run)
    was = slides.app.model.snapshot["photos"]["index"]
    slides.show("gone.jpg")
    pump(0.1)
    slides.event(index=was)
    assert not pump(0.8, lambda: slides.swaps > 0)


def test_confirm_dialog_back_keeps_things_as_they_were(run):
    app = run("household-owner", "T22")
    clear = app.find("clearHistory")
    if clear is None or not clear.isVisible():
        pytest.skip("this fixture has no history to clear")
    clear.forceActiveFocus()
    pump(0.1)
    app.press("ok", settle=0.5)
    assert app.focus_name() in ("keepButton", "confirmButton")
    app.press("back", settle=0.5)
    assert app.focus_name() == "clearHistory"
    assert not app.sent("history.clear")


# -- decision surfaces ----------------------------------------------------------------------------------


def decision(run, fixture: str):
    app = run(fixture)
    assert app.surface.isVisible(), f"{fixture}: no decision surface"
    return app


def test_incoming_cast_ok_takes_the_default_and_back_declines(run):
    app = decision(run, "guest-request")
    request = app.model.snapshot["requests"][0]
    default = {"play_now": "playNowButton", "queue": "queueButton"}.get(
        request.get("default_action"), "queueButton"
    )
    assert app.focus_name() == default
    app.press("back")
    assert app.sent("request.decide")[-1]["decision"] == "decline"
    assert app.sent("request.decide")[-1]["request_id"] == request["request_id"]


@pytest.mark.parametrize("fixture", ["guest-request", "pairing-pending", "match", "recovery", "airplay-pin"])
def test_a_question_opens_without_a_complaint(run, fixture):
    from PySide6.QtCore import qInstallMessageHandler

    said = []
    before = qInstallMessageHandler(lambda _kind, _context, text: said.append(text))
    try:
        decision(run, fixture)
    finally:
        qInstallMessageHandler(before)
    assert [text for text in said if "TypeError" in text] == []


def test_a_declined_cast_gives_the_keys_back_to_the_app(run):
    app = decision(run, "guest-request")
    assert app.surface.property("appWasActive")
    app.press("back")
    assert not app.surface.isVisible() and pump(2, app.window.isActive)


@pytest.mark.parametrize("by", ["remote", "phone"])
def test_an_allowed_cast_keeps_the_keys(run, by):
    """What opens now is in front; the app asking for them would come back over it."""
    app = decision(run, "guest-request")
    assert app.surface.property("appWasActive")
    if by == "remote":
        app.find("playNowButton", app.surface).forceActiveFocus()
        app.press("ok")
    else:
        ident = app.model.snapshot["surface"]["id"]
        answer = {"request_id": ident, "state": "opening"}
        app.model._set_snapshot(
            {**app.model.snapshot, "requests": [], "surface": None, "request_answer": answer}
        )
    assert not app.surface.isVisible()
    assert not pump(1, app.window.isActive)


def test_home_stays_when_a_cast_is_declined_over_it(run):
    """Home minimizes the app's window and leaves the question, which is an overlay."""
    app = decision(run, "guest-request")
    watch = app.engine.rootContext().contextProperty("windowWatch")
    watch.exposedChanged.emit(app.window, False)
    app.press("back")
    assert not app.surface.isVisible()
    assert not pump(1, app.window.isActive)


def test_the_app_opened_again_under_a_question_gets_the_keys_back(run):
    app = decision(run, "guest-request")
    watch = app.engine.rootContext().contextProperty("windowWatch")
    for shown in (False, True):
        watch.exposedChanged.emit(app.window, shown)
    app.press("back")
    assert not app.surface.isVisible() and pump(2, app.window.isActive)


def test_incoming_cast_play_now(run):
    app = decision(run, "guest-request")
    app.find("playNowButton", app.surface).forceActiveFocus()
    pump(0.1)
    app.press("ok")
    assert app.sent("request.decide")[-1]["decision"] == "play_now"
    assert not app.surface.isVisible()  # hidden at once, until the receiver moves on


def test_incoming_cast_says_what_play_now_does_to_what_is_on(run):
    """An earlier cast ends; a film that nobody cast only pauses."""
    app = decision(run, "guest-request")
    effect = app.find("incomingEffect", app.surface)
    assert effect.property("text") == "This will replace Alpine Light."
    app.model._set_snapshot({**app.model.snapshot, "now_playing": None})
    assert pump(2, lambda: effect.property("text") == "This will pause Alpine Light.")


def test_a_phone_that_cannot_wait_is_allowed_or_not(run):
    """AirPlay and a mirrored screen have no place in the queue; nothing happens unless allowed."""
    app = decision(run, "airplay-request")
    request = app.model.snapshot["requests"][0]
    assert app.focus_name() == "declineButton"
    assert not app.find("queueButton", app.surface).isVisible()
    assert app.find("incomingTitle", app.surface).property("text") == "Allow AirPlay?"
    assert app.find("incomingEffect", app.surface).property("text") == "This will pause Stremio TV."
    note = app.find("incomingNote", app.surface)
    assert note.isVisible() and note.property("text") == request["note"]
    allow = app.find("playNowButton", app.surface)
    assert allow.property("text") == "Allow"
    app.press("left")
    assert app.focus_name() == "playNowButton"
    app.press("ok")
    sent = app.sent("request.decide")[-1]
    assert (sent["request_id"], sent["decision"]) == (request["request_id"], "play_now")


def test_ok_on_a_phone_that_cannot_wait_declines(run):
    app = decision(run, "airplay-request")
    app.press("ok")
    assert app.sent("request.decide")[-1]["decision"] == "decline"


def test_a_request_without_a_note_shows_none(run):
    app = decision(run, "guest-request")
    assert not app.find("incomingNote", app.surface).isVisible()


def test_after_a_cast_ends_is_a_setting(run):
    app = run("household-owner", "T16")
    row = app.find("castAfter")
    assert row.property("currentIndex") == 0  # keep paused, unless somebody chose otherwise
    row.activated.emit(1)
    pump(0.2)
    sent = app.sent("settings.set")[-1]
    assert (sent["key"], sent["value"]) == ("cast.after", "resume")


def test_filling_the_screen_in_landscape_is_a_setting(run):
    app = run("household-owner", "T16")
    row = app.find("fillLandscape")
    assert row.property("text") == "Fill the screen in landscape" and row.property("checked") is True
    # as high as the other row of two lines: neither is cut or wrapped
    assert row.property("implicitHeight") == app.find("autoUpdate").property("implicitHeight")
    row.forceActiveFocus()
    pump(0.3)
    app.press("ok", settle=0.4)
    sent = app.sent("settings.set")[-1]
    assert (sent["key"], sent["value"]) == ("mirror.fill_landscape", False)


def test_filling_the_screen_shows_what_was_chosen(run):
    row = run("update-off", "T16").find("fillLandscape")
    assert row.property("checked") is False


@pytest.mark.parametrize(
    ("reason", "words"),
    [
        ("awaiting_person", "pick a source"),
        ("stopped", "choose Play now"),
        ("tv_in_use", "something else is playing"),
        ("player_unavailable", "isn’t available"),
    ],
)
def test_the_queue_says_why_it_waits(run, tmp_path, reason, words):
    from couchloom_cast_tv.fixture import load_fixture

    snapshot = load_fixture("household-owner")
    snapshot["queue"]["paused_reason"] = reason
    path = tmp_path / "paused.json"
    path.write_text(json.dumps(snapshot))
    app = run(str(path), "T07")
    label = app.find("queuePaused")
    assert label.isVisible() and words in label.property("text")
    app.press("ok", settle=0.6)  # the first item's menu
    start = next(i for i in app.items() if i.objectName() == "startQueue")
    if reason not in ("stopped", "tv_in_use"):
        assert not start.isVisible() and app.focus_name() != "startQueue"
        return
    assert app.focus_name() == "startQueue"
    app.press("ok")
    assert app.sent("queue.skip")


def test_pairing_request_back_declines(run):
    app = decision(run, "pairing-pending")
    pairing_id = app.model.snapshot["pairing"]["requests"][0]["pairing_id"]
    app.press("back")
    assert app.sent("pairing.decide")[-1] == {
        **app.sent("pairing.decide")[-1],
        "pairing_id": pairing_id,
        "allow": False,
    }


def test_pairing_request_allow(run):
    app = decision(run, "pairing-pending")
    app.find("allowButton", app.surface).forceActiveFocus()
    pump(0.1)
    app.press("ok")
    assert app.sent("pairing.decide")[-1]["allow"] is True


def test_match_ok_chooses(run):
    app = decision(run, "match")
    match = app.model.snapshot["match"]
    app.press("ok")
    chosen = app.sent("match.choose")[-1]
    assert chosen["command_id"] == match["command_id"]
    assert chosen["candidate"] in [c["index"] for c in match["candidates"]]


def test_match_back_cancels(run):
    app = decision(run, "match")
    match = app.model.snapshot["match"]
    app.press("back")
    assert app.sent("match.cancel")[-1]["command_id"] == match["command_id"]


def test_recovery_ok_takes_the_first_way_forward(run):
    app = decision(run, "recovery")
    recovery = app.model.snapshot["recovery"]
    app.press("ok")
    sent = app.sent("recovery.choose")[-1]
    assert sent["recovery_id"] == recovery["recovery_id"]
    assert sent["choice"] == recovery["problem"]["alternatives"][0]


def test_recovery_back_closes(run):
    app = decision(run, "recovery")
    app.press("back")
    assert app.sent("recovery.choose")[-1]["choice"] == "close"


# -- long strings, right-to-left, reduced motion ------------------------------------------------------


def text_items(app, window):
    for item in app.items(window):
        name = item.metaObject().className()
        if ("Text" in name or "Label" in name) and item.isVisible() and item.property("text"):
            yield item


@pytest.mark.parametrize("screen", ["T02", "T07", "T16"])
def test_long_strings_stay_on_screen(run, screen):
    from PySide6.QtCore import QRectF

    app = run("long-strings", screen)
    width = app.window.contentItem().width()
    for item in text_items(app, app.window):
        rect = item.mapRectToScene(QRectF(0, 0, item.width(), item.height()))
        if rect.width() <= 0 or item.opacity() == 0:
            continue
        assert rect.left() >= -1 and rect.right() <= width + 1, (
            f"{screen}: {item.property('text')[:40]!r} runs off screen at {rect}"
        )


def test_long_strings_on_the_incoming_cast(run):
    from PySide6.QtCore import QRectF

    app = run("long-strings-request")
    assert app.surface.isVisible()
    width = app.surface.contentItem().width()
    for item in text_items(app, app.surface):
        rect = item.mapRectToScene(QRectF(0, 0, item.width(), item.height()))
        assert rect.right() <= width + 1


def test_right_to_left_keeps_text_on_screen_and_the_dpad_working(run, qapp):
    """Right-to-left: the app's layouts mirror and nothing runs off screen. The rail stays on the
    left: KDE Bigscreen UI's ApplicationWindow places its sidebar on the left at the pinned commit."""
    from PySide6.QtCore import QRectF, Qt

    qapp.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    try:
        app = run("household-owner", "T02")
        width = app.window.contentItem().width()
        for item in text_items(app, app.window):
            rect = item.mapRectToScene(QRectF(0, 0, item.width(), item.height()))
            if rect.width() > 0 and item.opacity() > 0:
                assert rect.left() >= -1 and rect.right() <= width + 1, item.property("text")
        for key in ("down", "right", "left", "up"):
            app.press(key)
            item = app.focus()
            assert item is not None and item.isVisible()
            assert_ring_not_clipped(item, app.window)
    finally:
        qapp.setLayoutDirection(Qt.LayoutDirection.LeftToRight)


def theme_values(app) -> dict:
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlComponent

    from couchloom_cast_tv.app import QML_DIR

    component = QQmlComponent(app.engine)
    component.setData(
        f'import QtQuick\nimport "{QUrl.fromLocalFile(str(QML_DIR)).toString()}"\n'
        "QtObject { readonly property bool reduced: Theme.reducedMotion;"
        " readonly property int quick: Theme.quick }".encode(),
        QUrl.fromLocalFile(str(QML_DIR / "ThemeProbe.qml")),
    )
    probe = component.create()
    assert probe is not None, component.errorString()
    return {"reduced": probe.property("reduced"), "quick": probe.property("quick")}


def test_reduced_motion_removes_animation(run, monkeypatch):
    monkeypatch.setenv("COUCHLOOM_CAST_REDUCED_MOTION", "1")
    app = run("photos", "T10")
    values = theme_values(app)
    assert values == {"reduced": True, "quick": 0}


def test_motion_is_short_otherwise(run, monkeypatch):
    monkeypatch.delenv("COUCHLOOM_CAST_REDUCED_MOTION", raising=False)
    app = run("household-owner", "T02")
    values = theme_values(app)
    if values["reduced"]:
        pytest.skip("the system asks for reduced motion here")
    assert 0 < values["quick"] <= 200


def press_on(app, name: str, settle: float = 0.6) -> None:
    """Put the focus on a named control, then press OK on the remote."""
    item = app.find(name)
    assert item is not None, f"no {name}"
    item.forceActiveFocus()
    pump(0.1)
    assert app.focus_name() == name
    app.press("ok", settle=settle)


def test_recent_cast_ok_plays_it_again(run):
    app = run("household-owner", "T02")
    first = app.model.history[0]["history_id"]
    press_on(app, "recentCard0")
    replays = [(m["history_id"], m["action"]) for m in app.sent("history.replay")]
    assert replays == [(first, "play_now")]


def test_history_entry_offers_play_again_and_add_to_queue(run):
    app = run("household-owner", "T22")
    entry = app.model.history[0]["history_id"]
    press_on(app, "history_" + entry)
    assert app.focus_name() == "replay"  # the menu opens on Play again
    app.press("ok", settle=0.6)
    press_on(app, "history_" + entry)
    app.press("down")
    assert app.focus_name() == "replayToQueue"
    app.press("ok", settle=0.6)
    replays = [(m["history_id"], m["action"]) for m in app.sent("history.replay")]
    assert replays == [(entry, "play_now"), (entry, "queue")]
    assert app.focus_name() == "history_" + entry  # focus returns to the entry


def test_progress_lines_show_a_knob_at_the_position(run):
    app = run("household-owner", "T07")
    knob = app.find("positionKnob")
    assert knob is not None and knob.isVisible()
    bar = knob.parentItem()
    centre = knob.x() + knob.width() / 2
    assert abs(centre - bar.property("visualPosition") * bar.width()) <= 1.5


@pytest.mark.parametrize("screen, fixture", SCREENS.items(), ids=list(SCREENS))
def test_every_screen_opens(run, screen, fixture):
    """T01-T26 each open with something focused."""
    app = run(fixture, None if screen in ("T05", "T08", "T12", "T17", "T20") else screen)
    assert app.focus() is not None, f"{screen}: nothing focused"


# -- 720p, 1080p, 4K ------------------------------------------------------------------------------------


@pytest.mark.parametrize("width, height, scale", [(1280, 720, "1"), (1920, 1080, "1.5"), (3840, 2160, "3")])
def test_pictures_at_720p_1080p_and_4k(tmp_path, width, height, scale):
    screens = tmp_path / "screens.json"
    screens.write_text(
        json.dumps(
            {
                "screens": [
                    {
                        "name": "tv",
                        "x": 0,
                        "y": 0,
                        "width": width,
                        "height": height,
                        "logicalDpi": 96,
                        "dpr": 1,
                    }
                ]
            }
        )
    )
    env = dict(
        os.environ,
        QT_QPA_PLATFORM=f"offscreen:configfile={screens}",
        QT_SCALE_FACTOR=scale,
        COUCHLOOM_CAST_TEST="1",
    )
    out = tmp_path / "T02.png"
    code = subprocess.call(
        [sys.executable, str(TV / "tools" / "shoot.py"), "--one", "T02", "household-owner", str(out)],
        env=env,
        timeout=120,
    )
    assert code == 0
    from PySide6.QtGui import QImage

    image = QImage(str(out))
    assert (image.width(), image.height()) == (width, height)


# -- T16 updates: version, last check, Automatic updates and Update now ------------------------------


def update_rows(app):
    pane_rows = {name: app.find(name) for name in ("autoUpdate", "updateNow")}
    assert all(pane_rows.values()), "the update rows are missing from TV preferences"
    return pane_rows["autoUpdate"], pane_rows["updateNow"]


def focus_update_now(app):
    _, row = update_rows(app)
    row.forceActiveFocus()
    pump(0.3)
    assert app.focus_name() == "updateNow"
    return row


def test_the_update_rows_show_the_version_and_the_last_check(run):
    app = run("update-idle", "T16")
    auto, row = update_rows(app)
    assert auto.property("checked") is True and auto.property("enabled") is True
    assert row.property("text") == "Update now" and row.property("enabled") is True
    description = row.property("description")
    assert description.startswith("Version 0.1.0 · Failed: GitHub could not be reached")
    assert row.property("value") == ""


def test_the_update_rows_say_up_to_date(run):
    app = run("household-owner", "T16")
    assert "Up to date" in update_rows(app)[1].property("description")


def test_update_now_with_nothing_playing_asks_the_receiver_at_once(run):
    app = run("update-idle", "T16")
    focus_update_now(app)
    app.press("ok", settle=0.5)
    assert [m.get("force") for m in app.sent("update.request")] == [False]
    assert app.focus_name() == "updateNow"  # no question was needed


def test_update_now_while_something_plays_asks_first(run):
    app = run("household-owner", "T16")  # Alpine Light is playing
    focus_update_now(app)
    app.press("ok", settle=0.6)
    assert app.focus_name() == "keepButton" and not app.sent("update.request")
    app.press("back", settle=0.6)
    assert app.focus_name() == "updateNow" and not app.sent("update.request")
    app.press("ok", settle=0.6)
    app.press("left", settle=0.3)
    assert app.focus_name() == "confirmButton"
    app.press("ok", settle=0.6)
    assert [m.get("force") for m in app.sent("update.request")] == [True]
    assert app.focus_name() == "updateNow"


def test_a_running_update_shows_its_step_and_cannot_be_started_twice(run):
    app = run("update-running", "T16")
    row = focus_update_now(app)
    assert row.property("value") == "Downloading…" and row.property("chevron") is False
    app.press("ok", settle=0.4)
    assert not app.sent("update.request")


def test_without_an_updater_the_rows_say_so(run):
    app = run("update-unavailable", "T16")
    auto, row = update_rows(app)
    assert row.property("enabled") is False and auto.property("enabled") is False
    assert auto.property("checked") is False
    assert row.property("description") == "Version 0.1.0 · Updates are not set up on this TV"


def test_turning_automatic_updates_off_is_a_setting(run):
    app = run("update-idle", "T16")
    auto, _ = update_rows(app)
    auto.forceActiveFocus()
    pump(0.3)
    app.press("ok", settle=0.4)
    assert app.sent("settings.set")[-1] == {
        **app.sent("settings.set")[-1],
        "key": "update.auto",
        "value": False,
    }


def test_after_a_failed_update_automatic_updates_says_it_tries_again(run):
    app = run("update-idle", "T16")  # the last night's update failed
    auto, _ = update_rows(app)
    again = "Tries again at start-up, never while something plays"
    assert auto.property("description") == again
    # as high as with its usual words: no second line
    usual, _ = update_rows(run("update-off", "T16"))
    assert auto.property("implicitHeight") == usual.property("implicitHeight")


@pytest.mark.parametrize("fixture", ["household-owner", "update-off", "update-running"])
def test_an_update_is_not_said_to_be_tried_again_when_it_is_not(run, fixture):
    """It ended well, automatic updates are off, or one is running."""
    auto, _ = update_rows(run(fixture, "T16"))
    assert auto.property("description") == "Every night, never while something plays"


def test_the_last_result_is_worded_for_every_outcome(run):
    app = run("update-idle", "T16")
    pane = app.find("preferencesPane")
    from PySide6.QtCore import Q_ARG, Q_RETURN_ARG, QMetaObject

    def worded(last):
        out = QMetaObject.invokeMethod(pane, "resultText", Q_RETURN_ARG("QString"), Q_ARG("QVariant", last))
        return out

    at = "2026-12-21T03:12:40Z"
    assert worded(None) == "Not checked yet"
    assert worded({"outcome": "updated", "to": "0.2.0", "at": at}).startswith("Updated to 0.2.0 · ")
    assert worded({"outcome": "skipped", "reason": "busy", "at": at}).startswith(
        "Skipped: something was playing"
    )
    assert worded({"outcome": "skipped", "reason": "auto_off", "at": at}).startswith("Skipped: automatic")
    for reason, text in (
        ("checksum", "the download did not match its checksum"),
        ("not_started", "the updater did not start"),
        ("interrupted", "it was interrupted"),
        ("something new", "something went wrong"),
    ):
        assert f"Failed: {text}" in worded({"outcome": "failed", "reason": reason, "at": at})


def test_the_preferences_picture_with_the_update_rows(tmp_path):
    """T16 scrolled down to the update rows, rendered as the 1080p screenshots are."""
    out = tmp_path / "T16-updates.png"
    keys = ",".join(["down", "down", "down", "right", *["down"] * 9])
    screens = tmp_path / "screens.json"
    screen = {"name": "tv", "x": 0, "y": 0, "width": 1920, "height": 1080, "logicalDpi": 96, "dpr": 1}
    screens.write_text(json.dumps({"screens": [screen]}))
    env = dict(
        os.environ,
        QT_QPA_PLATFORM=f"offscreen:configfile={screens}",
        QT_SCALE_FACTOR="1.5",
        COUCHLOOM_CAST_TEST="1",
    )
    code = subprocess.call(
        [sys.executable, str(TV / "tools" / "shoot.py"), "--one", "T16", "update-idle", str(out), keys],
        env=env,
        timeout=120,
    )
    assert code == 0
    from PySide6.QtGui import QImage

    image = QImage(str(out))
    assert (image.width(), image.height()) == (1920, 1080)
    # the pane is drawn (not a blank frame): its area has more than one colour
    colours = {image.pixel(x, y) for x in range(800, 1800, 50) for y in range(400, 1000, 50)}
    assert len(colours) > 3


# -- AirPlay (T12, T13, T19 and the PIN) ----------------------------------------------------------------


def airplay_now(app, **changes) -> None:
    """The receiver reports another AirPlay state."""
    snapshot = app.model.snapshot
    airplay = {**snapshot["receiver"]["airplay"], **changes}
    app.backend.message.emit(
        {
            "type": "event",
            "event": "receiver",
            "revision": snapshot["revision"] + 1,
            "data": {"airplay": airplay},
        }
    )
    pump(0.3)


def settles_on(app, name: str) -> bool:
    """Focus ends on ``name`` once the menu has slid away and the question is open."""
    return pump(4, lambda: app.focus_name() == name)


def airplay_menu(app):
    """Open what can be done with AirPlay from its row; focus is on who may use it."""
    row = app.find("connection_airplay")
    row.forceActiveFocus()
    pump(0.2)
    app.press("ok", settle=0.6)
    assert settles_on(app, "airplayAccess")
    return row


def choose_access(app, choice: str) -> None:
    from PySide6.QtCore import Q_ARG, QMetaObject

    QMetaObject.invokeMethod(app.find("connectionsPane"), "chooseAccess", Q_ARG("QString", choice))
    pump(0.6)


def test_who_can_use_airplay_is_chosen_on_the_tv(run):
    app = run("airplay-ready", "T13")
    row = airplay_menu(app)
    assert row.property("value") == "On"
    combo = app.find("airplayAccess")
    assert combo.property("displayText") == "PIN shown on the TV" and combo.property("count") == 4
    app.press("ok", settle=0.6)  # the library's choice dialog, at the current choice
    app.press("up", settle=0.3)
    app.press("ok", settle=0.6)
    sent = app.sent("connections.configure")[-1]
    assert sent["connection"] == "airplay" and "force" not in sent
    assert sent["values"] == {"access": "anyone", "enabled": "true"}
    assert combo.property("displayText") == "PIN shown on the TV"  # until the receiver says so
    airplay_now(app, access="anyone")
    assert combo.property("displayText") == "Anyone on this network"
    choose_access(app, "anyone")
    assert len(app.sent("connections.configure")) == 1  # nothing to change
    choose_access(app, "off")
    assert app.sent("settings.set")[-1]["key"] == "airplay.enabled"
    assert app.sent("settings.set")[-1]["value"] is False
    airplay_now(app, enabled=False, reachable=False, running=False)
    assert combo.property("displayText") == "Off" and row.property("value") == "Off"


def test_an_airplay_password_is_asked_for_once_and_can_be_changed(run):
    app = run("airplay-ready", "T13")
    airplay_menu(app)
    choose_access(app, "password")
    assert settles_on(app, "dialogField")
    app.focus().setProperty("text", "sample-pass-1")
    app.press("ok", settle=0.6)
    sent = app.sent("connections.configure")[-1]
    assert sent["values"] == {"access": "password", "enabled": "true", "password": "sample-pass-1"}
    assert settles_on(app, "connection_airplay")
    airplay_now(app, access="password", password_set=True)
    airplay_menu(app)
    app.press("down", settle=0.3)
    assert settles_on(app, "airplayPassword")
    app.press("ok", settle=0.6)
    assert settles_on(app, "dialogField") and app.focus().property("text") == ""
    app.press("back", settle=0.6)
    airplay_now(app, access="pin")
    choose_access(app, "password")  # it still has one: no question
    assert app.sent("connections.configure")[-1]["values"] == {"access": "password", "enabled": "true"}


def test_changing_airplay_while_a_phone_uses_it_asks_first(run):
    app = run("airplay-ready", "T13")
    airplay_now(app, active=True)
    row = airplay_menu(app)
    assert row.property("value") == "In use"
    choose_access(app, "anyone")
    assert settles_on(app, "keepButton") and not app.sent("connections.configure")
    app.press("back", settle=0.6)
    assert settles_on(app, "connection_airplay") and not app.sent("connections.configure")
    choose_access(app, "off")
    app.press("left", settle=0.3)
    assert settles_on(app, "confirmButton")
    app.press("ok", settle=0.6)
    assert app.sent("settings.set")[-1]["force"] is True


def test_a_phone_that_connected_in_the_meantime_is_asked_about_too(run):
    app = run("airplay-ready", "T13")
    airplay_menu(app)
    choose_access(app, "anyone")
    request = app.sent("connections.configure")[-1]
    app.model.commandFinished.emit(
        request["id"], "connections.configure", False, None, {"code": "conflict", "message": "In use"}
    )
    pump(0.6)
    assert settles_on(app, "keepButton")


@pytest.mark.parametrize(
    "state, value, words",
    [
        ({"available": False, "enabled": False}, "Not installed", "uxplay package"),
        ({"reason": "starting"}, "Starting…", "is starting"),
        ({"reason": "codecs"}, "Not working", "decoders"),
        ({"reason": "password_missing"}, "Not working", "Set a password"),
        ({"reason": "access_unsupported"}, "Not working", "too old"),
        ({"reason": "port_in_use"}, "Not working", "network ports"),
        ({"reason": "no_mdns"}, "Not working", "Avahi"),
        ({"reason": "stopped"}, "Not working", "started again"),
        ({"reason": "not_visible"}, "Not working", "same network"),
        ({"reason": "not_answering"}, "Not working", "stopped answering"),
        ({"reason": "failing"}, "Not working", "AirPlay is not running"),
        ({"reason": None}, "Not reachable", "same network"),
    ],
)
def test_the_airplay_row_says_what_is_wrong(run, state, value, words):
    app = run("airplay-problem", "T13")
    airplay_now(app, **state)
    row = app.find("connection_airplay")
    assert row.property("value") == value and words in row.property("description")


HEALTH = {
    "version": "1.73.7",
    "running_since": "2026-12-20T18:40:00Z",
    "checked_at": "2026-12-20T19:00:00Z",
    "restarts": 0,
    "last_exit": None,
}


def test_the_airplay_menu_says_since_when_it_runs(run):
    app = run("airplay-ready", "T13")
    airplay_menu(app)
    header = app.find("connectionMenuHeader")
    assert header.property("subtitle") == ""  # a receiver that does not say
    airplay_now(app, health=HEALTH)
    assert header.property("subtitle").startswith("Running since ")
    assert header.property("subtitle").endswith(" · UxPlay 1.73.7")
    last = {"at": "2026-12-20T18:39:58Z", "reason": "not_answering", "status": -15}
    airplay_now(app, health={**HEALTH, "restarts": 2, "last_exit": last})
    assert " · Restarts: 2, last " in header.property("subtitle")
    earlier = {**last, "at": "2026-11-23T18:39:58Z"}  # another day, twice: the longest line still fits
    airplay_now(app, health={**HEALTH, "running_since": earlier["at"], "restarts": 27, "last_exit": earlier})
    line = header.property("subtitle")
    assert "since 23 Nov · Restarts: 27, last 23 Nov · " in line
    shown = [i for i in app.items() if i.property("text") == line and i.isVisible()]
    assert shown and not any(i.property("truncated") for i in shown)
    stopped = {**HEALTH, "running_since": None, "version": None, "restarts": 5, "last_exit": last}
    airplay_now(app, reachable=False, reason="failing", health=stopped)
    assert header.property("subtitle").startswith("Not running · Restarts: 5, last ")
    airplay_now(app, enabled=False)
    assert header.property("subtitle") == ""


def test_the_airplay_guide_says_what_it_carries_and_who_may_use_it(run):
    app = run("airplay-ready", "T19")
    said = {n: app.find(f"airplay_{n}").property("text") for n in ("mirror", "music", "video", "links")}
    assert "Screen Mirroring" in said["mirror"] and "Living Room TV" in said["mirror"]
    assert "YouTube" in said["video"] and "Netflix" in said["video"]
    assert "browser address in Settings" in said["links"]
    state, access = app.find("airplayAvailability"), app.find("airplayAccessLine")
    assert state.property("text") == "Available on this Wi-Fi network"
    for name, words in (("pin", "PIN"), ("anyone", "Anyone"), ("password", "password")):
        airplay_now(app, access=name)
        assert words in access.property("text") and access.isVisible()
    airplay_now(app, reachable=False, reason="port_in_use")
    assert "network ports" in state.property("text") and not access.isVisible()
    airplay_now(app, enabled=False, reason=None)
    assert state.property("text").startswith("AirPlay is off")


def test_the_airplay_pin_is_shown_large_and_back_puts_it_away(run):
    app = decision(run, "airplay-pin")
    assert app.focus_name() == "closePinButton"
    code = next(i for i in app.items(app.surface) if i.objectName() == "airplayPinCode")
    assert code.property("text") == "0420"
    app.press("back", settle=0.5)
    assert app.sent("airplay.close_pin")[-1]["pin_id"] == "ap-1"
    assert not app.surface.isVisible()


def test_airplay_mirroring_leaves_the_picture_alone_and_ok_brings_the_controls_back(run):
    app = decision(run, "airplay-mirror")
    view = app.find("mirrorView", app.surface)
    controls = app.find("mirrorControls", app.surface)
    # its size is never known: the picture is not covered for that
    assert not app.find("mirrorCover", app.surface).isVisible() and controls.isVisible()
    assert app.find("mirrorTitle", app.surface).property("text") == "Sample iPhone"
    assert app.focus_name() == "hideControls"
    assert not app.find("connectionDetails", app.surface).isVisible()  # nothing is measured
    view.setProperty("hideAfter", 1000)
    app.press("back", settle=1.6)  # the question stays although the time is over
    assert settles_on(app, "keepButton") and not app.sent("mirror.stop")
    app.press("back", settle=2.2)
    assert not controls.isVisible() and app.focus_name() == "mirrorKeys"
    view.setProperty("hideAfter", 30000)
    app.press("ok", settle=0.5)  # shows the controls, and nothing else
    assert controls.isVisible() and app.focus_name() == "hideControls" and not app.sent("mirror.stop")
    app.press("right")
    assert app.focus_name() == "stopMirroring"
    app.press("ok")
    assert app.sent("mirror.stop")[-1]["mirror_id"] == "airplay-1"


def test_a_video_from_an_app_is_named_as_one(run):
    app = decision(run, "airplay-mirror")
    snapshot = app.model.snapshot
    app.backend.message.emit(
        {
            "type": "event",
            "event": "mirror",
            "revision": snapshot["revision"] + 1,
            "data": {**snapshot["mirror"], "content": "video"},
        }
    )
    pump(0.3)
    assert app.find("stopMirroring", app.surface).property("text") == "Stop video"
    app.press("back", settle=0.5)
    said = [i.property("text") for i in app.items(app.surface) if i.isVisible()]
    assert "Stop the video from Sample iPhone?" in said and "Stop mirroring" not in said
    assert app.find("confirmButton", app.surface).property("text") == "Stop video"


# -- T23-T26 Browser access: the address, the proxy, the test and the iPhone's first steps ---------------


def push_browser(app, **changes) -> None:
    """The receiver's `browser` event with some of the block changed."""
    snapshot = app.model.snapshot
    app.backend.message.emit(
        {
            "type": "event",
            "event": "browser",
            "revision": snapshot["revision"] + 1,
            "data": {**snapshot["browser"], **changes},
        }
    )
    pump(0.4)


def type_text(app, text: str) -> None:
    """Replace the text of the open one-line dialog."""
    field = app.focus()
    assert app.focus_name() == "dialogField"
    field.setProperty("text", text)
    pump(0.1)


def last_setting(app) -> tuple:
    message = app.sent("settings.set")[-1]
    return message["key"], message["value"]


def test_browser_access_off_offers_only_the_address_and_the_proxy(run):
    app = run("browser-off", "T23")
    assert app.find("browserPane").property("subtitle").startswith("Off · ")
    assert app.find("browserAddress").property("value") == "Not set"
    assert app.find("proxyPlace").property("value") == "This TV"
    for name in ("proxyConfig", "browserTest", "browserPhone", "browserOff"):
        assert app.find(name).property("enabled") is False, name


@pytest.mark.parametrize(
    "fixture, subtitle, result",
    [
        ("browser-untested", "Set up", "Not tested yet"),
        ("browser-ready", "Set up", "Every step passed · "),
        ("browser-problem", "Problem · The proxy must pass on the Host header.", "Found a problem · "),
    ],
)
def test_browser_access_says_its_state_and_the_last_test(run, fixture, subtitle, result):
    app = run(fixture, "T23")
    assert app.find("browserPane").property("subtitle") == subtitle
    assert app.find("browserTest").property("description").startswith(result)


def test_the_address_is_typed_on_the_tv_and_the_receiver_checks_it(run):
    app = run("browser-off", "T23")
    press_on(app, "browserAddress")
    type_text(app, "https://cast.home.example")
    app.press("ok", settle=0.6)
    assert last_setting(app) == ("browser.origin", "https://cast.home.example")
    assert app.focus_name() == "browserAddress"


def test_the_proxy_can_run_on_another_computer(run):
    app = run("browser-off", "T23")
    press_on(app, "proxyPlace")
    assert app.focus_name() == "proxyOnTv"
    app.press("ok", settle=0.6)
    assert app.focus_name() == "proxyPlace" and not app.sent("settings.set")  # as it already was
    app.press("ok", settle=0.6)
    app.press("down")
    assert app.focus_name() == "proxyOnComputer"
    app.press("ok", settle=0.9)
    type_text(app, "192.168.1.5")
    app.press("ok", settle=0.6)
    assert last_setting(app) == ("browser.proxy_address", "192.168.1.5")
    assert app.focus_name() == "proxyPlace"


def test_the_proxy_can_come_back_to_the_tv(run):
    app = run("browser-ready", "T23")
    assert app.find("proxyPlace").property("value") == "192.168.1.5"
    press_on(app, "proxyPlace")
    assert app.focus_name() == "proxyOnComputer"
    app.press("up")
    app.press("ok", settle=0.6)
    assert last_setting(app) == ("browser.proxy_address", None)


def test_the_proxy_configuration_is_asked_for_shown_and_a_code_to_scan(run):
    app = run("browser-ready", "T23")
    press_on(app, "proxyConfig")
    assert [m["proxy"] for m in app.sent("browser.config")] == ["caddy"]
    text = app.find("browserProxyPage").property("configText")
    assert "reverse_proxy https://192.168.1.40:8773" in text
    assert app.find("proxyQr").property("text") == text  # whole, though the page cuts long lines
    press_on(app, "nginxButton")
    assert [m["proxy"] for m in app.sent("browser.config")] == ["caddy", "nginx"]
    assert app.find("nginxButton").property("primary") is True
    press_on(app, "proxyDone")
    assert app.focus_name() == "proxyConfig"


def test_the_test_starts_at_once_and_shows_every_step(run):
    app = run("browser-untested", "T23")
    press_on(app, "browserTest")
    assert len(app.sent("browser.test")) == 1
    heading = app.find("testHeading")
    assert heading.property("text") == "Not tested yet"
    push_browser(app, checking=True)
    assert heading.property("text") == "Testing…" and app.find("testBusy").isVisible()
    press_on(app, "testAgain")
    assert len(app.sent("browser.test")) == 1  # one is under way
    steps = [
        {"id": "name", "state": "pass", "reason": None, "detail": "192.168.1.5"},
        {"id": "connection", "state": "fail", "reason": "unreachable", "detail": "192.168.1.5, port 443"},
        {"id": "certificate", "state": "skipped", "reason": None, "detail": None},
    ]
    last = {
        "at": "2026-12-23T19:02:10Z",
        "origin": "https://cast.home.example",
        "ok": False,
        "reason": "unreachable",
        "steps": steps,
    }
    push_browser(app, checking=False, state="problem", reason="unreachable", last=last)
    assert heading.property("text") == "Browser access has a problem"
    assert app.find("step_name").property("reasonText") == "Passed"
    assert "Nothing answers at 192.168.1.5, port 443" in app.find("step_connection").property("reasonText")
    assert app.find("step_certificate").property("reasonText") == "Not reached"
    app.press("ok")
    assert len(app.sent("browser.test")) == 2
    push_browser(app, state="set_up", reason=None, last={**last, "ok": True, "reason": None})
    assert heading.property("text") == "Browser access works"
    app.press("back", settle=0.6)
    assert app.focus_name() == "browserTest"


def test_setting_up_an_iphone_shows_the_page_and_the_shortcut(run):
    app = run("browser-ready", "T23")
    press_on(app, "browserPhone")
    phone = app.model.snapshot["browser"]["phone"]
    assert app.find("phoneQr").property("text") == phone["setup_url"]
    assert app.find("shortcutQr").property("text") == phone["shortcut_url"]
    assert not app.find("phoneProblem").isVisible()
    push_browser(app, state="problem", reason="dns", phone={**phone, "shortcut_url": None})
    assert not app.find("shortcutQr").isVisible()
    assert "build the Shortcut once" in app.find("shortcutText").property("text")
    assert app.find("phoneProblem").isVisible()
    app.press("ok", settle=0.6)
    assert app.focus_name() == "browserPhone"


def test_turning_browser_access_off_asks_first_and_keeps_a_focus(run):
    app = run("browser-ready", "T23")
    press_on(app, "browserOff")
    assert app.focus_name() == "keepButton"
    app.press("back", settle=0.6)
    assert app.focus_name() == "browserOff" and not app.sent("browser.off")
    app.press("ok", settle=0.6)
    app.press("left")
    app.press("ok", settle=0.6)
    assert len(app.sent("browser.off")) == 1
    push_browser(app, state="off", origin=None, last=None)
    assert app.focus_name() == "browserAddress"


def test_guest_access_leads_to_browser_access(run):
    app = run("guest-no-origin", "T04")
    press_on(app, "guestSettingsButton")
    assert app.find("settingsPage").property("screenId") == "T23"
    assert app.focus_name() == "browserAddress"


def test_tv_preferences_lead_to_browser_access(run):
    app = run("browser-ready", "T16")
    press_on(app, "browserOrigin")
    assert app.find("settingsPage").property("screenId") == "T23"


def test_a_phone_may_be_allowed_to_set_up_browser_access(run):
    app = run("household-owner", "T15")
    press_on(app, "permConfigure")
    message = app.sent("devices.set_permission")[-1]
    assert (message["key"], message["value"]) == ("configure", True)


def test_every_reason_of_the_receiver_has_its_own_words(run):
    from couchloom_protocol.constants import BROWSER_REASONS, BROWSER_STEPS
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlComponent

    from couchloom_cast_tv.app import QML_DIR

    app = run("browser-problem", "T25")
    steps = json.dumps([*BROWSER_STEPS, "later"])
    component = QQmlComponent(app.engine)
    component.setData(
        f'import QtQuick\nimport "{QUrl.fromLocalFile(str(QML_DIR)).toString()}"\n'
        f"QtObject {{ property var reasons: {json.dumps([*BROWSER_REASONS, 'something_new'])}"
        ".map(r => BrowserText.reason(r, 'DETAIL'));"
        f" property var steps: {steps}.map(s => BrowserText.step(s)) }}".encode(),
        QUrl.fromLocalFile(str(QML_DIR / "BrowserTextProbe.qml")),
    )
    probe = component.create()
    assert probe is not None, component.errorString()
    reasons = probe.property("reasons").toVariant()
    assert len(set(reasons)) == len(BROWSER_REASONS) + 1  # none shares or misses its words
    assert reasons[-1] == "Something went wrong. Test again."
    steps = probe.property("steps").toVariant()
    assert len(set(steps)) == len(steps) and steps[-1] == "later"


@pytest.mark.parametrize("screen", ["T23", "T24", "T25", "T26"])
def test_browser_access_stays_on_screen_and_apart(run, screen):
    """Nothing runs off the screen and the last step stays clear of the buttons."""
    from PySide6.QtCore import QRectF

    app = run("browser-problem", screen)
    area = app.window.contentItem()
    for item in text_items(app, app.window):
        rect = item.mapRectToScene(QRectF(0, 0, item.width(), item.height()))
        if screen == "T23" and rect.top() > 190:
            continue  # the rows scroll in the panel
        assert rect.left() >= -1 and rect.right() <= area.width() + 1, item.property("text")
        assert rect.bottom() <= area.height() + 1, item.property("text")
    if screen == "T25":
        step, button = app.find("step_page"), app.find("testDone")
        assert (
            step.mapToScene(step.boundingRect().bottomLeft()).y()
            <= button.mapToScene(button.boundingRect().topLeft()).y()
        )


@pytest.mark.parametrize("screen, fixture", [("T23", "browser-ready"), ("T25", "browser-problem")])
def test_the_browser_access_pictures(tmp_path, screen, fixture):
    """Browser access and its test, rendered as the 1080p screenshots are."""
    out = tmp_path / f"{screen}.png"
    screens = tmp_path / "screens.json"
    display = {"name": "tv", "x": 0, "y": 0, "width": 1920, "height": 1080, "logicalDpi": 96, "dpr": 1}
    screens.write_text(json.dumps({"screens": [display]}))
    env = dict(
        os.environ,
        QT_QPA_PLATFORM=f"offscreen:configfile={screens}",
        QT_SCALE_FACTOR="1.5",
        COUCHLOOM_CAST_TEST="1",
    )
    code = subprocess.call(
        [sys.executable, str(TV / "tools" / "shoot.py"), "--one", screen, fixture, str(out)],
        env=env,
        timeout=120,
    )
    assert code == 0
    from PySide6.QtGui import QImage

    image = QImage(str(out))
    assert (image.width(), image.height()) == (1920, 1080)
    colours = {image.pixel(x, y) for x in range(200, 1800, 7) for y in range(330, 1000, 11)}
    assert len(colours) > 3
