"""WindowWatch on hand-made events: only a change of a window's exposure counts."""

from __future__ import annotations

from PySide6.QtCore import QEvent
from PySide6.QtGui import QExposeEvent, QRegion, QWindow

from couchloom_cast_tv.windowwatch import WindowWatch


class Window(QWindow):
    exposed = False

    def isExposed(self) -> bool:
        return self.exposed


def test_only_changes_are_reported(qapp):
    watch, window, seen = WindowWatch(), Window(), []
    watch.exposedChanged.connect(lambda w, exposed: seen.append((w is window, exposed)))
    watch.watch(window)
    expose = QExposeEvent(QRegion())
    assert watch.eventFilter(window, expose) is False and seen == []
    window.exposed = True
    watch.eventFilter(window, expose)
    watch.eventFilter(window, expose)
    window.exposed = False
    watch.eventFilter(window, QEvent(QEvent.Type.FocusOut))
    assert seen == [(True, True)]
    watch.eventFilter(window, expose)
    assert seen == [(True, True), (True, False)]


def test_a_window_only_qml_holds_is_remembered(qapp):
    """Python's wrapper of a QML window may be thrown away and made anew between two events."""
    import gc

    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlApplicationEngine

    watch, seen = WindowWatch(), []
    watch.exposedChanged.connect(lambda _window, exposed: seen.append(exposed))
    engine = QQmlApplicationEngine()
    engine.rootContext().setContextProperty("windowWatch", watch)
    engine.loadData(
        b"""
import QtQuick
QtObject {
    id: root
    property bool on: false
    property Window window: Window { width: 100; height: 100; visible: root.on }
    Component.onCompleted: windowWatch.watch(window)
}""",
        QUrl("file:///watched.qml"),
    )
    root = engine.rootObjects()[0]
    for shown in (True, False) * 3:
        root.setProperty("on", shown)
        for _ in range(20):
            qapp.processEvents()
        gc.collect()
    assert seen == [True, False] * 3
    engine.deleteLater()


def test_a_window_that_is_on_the_screen_already_says_so_and_can_leave_it(qapp):
    """Also when a second one asks to watch it."""
    watch, window, seen = WindowWatch(), Window(), []
    watch.exposedChanged.connect(lambda _window, exposed: seen.append(exposed))
    window.exposed = True
    watch.watch(window)
    watch.watch(window)
    assert set(seen) == {True}
    window.exposed = False
    watch.eventFilter(window, QExposeEvent(QRegion()))
    assert seen[-1] is False and seen.count(False) == 1
