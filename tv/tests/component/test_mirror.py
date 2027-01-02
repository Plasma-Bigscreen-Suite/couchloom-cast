"""T12, a mirrored phone: nothing over the picture but controls that go away, every key kept for the
whole session, and no way to leave the TV locked (offscreen; the app on a fixture or a fake receiver).

What the compositor does with the windows (layers, the player's window taking the keyboard, Home)
is not visible offscreen: see "Mirroring and the remote" in docs/SCREENS.md."""

from __future__ import annotations

import json

import pytest
from conftest import PROTOCOL_FIXTURES, pump
from fake_receiver import FakeReceiver
from test_ui import Running

HIDE_AFTER = 400
CONTROLS = ("hideControls", "connectionDetails", "stopMirroring")


class Mirroring(Running):
    """The app with mirroring on the screen; the controls hide after HIDE_AFTER ms once asked to."""

    def view(self):
        return self.find("mirrorView", self.surface)

    def visible(self, name: str) -> bool:
        item = self.find(name, self.surface)
        return item is not None and item.isVisible() and item.property("opacity") > 0

    def control(self, name: str):
        return self.find(name, self.surface)

    def text(self, name: str) -> str:
        return self.find(name, self.surface).property("text")

    def quick(self) -> None:
        self.view().setProperty("hideAfter", HIDE_AFTER)

    def set_mirror(self, **changes) -> None:
        """What a `mirror` event does to the snapshot, without a receiver."""
        snap = self.model.snapshot
        self.model._set_snapshot({**snap, "mirror": {**snap["mirror"], **changes}})
        pump(0.1)

    def opaque(self) -> list[str]:
        """What is drawn over the picture now (the fixture's stand-in is the picture)."""
        drawn = []
        for name in ("mirrorCover", "mirrorControls", "mirrorCard", "standInBackdrop"):
            if self.visible(name):
                drawn.append(name)
        return drawn


@pytest.fixture
def mirroring(qapp):
    opened = []

    def start(fixture: str = "mirror-frame", extra: list[str] | None = None) -> Mirroring:
        app = Mirroring(fixture, None, extra)
        opened.append(app)
        assert app.surface.isVisible()
        return app

    yield start
    for app in opened:
        app.close()


# -- the picture ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "size, expected",
    [
        ((1080, 2400), (324, 720)),  # upright: the full height
        ((1920, 1080), (1280, 720)),  # 16:9 fills the screen
        ((2400, 1080), (1280, 576)),  # wider: the full width
        ((1080, 1080), (720, 720)),
    ],
)
def test_the_picture_is_whole_centred_and_black_around(mirroring, size, expected):
    app = mirroring()
    app.set_mirror(width=size[0], height=size[1])
    stand_in, picture = (app.find(n, app.surface) for n in ("mirrorStandIn", "mirrorStandInPicture"))
    assert stand_in.property("color").name() == "#000000"
    assert (stand_in.width(), stand_in.height()) == (app.surface.width(), app.surface.height())
    scale = app.surface.height() / 720
    assert (picture.width() / scale, picture.height() / scale) == pytest.approx(expected, abs=1)
    assert picture.x() + picture.width() / 2 == pytest.approx(app.surface.width() / 2, abs=1)
    assert picture.y() + picture.height() / 2 == pytest.approx(app.surface.height() / 2, abs=1)


def test_turning_the_phone_changes_nothing_on_the_surface(mirroring):
    app = mirroring()
    view, focus = app.view(), app.focus()
    places = [(i.objectName(), i.x(), i.y(), i.width(), i.height()) for i in map(app.control, CONTROLS)]
    hidden = []
    app.surface.visibleChanged.connect(lambda v: hidden.append(v))
    for size in ((2400, 1080), (1080, 2400), (1200, 800)):
        app.set_mirror(width=size[0], height=size[1])
        assert app.view() is view and app.focus() is focus
        assert not app.visible("mirrorCover")
    assert places == [
        (i.objectName(), i.x(), i.y(), i.width(), i.height()) for i in map(app.control, CONTROLS)
    ]
    assert hidden == [] and app.surface.isActive()


def test_nothing_stays_over_a_live_picture(mirroring):
    app = mirroring()
    app.quick()
    app.press("right")  # any key starts the wait again
    assert app.opaque() == ["mirrorControls", "mirrorCard"]
    assert pump(3, lambda: app.opaque() == [])
    assert app.surface.property("color").alpha() == 0


def test_black_until_the_first_picture_and_when_the_player_starts_over(mirroring):
    app = mirroring("mirror-connecting")
    assert app.opaque() == ["mirrorCover"]
    cover = app.find("mirrorCover", app.surface)
    assert cover.property("color").name() == "#000000"
    assert (cover.width(), cover.height()) == (app.surface.width(), app.surface.height())
    assert app.text("mirrorConnecting") == "Connecting to Alex’s Pixel…"
    app.set_mirror(state="live", width=1080, height=2400)
    pump(0.4)
    assert app.opaque() == ["mirrorControls", "mirrorCard"]  # says who and how to stop, then goes
    app.set_mirror(state="connecting")
    assert app.visible("mirrorCover")


def test_a_mirror_that_is_back_waits_for_the_phones_picture(mirroring):
    """A phone that had stopped capturing takes a few seconds. Nothing untrue is said until then."""
    app = mirroring()
    app.set_mirror(resuming=True, audio="off")
    assert app.visible("mirrorCover") and not app.visible("mirrorAudio")
    assert app.text("mirrorConnecting") == "Waiting for the screen of Alex’s Pixel…"
    app.set_mirror(audio="playing")  # the sound is there first
    assert app.text("mirrorAudio") == "Sound plays on this TV"
    app.set_mirror(resuming=False, audio="off")
    pump(0.4)
    assert app.opaque() == ["mirrorControls", "mirrorCard"]
    assert app.text("mirrorAudio") == "Sound stays on the phone"


# -- the remote ---------------------------------------------------------------------------------------------


def test_ok_shows_the_controls_and_hides_them_again(mirroring):
    app = mirroring()
    assert app.focus_name() == "hideControls"  # shown when the picture comes up
    app.press("ok")
    assert app.opaque() == [] and app.focus_name() == "mirrorKeys"
    app.press("ok")
    assert app.visible("mirrorCard") and app.focus_name() == "hideControls"
    app.press("ok", "ok", "ok")  # however often: only shown and hidden
    assert app.opaque() == []
    assert app.backend.sent == [m for m in app.backend.sent if not m["command"].startswith("mirror.")]


def test_the_dpad_moves_between_visible_controls_only(mirroring):
    app = mirroring()
    app.press("right")
    assert app.focus_name() == "connectionDetails"
    app.press("right", "right", "down", "up")  # past the end, and where nothing is
    assert app.focus_name() == "stopMirroring"
    app.press("left", "left", "ok")
    assert app.opaque() == []
    app.press("left", "right", "up", "down")
    assert app.opaque() == [] and app.focus_name() == "mirrorKeys" and app.surface.isActive()


