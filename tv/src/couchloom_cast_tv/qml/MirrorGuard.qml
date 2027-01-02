import QtQuick

// Keeps the remote's keys on the surface, for a question as well as for mirroring. KWin gives the keyboard to any window that
// opens, also to the mirror player's own window under the surface, although the surface holds it
// exclusively. The receiver says when the player's window has it (`mirror.focused`): then, and when one
// of this app's own windows has it, the surface asks for it back. Anything else that takes it, such
// as Glance, the home overlay or the power menu, was opened by the person and is left alone.
//
// An older receiver doesn't say it, nor does any for AirPlay. Then the surface asks for it back from
// everything for a while after the player may have opened a window (the session starts, its state, the
// picture's size or the count of its windows changes, or an iPhone goes from its screen to a video).
// Without that count (`mirror.window`) it is asked, when the keys go at another moment, whether the
// player's window was replaced (`restarts` in `mirror.stats`).
Item {
    id: guard
    objectName: "mirrorGuard"
    property var window                 // the surface's window
    property var content                // its SurfaceContent
    property var ownWindows: []         // the app's other windows
    property int settleFor: 5000
    property int tries: 0
    property int restarts: 0            // the player's windows that were replaced so far

    readonly property bool ownActive: !yielding.running && ownWindows.some(w => !!w && w === windowWatch.focusWindow)
    readonly property bool told: session !== "" && typeof content.mirror.focused === "boolean"
    readonly property bool playerActive: told && content.mirror.focused
    // A question over this app: what opens under it, such as newly cast photos, is no place for them either.
    readonly property bool covered: !!content && !content.mirroring && content.deciding === true && content.shown
                                    && ownWindows.some(w => !!w && w.visible && w === windowWatch.focusWindow)
    readonly property bool lost: covered
                                 || (!!content && content.mirroring && content.shown && window !== windowWatch.focusWindow
                                     && (ownActive || (told ? playerActive : settle.running)))

    readonly property string session: !content || !content.mirroring ? ""
        : [content.mirrorId, content.mirror.state, content.mirror.width, content.mirror.height,
           content.mirror.content || "", content.mirror.window].join(" ")
    // How often the player's window was replaced, when the receiver tells it by itself.
    readonly property bool counted: session !== "" && typeof content.mirror.window === "number"
    function expect(): void {           // the player may just have opened a window
        tries = 0
        settle.restart()
    }
    onSessionChanged: {
        if (session !== "")
            return expect()
        settle.stop()
        restarts = 0
    }

    readonly property bool elsewhere: session !== "" && window !== windowWatch.focusWindow && !ownActive
    onElsewhereChanged: if (elsewhere && !told && !counted && !settle.running) cast.requestMirrorStats(content.mirrorId)
    Connections {
        target: cast
        function onMirrorStatsChanged() {
            const count = ((cast.mirrorStats.video || {}).renderer || {}).restarts || 0
            if (guard.session !== "" && count > guard.restarts) {
                guard.restarts = count
                guard.expect()
            }
        }
    }

    // The player is about to open a window, which has to get the keyboard for the receiver to know that it
    // is in front. Taken back too early, the window never learns that it had it.
    function letPlayerOpen(): void {
        if (told)
            yielding.restart()
    }
    onPlayerActiveChanged: if (playerActive) yielding.stop()
    Timer { id: yielding; interval: 2000 }

    Timer { id: settle; interval: guard.settleFor }
    Timer {
        // Not at once: in the same moment KWin still activates the new window after us.
        interval: 150
        repeat: true
        running: guard.lost && (guard.covered || guard.ownActive || guard.playerActive || guard.tries < 4)
        onTriggered: {
            guard.tries += 1
            if (typeof guard.window.takeKeys === "function")
                guard.window.takeKeys()
            else
                guard.window.requestActivate()
        }
    }
}
