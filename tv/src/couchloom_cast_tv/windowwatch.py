"""What the mirroring session needs to know and QML can't tell: whether the compositor shows a
window, and which of our windows has the keyboard.

On Wayland the home screen comes up by minimizing every application window, and the compositor
does not say "minimized": it says that the window need not be drawn any more, which Qt reports as
an expose event for a window that is not exposed. An overlay surface is not minimized and learns
nothing at all, so the mirroring session watches an application window of its own (MirrorTask.qml)
to know that the person went home.
"""

from __future__ import annotations

from PySide6.QtCore import Property, QEvent, QObject, Signal, Slot
from PySide6.QtGui import QGuiApplication, QWindow


class WindowWatch(QObject):
    exposedChanged = Signal(QObject, bool)  # the window, and whether it is on the screen now
    focusWindowChanged = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._exposed: dict[QObject, bool] = {}  # holds the windows: a wrapper made anew is another key
        QGuiApplication.instance().focusWindowChanged.connect(self.focusWindowChanged)

    @Property(QObject, notify=focusWindowChanged)
    def focusWindow(self) -> QObject | None:
        """Our window with the keyboard, or None. A window's `active` is not that: on Wayland an
        application window stays "activated" while another program's panel has the keyboard."""
        return QGuiApplication.focusWindow()

    @Slot(QObject)
    def watch(self, window: QObject) -> None:
        """Report changes for this window, and at once that it is on the screen, if it is already."""
        self._exposed[window] = window.isExposed()
        window.installEventFilter(self)
        if self._exposed[window]:
            self.exposedChanged.emit(window, True)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Expose and isinstance(watched, QWindow):
            exposed = watched.isExposed()
            if exposed != self._exposed.get(watched, False):
                self._exposed[watched] = exposed
                self.exposedChanged.emit(watched, exposed)
        return False