def test_a_held_ok_does_not_flicker(mirroring):
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtGui import QKeyEvent

    app = mirroring()
    app.press("ok")
    no = Qt.KeyboardModifier.NoModifier
    for _ in range(3):
        repeat = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, no, "", True)
        QCoreApplication.sendEvent(app.surface, repeat)
    pump(0.2)
    assert app.opaque() == []


def test_volume_and_mute_are_left_to_the_tv(mirroring):
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtGui import QKeyEvent

    app = mirroring()
    for key in (Qt.Key.Key_VolumeUp, Qt.Key.Key_VolumeDown, Qt.Key.Key_VolumeMute):
        event = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
        QCoreApplication.sendEvent(app.surface, event)
        assert not event.isAccepted()


@pytest.mark.parametrize("controls", [True, False])
def test_back_asks_and_a_second_back_keeps_mirroring(mirroring, controls):
    app = mirroring()
    if not controls:
        app.press("ok")
    before = app.focus_name()
    app.press("back", settle=0.5)
    assert app.focus_name() == "keepButton" and not app.sent("mirror.stop")
    app.press("ok", settle=0.5)  # the default is to go on
    assert app.focus_name() == before
    app.press("back", "back", settle=0.5)
    assert app.focus_name() == before and not app.sent("mirror.stop") and app.surface.isVisible()


def test_the_question_is_readable(mirroring):
    """The dialog's message starts below its title."""
    app = mirroring()
    app.press("back", settle=0.5)
    title, message = (
        next(i for i in app.items() if i.property("text") == text and i.isVisible())
        for text in ("Stop mirroring Alex’s Pixel?", "The phone’s screen stops showing on this TV.")
    )
    assert (
        title.mapToScene(title.boundingRect().bottomLeft()).y()
        <= message.mapToScene(message.position() * 0).y()
    )


def test_back_then_stop_ends_the_session(mirroring):
    app = mirroring()
    app.press("back", settle=0.5)
    app.press("left", "ok")
    assert app.sent("mirror.stop")[-1]["mirror_id"] == "m-alex"
    assert not app.surface.isVisible()


def test_the_controls_wait_for_an_open_question(mirroring):
    app = mirroring()
    app.quick()
    app.press("back", settle=0.5)
    pump(HIDE_AFTER / 1000 * 2)
    assert app.visible("mirrorCard") and app.focus_name() == "keepButton"
    app.press("back")
    assert pump(3, lambda: app.opaque() == [])
    assert app.focus_name() == "mirrorKeys" and app.surface.isActive()  # hiding lets go of nothing


# -- what the controls say --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "audio, said",
    [
        ("playing", "Sound plays on this TV"),
        ("off", "Sound stays on the phone"),
        ("unavailable", "Sound isn’t available"),
        (None, ""),  # a receiver from before sound was shared
    ],
)
def test_the_sound_is_named(mirroring, audio, said):
    app = mirroring()
    app.set_mirror(audio=audio)
    assert app.text("mirrorAudio") == said and app.visible("mirrorAudio") == bool(said)
    assert app.text("mirrorTitle") == "Alex’s Pixel"


def test_a_phone_that_stopped_sending_is_named_until_it_sends_again(mirroring):
    app = mirroring()
    app.quick()
    assert pump(3, lambda: app.opaque() == [])
    app.set_mirror(stalled=True)
    pump(HIDE_AFTER / 1000 * 2)
    assert app.visible("mirrorStalled")  # stays: a still picture alone says nothing
    app.press("ok")
    assert app.opaque() == [] and app.surface.isActive()  # but can be put away
    app.press("back", settle=0.5)
    app.press("left", "ok")
    assert app.sent("mirror.stop") and not app.surface.isVisible()


def test_connection_details_only_when_asked(mirroring):
    app = mirroring()
    app.quick()
    assert not app.visible("mirrorDetails") and not app.sent("mirror.stats")
    app.press("right", "ok")
    assert app.visible("mirrorDetails") and app.sent("mirror.stats")[0]["mirror_id"] == "m-alex"
    said = {name: app.text("detail_" + name) for name in ("picture", "codec", "sound")}
    assert said == {"picture": "1080 × 2400", "codec": "H.264 (software)", "sound": "Opus, 12 ms off"}
    assert app.text("detail_presented") == "59 frames per second"
    assert app.text("detail_bitrate") == "7.8 Mbit/s" and app.text("detail_jitter") == "4 ms"
    assert app.text("detail_player") == "Keeping up" and app.text("detail_time") == "12:34"
    pump(HIDE_AFTER / 1000 * 3)
    assert app.visible("mirrorDetails")  # stays while someone reads it, and is asked for again
    assert pump(2, lambda: len(app.sent("mirror.stats")) >= 2)
    app.press("back")
    assert not app.visible("mirrorDetails") and app.focus_name() == "connectionDetails"
    asked = len(app.sent("mirror.stats"))
    assert pump(3, lambda: app.opaque() == [])
    pump(1.2)
    assert len(app.sent("mirror.stats")) == asked


@pytest.mark.parametrize(
    "stats",
    [
        {},  # an older receiver
        {"connection": None, "since": None, "video": None, "audio": None},
        {
            "connection": "connected",
            "since": 1,
            "video": {"codec": None, "width": None, "height": None, "jitter": None, "renderer": {}},
            "audio": {"state": "off", "codec": None, "drift": None},
        },
    ],
)
def test_what_is_not_measured_says_so(mirroring, stats):
    app = mirroring()
    app.backend.responses = {"mirror.stats": stats}
    app.press("right", "ok")
    names = [
        "picture",
        "codec",
        "received",
        "bitrate",
        "lost",
        "jitter",
        "stall",
        "player",
        "restarts",
        "sound",
    ]
    assert {app.text("detail_" + name) for name in names} == {"Not available"}
    assert app.text("detail_connection") == ("Connected" if stats.get("connection") else "Not available")


def test_details_with_other_values(mirroring):
    app = mirroring()
    app.backend.responses = {
        "mirror.stats": {
            "connection": "checking",
            "video": {
                "codec": "H.264",
                "decoder": "hardware",
                "renderer": {"backpressure": True, "restarts": 2},
            },
            "audio": {"state": "playing", "codec": "Opus", "drift": None},
        }
    }
    app.press("right", "ok")
    assert app.text("detail_connection") == "checking" and app.text("detail_codec") == "H.264 (hardware)"
    assert app.text("detail_player") == "Falling behind" and app.text("detail_restarts") == "2"
    assert app.text("detail_sound") == "Opus"
    app.press("ok")
    assert not app.visible("mirrorDetails") and app.visible("mirrorCard")


