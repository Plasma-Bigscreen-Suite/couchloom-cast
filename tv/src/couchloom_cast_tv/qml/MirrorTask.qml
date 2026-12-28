import QtQuick
import QtQuick.Window

// The mirroring session as an application window, clear and full screen, on Wayland. The overlay
// that holds the keys is no application window to KWin: Home, which minimizes those to show the
// home screen, would leave the overlay over it holding the keys. This window goes with the others,
// and `left` tells that the person went home. While the session is in the background it stays in the
// task list as "Screen mirroring": opened there it says `returned`, and closed there `closed`.
Window {
    id: task
    objectName: "mirrorTask"
    property bool running: false
    property bool front: true       // the session is on the screen, or should be
    property bool away: false       // `left` was said, and nothing since
    signal left()
    signal returned()
    signal closed()

    title: i18n("Screen mirroring")
    color: "transparent"
    flags: Qt.FramelessWindowHint
    visibility: Window.Hidden
    onRunningChanged: {
        away = false
        visibility = running ? Window.FullScreen : Window.Hidden
    }
    onFrontChanged: {
        if (front && running && away) {     // brought back another way: a minimized window can't raise itself
            away = false
            visibility = Window.Hidden
            visibility = Window.FullScreen
        }
    }
    onClosing: close => {
        close.accepted = false
        task.closed()
    }

    Connections {
        target: windowWatch
        function onExposedChanged(window, exposed) {
            if (window !== task)
                return
            if (exposed) {
                gone.stop()
                if (task.away) {
                    task.away = false
                    task.returned()
                }
            } else if (task.running && task.front)      // reported only of a window that was on the screen before
                gone.restart()
        }
    }
    Timer {
        // a moment, for a compositor that only reconfigures the window
        id: gone
        interval: 250
        onTriggered: {
            if (!task.running || !task.front)
                return
            task.away = true
            task.left()
        }
    }
    Component.onCompleted: windowWatch.watch(task)
}
