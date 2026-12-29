import QtQuick
import QtQuick.Window

// The mirroring session as an application window, clear and full screen, on Wayland. The overlay
// that holds the keys is no application window to KWin: Home, which minimizes those to show the
// home screen, would leave the overlay over it holding the keys. This window goes with the others,
// and `left` tells that the person went home. While the session is in the background it stays in the
// task list as "Screen mirroring": opened there it says `returned`, and closed there `closed`.
//
// The player's window under it goes with Home as well, and only the player can open it again. This
// window coming back does not bring that one along, and a program is not told that it was minimized at
// all when it is back before the animation of that has ended. But a window that is chosen gets the
// keyboard, and this one, which never keeps it, gets it at no other time. So `chosen` tells that it was
// opened from the task list while the session is shown; and `opened` that it is on the screen for the
// first time, as Home before that is not noticed.
Window {
    id: task
    objectName: "mirrorTask"
    property bool running: false
    property bool front: true       // the session is on the screen, or should be
    property bool away: false       // `left` was said, and nothing since
    property bool seen: false       // `opened` was said
    signal left()
    signal returned()
    signal closed()
    signal opened()
    signal chosen()

    property bool fresh: false      // just opened or put away: the keyboard it gets now says nothing
    readonly property bool focused: windowWatch.focusWindow === task
    onFocusedChanged: {
        if (!focused)
            return
        if (fresh)
            fresh = false
        else if (running && away)
            comeBack()
        else if (running && front)
            chosen()
    }
    function settle(): void {
        fresh = true
        settling.restart()
    }
    function open(): void {
        settle()
        visibility = Window.FullScreen
    }
    // The mirror waits already, and the app that had it is gone: in the task list, out of the way.
    property bool arriving: false   // so it is on its way there: being on the screen says nothing yet
    function arrive(): void {
        away = arriving = true
        settle()
        showMinimized()
    }
    function comeBack(): void {
        away = false
        returned()
    }
    // In front, though it is minimized: a window can't raise itself, but a new one opens there.
    function reopen(): void {
        if (!running)
            return
        away = arriving = false
        visibility = Window.Hidden
        open()
    }
    Timer {
        id: settling
        interval: 1000
        onTriggered: {
            task.fresh = false
            if (task.arriving && task.away && task.focused)     // chosen meanwhile
                task.comeBack()
            task.arriving = false
        }
    }

    title: i18n("Screen mirroring")
    color: "transparent"
    flags: Qt.FramelessWindowHint
    visibility: Window.Hidden
    onRunningChanged: {
        away = seen = arriving = false
        if (running && front)
            open()
        else if (running)
            arrive()
        else
            visibility = Window.Hidden
    }
    onFrontChanged: {
        if (!running)
            return
        if (front && away) {                // brought back another way
            reopen()
        } else if (front) {                 // brought back from the task list: Qt may still take it for minimized
            showFullScreen()
        } else if (!away) {                 // a cast took its place: it stays in the task list, out of the way
            away = true
            settle()
            // not by `visibility`: Qt puts that off while the window this one belongs to, the overlay, is hidden
            showMinimized()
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
                const first = task.running && !task.seen
                task.seen = task.running
                if (task.away && !task.arriving)
                    task.comeBack()
                else if (first && !task.away)
                    task.opened()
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