# -- the keys stay here, and are given back ------------------------------------------------------------------


def test_the_surface_takes_the_keys_back_from_our_own_windows(mirroring):
    app = mirroring()
    assert app.find("mirrorBlack").isVisible()  # the app's window may be the one behind the picture
    app.window.requestActivate()
    pump(0.02)
    assert pump(2, app.surface.isActive)


def test_the_player_opening_its_window_does_not_keep_the_keys(mirroring):
    from PySide6.QtGui import QWindow

    app = mirroring()
    guard = app.find("mirrorGuard", app.surface)
    player = QWindow()
    player.show()
    app.set_mirror(width=2400, height=1080)  # the player may have opened a new window for it
    player.requestActivate()
    assert pump(1, player.isActive)
    assert pump(2, app.surface.isActive)
    # later it is something the person opened (Glance, the power menu): that keeps the keys
    guard.setProperty("settleFor", 100)
    app.set_mirror(width=1080, height=2400)
    pump(0.4)
    player.requestActivate()
    assert pump(1, player.isActive)
    assert not pump(0.8, app.surface.isActive)
    player.close()


def test_a_replaced_player_window_does_not_keep_the_keys(mirroring):
    """The player's window died and another opened, which only `mirror.stats` tells."""
    from PySide6.QtGui import QWindow

    app = mirroring()
    app.find("mirrorGuard", app.surface).setProperty("settleFor", 200)
    app.set_mirror(width=2400, height=1080)
    pump(0.5)
    app.backend.responses = {"mirror.stats": {"video": {"renderer": {"restarts": 1}}}}
    player = QWindow()
    player.show()
    player.requestActivate()
    assert pump(1, player.isActive)
    assert pump(2, app.surface.isActive)
    player.requestActivate()  # nothing new in the count: not the player this time
    pump(0.6)
    assert player.isActive()
    player.close()


def test_the_receivers_count_of_player_windows_takes_the_keys_back(mirroring):
    """`mirror.window` changed: the player opened another window. Nothing is asked for then."""
    from PySide6.QtGui import QWindow

    app = mirroring()
    app.find("mirrorGuard", app.surface).setProperty("settleFor", 200)
    app.set_mirror(window=1)
    pump(0.5)
    player = QWindow()
    player.show()
    player.requestActivate()
    assert pump(1, player.isActive)
    assert not pump(0.6, app.surface.isActive)  # the same window: something the person opened
    app.set_mirror(window=2)
    assert pump(2, app.surface.isActive)
    assert not app.sent("mirror.stats")
    player.close()


def test_only_the_players_window_has_the_keys_taken_back(mirroring):
    """The receiver says whether the player's window has them, so a panel keeps them from the start on."""
    from PySide6.QtGui import QWindow

    app = mirroring()
    app.set_mirror(focused=False, window=1)
    panel = QWindow()
    panel.show()
    panel.requestActivate()  # at once, though the session has just started
    assert pump(1, panel.isActive)
    assert not pump(0.8, app.surface.isActive)
    app.set_mirror(width=2400, height=1080)  # the phone is turned: that opens no window
    assert not pump(0.8, app.surface.isActive)
    app.set_mirror(focused=True, window=2)  # and now the player's window has them
    assert pump(2, app.surface.isActive)
    assert not app.sent("mirror.stats")
    panel.close()


def test_the_player_is_asked_again_and_again_to_let_go_of_the_keys(qapp):
    probe, done = guarded(qapp, "({ window: 1, focused: true })")
    assert pump(3, lambda: probe.property("taken") > 5)  # it is no panel that somebody opened
    done()


def test_the_layer_surface_takes_the_keys_in_its_own_way(qapp):
    """KWin denies the keyboard to a window that asks for it, so SurfaceWindowLayer has `takeKeys`."""
    probe, done = guarded(qapp, "({ window: 1 })")
    assert pump(3, lambda: probe.property("taken") == 4)  # and then it is something the person opened
    pump(0.4)
    assert probe.property("taken") == 4 and probe.property("asked") == 0
    done()


def test_a_question_keeps_the_keys_from_what_opens_under_it(qapp):
    from PySide6.QtGui import QWindow

    ours = QWindow()
    ours.show()
    ours.requestActivate()
    assert pump(2, ours.isActive)
    probe, done = guarded(qapp, "null", "[windowWatch.focusWindow]")
    question = {"mirroring": False, "deciding": True, "shown": True, "mirrorId": ""}
    probe.setProperty("session", {**question, "deciding": False})
    before = probe.property("taken")
    pump(0.4)
    assert probe.property("taken") == before
    probe.setProperty("session", question)
    assert pump(2, lambda: probe.property("taken") > before + 1)
    ours.close()  # Qt may leave the focus with a window that is hidden: nobody types there
    pump(0.2)
    before = probe.property("taken")
    pump(0.5)
    assert probe.property("taken") == before
    done()


def guarded(qapp, mirror: str, own: str = "[]"):
    """MirrorGuard alone with a window that never gets the keys, and how to end it."""
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlComponent, QQmlEngine

    from couchloom_cast_tv.app import QML_DIR
    from couchloom_cast_tv.windowwatch import WindowWatch

    engine = QQmlEngine()
    watch = WindowWatch(engine)
    engine.rootContext().setContextProperty("windowWatch", watch)
    engine.rootContext().setContextProperty("cast", None)
    component = QQmlComponent(engine)
    source = """import QtQuick
        Item {
            property int taken: 0
            property int asked: 0
            function takeKeys(): void { taken += 1 }
            function requestActivate(): void { asked += 1 }
            property var session: ({ mirroring: true, shown: true, mirrorId: "m", mirror: MIRROR })
            MirrorGuard { window: parent; content: parent.session; ownWindows: OWN }
        }""".replace("MIRROR", mirror).replace("OWN", own)
    component.setData(source.encode(), QUrl.fromLocalFile(str(QML_DIR / "Probe.qml")))
    probe = component.create()
    assert probe is not None, component.errorString()

    def done() -> None:  # holds the component too: the probe goes with it
        probe.deleteLater()
        component.deleteLater()
        engine.deleteLater()

    return probe, done


