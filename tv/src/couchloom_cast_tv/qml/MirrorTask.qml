import QtQuick
import QtQuick.Window

// The mirroring session as an application window, clear and full screen, on Wayland. The overlay
// that holds the keys is no application window to KWin: Home, which minimizes those to show the
// home screen, would leave the overlay over it holding the keys. This window goes with the others,
// and `left` tells that the person went home, or closed "Screen mirroring" in the task list.
Window {
    id: task
    objectName: "mirrorTask"
    property bool running: false
    signal left()

    title: i18n("Screen mirroring")
    color: "transparent"
    flags: Qt.FramelessWindowHint
    visibility: running ? Window.FullScreen : Window.Hidden
    onClosing: close => {
        close.accepted = false
        task.left()
    }

    Connections {
        target: windowWatch
        function onExposedChanged(window, exposed) {
            if (window !== task)
                return
            if (exposed)
                gone.stop()
            else if (task.running)      // reported only of a window that was on the screen before
                gone.restart()
        }
    }
    Timer {
        // a moment, for a compositor that only reconfigures the window
        id: gone
        interval: 250
        onTriggered: if (task.running) task.left()
    }
    Component.onCompleted: windowWatch.watch(task)
}