def test_the_player_that_is_about_to_open_gets_the_keys_first(qapp):
    """When "Screen mirroring" was chosen, that window has the keys; the player is about to open another."""
    from PySide6.QtCore import QMetaObject, QObject
    from PySide6.QtGui import QWindow

    ours = QWindow()
    ours.show()
    ours.requestActivate()
    assert pump(2, ours.isActive)
    probe, done = guarded(qapp, "({ state: 'live', focused: false, window: 1 })", "[windowWatch.focusWindow]")
    guard = probe.findChild(QObject, "mirrorGuard")
    assert pump(2, lambda: probe.property("taken") > 0)  # our own window is no place for them
    QMetaObject.invokeMethod(guard, "letPlayerOpen")
    before = probe.property("taken")
    pump(0.6)
    assert probe.property("taken") == before
    session = {"mirroring": True, "shown": True, "mirrorId": "m"}
    probe.setProperty("session", {**session, "mirror": {"state": "live", "focused": True, "window": 1}})
    assert pump(1, lambda: probe.property("taken") > before)  # the receiver knows it now
    probe.setProperty("session", {**session, "mirror": {"state": "live", "focused": False, "window": 1}})
    QMetaObject.invokeMethod(guard, "letPlayerOpen")
    before = probe.property("taken")
    assert pump(4, lambda: probe.property("taken") > before)  # none came: not for ever
    # A receiver that doesn't say who has them: nothing is waited for
    probe.setProperty("session", {**session, "mirror": {"state": "live", "window": 1}})
    QMetaObject.invokeMethod(guard, "letPlayerOpen")
    before = probe.property("taken")
    assert pump(1, lambda: probe.property("taken") > before)
    done()
    ours.close()


def test_the_task_that_gave_way_to_a_cast_comes_back_when_it_is_chosen(qapp):
    """It belongs to the overlay, which is hidden in the same moment, and has to be minimized all the same:
    else it would get the keyboard when the film ends. Chosen again it may only be told so by the keyboard."""
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QWindow
    from PySide6.QtQml import QQmlComponent, QQmlEngine

    from couchloom_cast_tv.app import QML_DIR
    from couchloom_cast_tv.localized import Localized
    from couchloom_cast_tv.windowwatch import WindowWatch

    engine = QQmlEngine()
    localized, watch = Localized(engine), WindowWatch(engine)
    engine.rootContext().setContextObject(localized)
    engine.rootContext().setContextProperty("windowWatch", watch)
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(QML_DIR / "MirrorTask.qml")))
    overlay, film = QWindow(), QWindow()
    overlay.show()
    task = component.create()
    assert task is not None, component.errorString()
    task.setTransientParent(overlay)
    returned, chosen = [], []
    task.returned.connect(lambda: returned.append(1))
    task.chosen.connect(lambda: chosen.append(1))
    task.setProperty("running", True)
    assert pump(2, task.isExposed)
    pump(1.2)
    film.show()
    film.requestActivate()
    assert pump(2, film.isActive)

    overlay.hide()
    task.setProperty("front", False)
    assert pump(1, lambda: task.visibility() == QWindow.Visibility.Minimized)
    task.requestActivate()  # the overlay went first: the keyboard passes by here
    pump(0.2)
    film.requestActivate()
    assert pump(2, film.isActive)
    pump(1.2)
    assert returned == [] and chosen == []

    task.requestActivate()
    assert pump(2, lambda: returned == [1])
    task.setProperty("front", True)
    assert pump(1, lambda: task.visibility() == QWindow.Visibility.FullScreen)
    pump(0.4)
    assert returned == [1] and chosen == []
    task.setProperty("running", False)
    film.close()
    task.deleteLater()
    engine.deleteLater()


def test_the_task_of_a_mirror_that_waits_already_stays_out_of_the_way(qapp):
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QWindow
    from PySide6.QtQml import QQmlComponent, QQmlEngine

    from couchloom_cast_tv.app import QML_DIR
    from couchloom_cast_tv.localized import Localized
    from couchloom_cast_tv.windowwatch import WindowWatch

    engine = QQmlEngine()
    localized, watch = Localized(engine), WindowWatch(engine)
    engine.rootContext().setContextObject(localized)
    engine.rootContext().setContextProperty("windowWatch", watch)
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(QML_DIR / "MirrorTask.qml")))
    task, photos = component.create(), QWindow()
    assert task is not None, component.errorString()
    returned, opened = [], []
    task.returned.connect(lambda: returned.append(1))
    task.opened.connect(lambda: opened.append(1))
    task.setProperty("front", False)
    task.setProperty("running", True)
    assert task.visibility() == QWindow.Visibility.Minimized
    photos.show()
    photos.requestActivate()
    assert pump(2, photos.isActive)
    pump(1.3)
    assert returned == [] and opened == []
    task.requestActivate()
    assert pump(2, lambda: returned == [1])
    task.setProperty("front", True)
    assert pump(1, lambda: task.visibility() == QWindow.Visibility.FullScreen)
    task.setProperty("running", False)
    # Chosen before it has settled: that counts, a moment later
    task.setProperty("front", False)
    task.setProperty("running", True)
    task.requestActivate()
    assert pump(3, lambda: returned == [1, 1]) and opened == []
    task.setProperty("running", False)
    photos.close()
    task.deleteLater()
    engine.deleteLater()


def test_home_or_closing_the_task_leaves_mirroring(qapp):
    """MirrorTask alone: its window going off the screen, as a compositor minimizing it does."""
    from PySide6.QtCore import QMetaObject, QUrl
    from PySide6.QtGui import QWindow
    from PySide6.QtQml import QQmlComponent, QQmlEngine

    from couchloom_cast_tv.app import QML_DIR
    from couchloom_cast_tv.localized import Localized
    from couchloom_cast_tv.windowwatch import WindowWatch

    engine = QQmlEngine()
    localized, watch = Localized(engine), WindowWatch(engine)
    engine.rootContext().setContextObject(localized)
    engine.rootContext().setContextProperty("windowWatch", watch)
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(QML_DIR / "MirrorTask.qml")))
    task = component.create()
    assert task is not None, component.errorString()
    left, closed, returned, opened, chosen = [], [], [], [], []
    task.opened.connect(lambda: opened.append(1))
    task.chosen.connect(lambda: chosen.append(1))
    task.left.connect(lambda: left.append(1))
    task.closed.connect(lambda: closed.append(1))
    task.returned.connect(lambda: returned.append(1))
    assert not task.isVisible()
    task.setProperty("running", True)
    assert pump(2, task.isExposed)
    pump(1.2)
    assert left == [] and opened == [1] and chosen == []  # the keyboard it gets when it opens says nothing
    # Chosen in the task list while it is there, or so soon after Home that nobody was told: it has the
    # keyboard. The player's window was minimized with it, and did not come back.
    other = QWindow()
    other.show()
    for times in ([1], [1, 1]):
        other.requestActivate()
        assert pump(2, other.isActive)
        task.requestActivate()
        assert pump(2, lambda n=times: chosen == n)
    pump(0.4)
    assert left == [] and opened == [1]
    # Home and back faster than anybody can tell is no leaving
    task.hide()
    pump(0.05)
    task.showFullScreen()
    pump(0.6)
    assert left == [] and opened == [1]
    other.close()
    task.hide()
    assert pump(2, lambda: left == [1])
    task.setProperty("running", False)
    task.setProperty("running", True)
    assert pump(2, task.isExposed)
    task.setProperty("running", False)  # the session ended: that is not the person leaving
    pump(0.5)
    assert left == [1]
    task.setProperty("running", True)
    pump(0.2)
    task.close()  # "Screen mirroring" closed in the task list
    assert pump(1, lambda: closed == [1])
    pump(0.4)
    assert left == [1] and returned == [] and task.isVisible()

    # Home, then "Screen mirroring" opened from the task list
    task.hide()
    assert pump(2, lambda: left == [1, 1])
    task.setProperty("front", False)  # the session is in the background
    task.showFullScreen()
    assert pump(2, lambda: returned == [1])
    task.setProperty("front", True)
    pump(0.4)
    assert left == [1, 1] and task.isVisible()
    # Home, then brought back another way: a minimized window is opened anew to be in front
    task.hide()
    assert pump(2, lambda: left == [1, 1, 1])
    task.setProperty("front", False)
    pump(0.4)
    assert not task.isVisible()  # it is left where it is meanwhile
    task.setProperty("front", True)
    assert pump(2, task.isExposed)
    pump(0.4)
    assert returned == [1] and left == [1, 1, 1] and closed == [1]
    assert len(opened) == 3  # once each time the session's window opened
    # A cast takes its place: it is minimized, so that it stays in the task list, and comes back from there
    told = len(chosen)
    task.setProperty("front", False)
    assert pump(1, lambda: task.visibility() == QWindow.Visibility.Minimized)
    pump(0.4)
    assert left == [1, 1, 1] and returned == [1]
    task.hide()  # what the compositor makes of it; offscreen nothing does
    task.showFullScreen()
    assert pump(2, lambda: returned == [1, 1])
    task.setProperty("front", True)
    # The player's own window was chosen in the task list: this one opens anew with it, and says nothing
    task.hide()
    QMetaObject.invokeMethod(task, "reopen")
    assert pump(2, task.isExposed)
    pump(0.6)
    assert left == [1, 1, 1] and returned == [1, 1] and len(chosen) == told
    task.setProperty("running", False)
    assert not task.isVisible()
    QMetaObject.invokeMethod(task, "reopen")  # over meanwhile
    assert not task.isVisible()
    task.deleteLater()
    engine.deleteLater()


# -- against a receiver on a socket ------------------------------------------------------------------------


def snapshot(name: str) -> dict:
    snap = json.loads((PROTOCOL_FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    snap.pop("_comment", None)
    return snap


class Live(Mirroring):
    """The app connected to a fake receiver."""

    def __init__(self, receiver: FakeReceiver, *, surface_only: bool = False) -> None:
        from couchloom_cast_tv.app import QML_DIR, build, parse_args

        argv = ["--socket", str(receiver.path), *(["--surface", "mirror"] if surface_only else [])]
        _app, self.engine, self.model, self.backend = build(parse_args(argv))
        self.engine.load(str(QML_DIR / "Main.qml"))
        self.entry = self.engine.rootObjects()[0]
        self.window = self.entry.property("window")
        self.surface = self.entry.property("surfaceWindow")
        self.content = self.find("surfaceContent", self.surface)
        self.model.start()
        assert pump(5, lambda: self.model.connection == "online")

    def close(self) -> None:
        self.backend._retry.stop()
        self.backend._socket.abort()
        super().close()


@pytest.fixture
def receiver(qapp, tmp_path):
    fake = FakeReceiver(tmp_path / "ui.sock", snapshot("mirror"))
    yield fake
    fake.close()


@pytest.fixture
def live(receiver):
    app = Live(receiver)
    assert pump(5, app.surface.isVisible)
    yield app
    app.close()


def over(receiver, kind: str | None, ident: str = "") -> None:
    receiver.event("surface", {"surface": {"kind": kind, "id": ident} if kind else None})


def test_the_surface_goes_with_the_session(live, receiver):
    receiver.event("mirror", None)
    assert pump(2, lambda: not live.surface.isVisible())
    assert not live.find("mirrorBlack").isVisible()
    assert pump(1, live.window.isActive)  # the app had the keys before: it has them again


def test_an_ended_session_is_no_session(live, receiver):
    receiver.event("mirror", dict(receiver.snapshot["mirror"], state="ended"))
    assert pump(2, lambda: not live.surface.isVisible())


def test_a_decision_shows_over_mirroring_and_mirroring_is_back_at_once(live, receiver):
    request = {"request_id": "r-9", "media": {"title": "Sample"}, "sender": {"name": "Jo", "role": "guest"}}
    receiver.event("request", {"request_id": "r-9", "state": "pending", "request": request})
    hidden = []
    live.surface.visibleChanged.connect(lambda v: hidden.append(v))
    over(receiver, "incoming_cast", "r-9")
    assert pump(2, lambda: live.find("incomingCast", live.surface) is not None)
    pump(0.2)
    live.press("ok")
    assert receiver.commands("request.decide")
    assert live.view() is not None and hidden == [] and live.surface.isActive()


def test_stop_is_not_waited_for_and_a_refusal_brings_it_back(live, receiver):
    receiver.replies["mirror.stop"] = {"ok": False, "error": {"code": "unavailable", "message": "busy"}}
    live.press("right", "right", "ok", settle=0.05)
    assert pump(2, live.surface.isVisible)
    pump(0.3)
    receiver.replies["mirror.stop"] = {"ok": False, "error": {"code": "not_found", "message": "over"}}
    live.press("right", "right", "ok")
    pump(0.3)
    assert len(receiver.commands("mirror.stop")) == 2 and not live.surface.isVisible()


def test_a_reconnect_does_not_blink(live, receiver):
    hidden = []
    live.surface.visibleChanged.connect(lambda v: hidden.append(v))
    live.model._backend.resync()
    assert pump(3, lambda: receiver.connections >= 2 and live.model.connection == "online")
    pump(0.2)
    assert hidden == [] and live.view() is not None


def test_a_dead_receiver_lets_go_of_the_keys(live, receiver):
    live.content.setProperty("lostAfter", 300)
    receiver.close()
    assert pump(3, lambda: not live.surface.isVisible())
    # it comes back, and the phone is still there: so is mirroring
    again = FakeReceiver(receiver.path, receiver.snapshot)
    live.model.retry()
    assert pump(5, live.surface.isVisible)
    again.close()


def test_stop_works_without_the_receiver_and_is_sent_when_it_is_back(live, receiver):
    receiver.close()
    assert pump(3, lambda: live.model.connection == "offline")
    live.press("back", settle=0.5)
    live.press("left", "ok")
    assert not live.surface.isVisible()
    again = FakeReceiver(receiver.path, receiver.snapshot)
    live.model.retry()
    assert pump(5, lambda: again.commands("mirror.stop"))
    assert not live.surface.isVisible()
    again.close()


def test_a_receiver_that_measures_nothing_is_not_complained_about(live, receiver):
    receiver.replies["mirror.stats"] = {
        "ok": False,
        "error": {"code": "invalid", "message": "Unknown command"},
    }
    failures = []
    live.model.commandFinished.connect(lambda *a: failures.append(a))
    live.press("right", "ok")
    assert pump(2, lambda: receiver.commands("mirror.stats"))
    pump(0.3)
    assert live.text("detail_connection") == "Not available" and failures == []


def test_one_question_about_the_connection_at_a_time(live, receiver):
    live.model.requestMirrorStats("m-alex")
    live.model.requestMirrorStats("m-alex")
    assert pump(2, lambda: receiver.commands("mirror.stats"))
    pump(0.2)
    assert len(receiver.commands("mirror.stats")) == 1
    receiver.replies["mirror.stats"] = {"connection": "connected"}
    live.model.requestMirrorStats("m-alex")
    assert pump(2, lambda: live.model.mirrorStats == {"connection": "connected"})
    # a question the connection took with it doesn't block the next, another session starts empty
    live.model.requestMirrorStats("m-alex")
    receiver.close()
    assert pump(3, lambda: live.model.connection == "offline")
    assert not live.model.pending("mirror.stats")
    live.model.requestMirrorStats("m-other")
    assert live.model.mirrorStats == {}


def test_home_stops_without_going_back_to_the_app_before(live, receiver):
    from PySide6.QtCore import Q_ARG, QMetaObject

    QMetaObject.invokeMethod(live.content, "stopMirror", Q_ARG(bool, True))
    assert pump(2, lambda: receiver.commands("mirror.stop"))
    assert receiver.commands("mirror.stop")[0]["restore_focus"] is False
    assert not live.surface.isVisible()
    QMetaObject.invokeMethod(live.content, "stopMirror", Q_ARG(bool, True))
    pump(0.2)
    assert len(receiver.commands("mirror.stop")) == 1  # nothing left to stop


# -- in the background (the phone knows it: `background` in its mirror) ------------------------------------


def goes(live, receiver, background: bool, *, surface: bool = True) -> None:
    """What the receiver does about `mirror.show`."""
    receiver.event("mirror", {**receiver.snapshot["mirror"], "background": background})
    receiver.snapshot["mirror"] = {**receiver.snapshot["mirror"], "background": background}
    if surface:
        over(receiver, None if background else "mirror", "m-alex")


def call(live, name: str) -> None:
    from PySide6.QtCore import QMetaObject

    QMetaObject.invokeMethod(live.content, name)


def shows(receiver) -> list:
    return [(c["mirror_id"], c["shown"]) for c in receiver.commands("mirror.show")]


def off_the_app(live) -> None:
    """The home screen: the app's window is minimized as well."""
    live.window.hide()
    assert pump(2, lambda: not live.window.isVisible())


def test_home_leaves_the_mirror_and_the_app_brings_it_back(live, receiver):
    goes(live, receiver, False)
    pump(0.2)
    off_the_app(live)
    call(live, "leaveMirror")
    assert not live.surface.isVisible() and live.content.property("resting")  # at once, not when answered
    assert pump(2, lambda: shows(receiver) == [("m-alex", False)])
    goes(live, receiver, True)
    call(live, "leaveMirror")  # nothing is left to leave
    pump(0.5)
    assert not live.surface.isVisible() and not receiver.commands("mirror.stop")
    live.window.show()  # the person opens Couchloom Cast
    live.window.requestActivate()
    assert pump(3, lambda: shows(receiver)[1:] == [("m-alex", True)])
    goes(live, receiver, False)
    assert pump(2, live.surface.isVisible)
    assert live.view() is not None and pump(2, live.surface.isActive) and not live.content.property("resting")
    pump(0.6)
    assert len(shows(receiver)) == 2 and not receiver.commands("mirror.stop")
    # and again
    off_the_app(live)
    call(live, "leaveMirror")
    assert pump(2, lambda: len(shows(receiver)) == 3) and not live.surface.isVisible()
    goes(live, receiver, True)
    receiver.event("mirror", None)  # the phone ends it meanwhile
    assert pump(2, lambda: not live.content.property("resting"))


@pytest.mark.parametrize("mirror", [{}, {"background": False, "state": "connecting"}])
def test_home_ends_a_mirror_that_cannot_wait(live, receiver, mirror):
    """A phone that could not tell its person, and one whose picture has not come yet."""
    receiver.event("mirror", {**receiver.snapshot["mirror"], **mirror})
    pump(0.2)
    call(live, "leaveMirror")
    assert pump(2, lambda: receiver.commands("mirror.stop"))
    assert receiver.commands("mirror.stop")[0]["restore_focus"] is False
    assert not receiver.commands("mirror.show") and not live.surface.isVisible()


def test_a_mirror_the_receiver_cannot_put_away_ends(live, receiver):
    receiver.replies["mirror.show"] = {
        "ok": False,
        "error": {"code": "conflict", "message": "It cannot wait"},
    }
    goes(live, receiver, False)
    pump(0.2)
    call(live, "leaveMirror")
    assert pump(2, lambda: receiver.commands("mirror.stop"))
    pump(0.2)
    assert not live.surface.isVisible() and not live.content.property("resting")


def test_a_mirror_that_gave_way_to_a_cast_stays_in_the_task_list(live, receiver):
    """The receiver sent it away, not the person: it waits here all the same, and comes back from here."""
    goes(live, receiver, False)
    pump(0.2)
    off_the_app(live)
    goes(live, receiver, True)
    assert pump(2, lambda: live.content.property("resting"))
    assert live.content.property("held") and not live.content.property("mirroring")
    assert not live.surface.isVisible() and shows(receiver) == []
    call(live, "bringBack")
    assert pump(2, lambda: shows(receiver) == [("m-alex", True)])
    goes(live, receiver, False)
    assert pump(2, live.surface.isVisible) and not live.content.property("resting")


def plays(receiver, player: str, item: str = "i-photos", **more) -> None:
    now = {"item_id": item, "status": "playing", "player": {"id": player, "name": player}, "media": {}}
    receiver.snapshot["now_playing"] = now | {"sender": {}, "capabilities": []} | more
    receiver.event("now_playing", receiver.snapshot["now_playing"])


def test_photos_cast_over_a_mirror_are_not_covered_by_it(live, receiver):
    """The app's own window shows them. When it is in front, that does not mean that the mirror is wanted."""
    goes(live, receiver, False)
    pump(0.2)
    receiver.event("photos", {"items": [], "index": 0, "playing": True, "options": {}, "album": {}})
    plays(receiver, "immich_viewer")
    goes(live, receiver, True)
    assert pump(3, live.window.isActive)
    pump(0.8)
    assert shows(receiver) == [] and not live.surface.isVisible()
    off_the_app(live)  # the home screen: the photos rest
    plays(receiver, "immich_viewer", status="paused", background=True)
    live.window.show()
    live.window.requestActivate()
    assert pump(3, lambda: shows(receiver) == [("m-alex", True)])


def test_photos_open_the_apps_window(qapp, receiver):
    """Nothing else shows them, also when the app was started for a mirror, or behind something."""
    app = Live(receiver, surface_only=True)
    assert pump(5, app.surface.isVisible)
    pump(0.3)
    assert not app.window.isVisible()
    receiver.event("photos", {"items": [], "index": 0, "playing": True, "options": {}, "album": {}})
    plays(receiver, "direct", "i-film")
    pump(0.3)
    assert not app.window.isVisible()
    plays(receiver, "immich_viewer")
    assert pump(3, app.window.isVisible)
    opened = []
    app.window.visibleChanged.connect(opened.append)
    app.surface.requestActivate()
    pump(0.2)
    plays(receiver, "immich_viewer", "i-more")
    assert pump(3, lambda: opened == [False, True])
    app.close()


def rests_under_the_mirror(live, receiver, **more) -> list:
    """Photos over which the mirror was brought back, from the task list: that minimized the app's window."""
    goes(live, receiver, False)
    receiver.event("photos", {"items": [], "index": 0, "playing": True, "options": {}, "album": {}})
    rests = {"status": "paused", "background": True, "under_mirror": True}
    plays(receiver, "immich_viewer", **(rests | more))
    off_the_app(live)
    assert pump(2, lambda: not live.window.property("onScreen"))
    seen = []
    live.window.visibleChanged.connect(seen.append)
    return seen


@pytest.mark.parametrize("ends", ["phone", "remote"])
def test_photos_come_to_the_front_when_the_mirror_over_them_ends(live, receiver, ends):
    from PySide6.QtCore import Q_ARG, QMetaObject

    rests_under_the_mirror(live, receiver)
    if ends == "remote":
        QMetaObject.invokeMethod(live.content, "stopMirror", Q_ARG(bool, False))
        assert pump(2, lambda: receiver.commands("mirror.stop"))
    receiver.event("mirror", None)
    assert pump(3, lambda: live.window.isVisible() and live.window.isActive())
    # so the receiver plays them on
    assert pump(2, lambda: [w["front"] for w in receiver.commands("tv.window")][-1:] == [True])


@pytest.mark.parametrize("why", ["home ends it", "it waits", "a film", "left before"])
def test_nothing_comes_to_the_front_that_nobody_wants(live, receiver, why):
    from PySide6.QtCore import Q_ARG, QMetaObject

    seen = rests_under_the_mirror(live, receiver, under_mirror=why != "left before")
    if why == "home ends it":
        QMetaObject.invokeMethod(live.content, "stopMirror", Q_ARG(bool, True))
    elif why == "it waits":
        call(live, "leaveMirror")
        goes(live, receiver, True)
    elif why == "a film":
        plays(receiver, "direct", "i-film", under_mirror=True)
    pump(0.3)
    receiver.event("mirror", None)
    pump(0.8)
    assert seen == [] and not live.window.isVisible()


def test_an_app_started_while_a_mirror_waits_has_it_in_the_task_list(qapp, receiver):
    """The app that had it is gone, and photos were cast: the receiver starts another one for them."""
    waiting = {**receiver.snapshot["mirror"], "background": True}
    receiver.snapshot |= {"mirror": waiting, "surface": None}
    app = Live(receiver, surface_only=True)
    assert pump(3, lambda: app.content.property("resting"))
    pump(1.5)
    assert shows(receiver) == [] and not app.surface.isVisible()
    call(app, "bringBack")  # "Screen mirroring" was chosen
    assert pump(2, lambda: shows(receiver) == [("m-alex", True)])
    goes(app, receiver, False)
    assert pump(2, app.surface.isVisible)
    app.close()
    # One that the person opens may not be the only one: it brings the mirror back, or leaves it alone
    receiver.snapshot |= {"mirror": waiting, "surface": None}
    app = Live(receiver)
    pump(0.3)
    assert not app.content.property("resting")
    app.close()


def test_the_players_own_entry_in_the_task_list_shows_the_mirror(live, receiver):
    chosen = []
    live.content.playerOpened.connect(lambda: chosen.append(1))
    goes(live, receiver, False)

    def says(count: int) -> None:
        receiver.snapshot["mirror"] = {**receiver.snapshot["mirror"], "chosen": count}
        receiver.event("mirror", receiver.snapshot["mirror"])
        pump(0.2)

    says(0)
    assert chosen == []
    says(1)
    assert chosen == [1]
    goes(live, receiver, True)
    says(2)  # nobody can choose what is not there
    goes(live, receiver, False)
    pump(0.2)
    assert chosen == [1]


def test_a_mirror_closed_while_it_waits_ends(live, receiver):
    from PySide6.QtCore import Q_ARG, QMetaObject

    goes(live, receiver, False)
    pump(0.2)
    call(live, "leaveMirror")
    goes(live, receiver, True)
    pump(0.2)
    QMetaObject.invokeMethod(live.content, "stopMirror", Q_ARG(bool, True))
    assert pump(2, lambda: receiver.commands("mirror.stop")) and not live.content.property("resting")


def test_going_home_without_the_receiver_is_told_when_it_is_back(live, receiver):
    goes(live, receiver, False)
    pump(0.2)
    receiver.close()
    assert pump(3, lambda: live.model.connection == "offline")
    off_the_app(live)
    call(live, "leaveMirror")
    assert not live.surface.isVisible()
    again = FakeReceiver(receiver.path, receiver.snapshot)
    live.model.retry()
    assert pump(5, lambda: shows(again) == [("m-alex", False)])
    assert not live.surface.isVisible()
    again.close()


def test_only_the_app_that_was_opened_shows_the_mirror_again(live, receiver):
    """The launcher starts a second app beside the one that waits: one of them shows it, not both."""
    goes(live, receiver, False)
    pump(0.2)
    off_the_app(live)
    call(live, "leaveMirror")
    goes(live, receiver, True)
    pump(0.2)
    opened = Live(receiver)
    assert pump(3, lambda: shows(receiver)[-1:] == [("m-alex", True)])
    goes(live, receiver, False)
    assert pump(2, opened.surface.isVisible)
    pump(0.3)
    assert not live.surface.isVisible() and not live.content.property("resting")
    opened.close()


def test_an_app_started_for_the_mirror_stays_while_it_waits(qapp, receiver):
    from PySide6.QtCore import SIGNAL
    from PySide6.QtTest import QSignalSpy

    left = []
    app = Live(receiver, surface_only=True)
    app.engine.quit.connect(lambda: left.append(1))
    assert pump(5, app.surface.isVisible)
    goes(app, receiver, False)
    pump(0.2)
    # the mirror's own window is open as long as this is true: not even for an instant may it close
    held = QSignalSpy(app.content, SIGNAL("heldChanged()"))
    for _ in range(2):
        call(app, "leaveMirror")
        goes(app, receiver, True)
        pump(0.5)
        assert left == [] and not app.surface.isVisible()
        call(app, "bringBack")
        goes(app, receiver, False)
        assert pump(2, app.surface.isVisible)
    assert left == [] and held.count() == 0 and app.content.property("held")
    call(app, "leaveMirror")
    goes(app, receiver, True)
    pump(0.2)
    receiver.event("mirror", None)
    pump(1)
    assert left == []  # another phone may take its place
    receiver.event("mirror", dict(receiver.snapshot["mirror"], mirror_id="m-maya", background=False))
    over(receiver, "mirror", "m-maya")
    assert pump(2, app.surface.isVisible)
    pump(3.5)
    assert left == [] and app.surface.isVisible()
    receiver.event("mirror", None)
    over(receiver, None)
    assert pump(5, lambda: left == [1])
    app.close()


def test_the_players_window_is_brought_back_with_the_mirror(live, receiver):
    from PySide6.QtCore import Q_ARG, QMetaObject

    def raise_player(covered) -> None:
        QMetaObject.invokeMethod(live.content, "raisePlayer", Q_ARG("QVariant", covered))

    def asked() -> list:
        return [(c["mirror_id"], c.get("covered")) for c in receiver.commands("mirror.raise")]

    receiver.replies["mirror.raise"] = {"ok": False, "error": {"code": "conflict", "message": "It cannot"}}
    goes(live, receiver, False)
    pump(0.2)
    raise_player(0.5)  # it may not be needed: a refusal changes nothing
    assert pump(2, lambda: asked() == [("m-alex", 0.5)])
    pump(0.3)
    assert live.surface.isVisible() and not receiver.commands("mirror.stop")
    raise_player(None)  # the picture is away: a mirror that stays invisible is over
    assert pump(2, lambda: receiver.commands("mirror.stop"))
    assert receiver.commands("mirror.stop")[0]["restore_focus"] is False and len(asked()) == 2
    assert pump(2, lambda: not live.surface.isVisible())
    raise_player(None)
    pump(0.2)
    assert len(asked()) == 2


# -- nothing works for a screen nobody sees ------------------------------------------------------------------


def test_the_app_stands_still_again_after_it_was_in_the_background(live):
    """On the TV's compositor a spinner that was switched off and on with the window hidden faded without an
    end, 60 pictures a second. Offscreen it does not, so the spinners are looked at as well."""
    from PySide6.QtQuick import QQuickItem

    def spinners() -> list[bool]:
        items = live.window.findChildren(QQuickItem) + live.surface.findChildren(QQuickItem)
        return [i.property("running") for i in items if "BusyIndicator" in i.metaObject().className()]

    drawn = []
    live.window.frameSwapped.connect(lambda: drawn.append(1))
    live.window.show()
    live.model._set_snapshot({**live.model.snapshot, "mirror": None, "surface": None})
    live.window.requestActivate()
    pump(1)
    before = spinners()
    assert any(before)  # a page that is not open waits for its code
    live.window.hide()  # the home screen
    assert pump(3, lambda: not live.model.awake)
    pump(0.5)
    assert spinners() == before
    live.window.show()
    live.window.requestActivate()
    assert pump(3, lambda: live.model.awake)
    pump(1.5)  # the fades of what came back are done
    drawn.clear()
    pump(1)
    assert len(drawn) <= 3  # the clock at most


def test_the_app_rests_when_it_is_not_in_front(qapp, tmp_path):
    from PySide6.QtGui import QWindow

    fake = FakeReceiver(tmp_path / "ui.sock", snapshot("music"))
    app = Live(fake)
    model = app.model

    def windows() -> list:
        return [(c["front"], c["shown"]) for c in fake.commands("tv.window")]

    app.window.requestActivate()
    assert pump(3, lambda: windows()[-1:] == [(True, True)])
    assert model.awake and model._clock_timer.interval() == 1000 and model._ticker.isActive()
    ticks = []
    model.clockChanged.connect(lambda: ticks.append(1))
    panel = QWindow()  # another program's: the app may still be seen under it
    panel.show()
    panel.requestActivate()
    # a window of this process counts as ours for the clock, but is not the app's
    assert pump(3, lambda: windows()[-1:] == [(False, True)])
    panel.close()
    model.windowState(False, True, False, True, False)
    assert not model.awake and model._clock_timer.interval() == model._ticker.interval() == 5000
    app.window.hide()  # the home screen
    assert pump(3, lambda: windows()[-1:] == [(False, False)])
    pump(0.4)
    assert not model.awake and not model._clock_timer.isActive() and not model._ticker.isActive()
    fake.event("now_playing", dict(fake.snapshot["now_playing"], position=1.0))
    ticks.clear()
    pump(1.3)
    assert ticks == [] and not model._ticker.isActive()  # news starts nothing
    app.window.show()
    app.window.requestActivate()
    assert pump(3, lambda: windows()[-1:] == [(True, True)])
    assert ticks and model.awake and model._clock_timer.isActive() and model._ticker.isActive()
    app.close()
    fake.close()


def test_a_question_is_told_before_it_takes_the_keys_and_until_it_is_gone(qapp, tmp_path):
    """The receiver must not take its window for another program over the film."""
    asked = snapshot("guest-request")
    surface, asked["surface"] = asked["surface"], None
    fake = FakeReceiver(tmp_path / "ui.sock", asked)
    app = Live(fake)

    def asking() -> list[bool]:
        return [c["asking"] for c in fake.commands("tv.window")]

    app.window.requestActivate()
    assert pump(3, lambda: asking()[-1:] == [False])
    told = len(asking())
    fake.event("surface", {"surface": surface})
    assert pump(3, lambda: len(asking()) > told)
    assert asking()[told] is True and fake.commands("tv.window")[told]["front"] is True  # not settled yet
    assert pump(3, lambda: fake.commands("tv.window")[-1]["front"] is False) and asking()[-1] is True
    fake.event("request", {"request_id": surface["id"], "state": "queued", "request": None})
    fake.event("surface", {"surface": None})
    assert pump(3, lambda: asking()[-1:] == [False])
    assert fake.commands("tv.window")[-1]["front"] is True  # in one message: nothing in between
    assert not any(c["front"] is c["asking"] for c in fake.commands("tv.window")[told + 1 :])
    app.close()
    fake.close()


def test_a_fixture_always_moves(mirroring):
    app = mirroring()
    app.model.windowState(False, False, False, False, False)
    app.model.questionShown()
    assert app.model.awake and app.model._window is None
