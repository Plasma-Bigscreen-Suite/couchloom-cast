import QtQuick
import QtQuick.Window
import org.kde.layershell as LayerShell

// The decision surface on Wayland: a layer-shell surface on the overlay layer, like Plasma
// Glance's, so it shows over a full-screen app (a player, Stremio TV) without the app losing
// its place. It takes the keyboard exclusively while a decision is open and lets go after.
//
// While a phone's screen is mirrored two more windows belong to it: a black curtain over the home
// screen, under the picture, and MirrorTask, which notices Home. Home puts the session into the
// background (SurfaceContent.qml says when it ends it instead), and MirrorTask waits in the task list.
Window {
    id: surfaceWindow
    objectName: "surfaceWindow"
    property QtObject appWindow
    property bool appWasActive: false
    property double shownAt: 0          // when it came on the screen
    property bool letGo: false          // of the keyboard, for a moment
    readonly property alias content: content

    LayerShell.Window.scope: "couchloom-cast-decision"
    LayerShell.Window.layer: LayerShell.Window.LayerOverlay
    LayerShell.Window.anchors: LayerShell.Window.AnchorTop | LayerShell.Window.AnchorBottom
                               | LayerShell.Window.AnchorLeft | LayerShell.Window.AnchorRight
    LayerShell.Window.keyboardInteractivity: content.shown && !letGo
                                               ? LayerShell.Window.KeyboardInteractivityExclusive
                                               : LayerShell.Window.KeyboardInteractivityNone
    LayerShell.Window.exclusionZone: -1

    title: "Couchloom Cast"
    color: "transparent"
    width: appWindow ? appWindow.width : 1280
    height: appWindow ? appWindow.height : 720
    visible: content.shown

    // KWin gives the keyboard to the window that was opened last, whoever holds it exclusively, and denies
    // it to one that asks. It does give it to a surface that begins to want it.
    function takeKeys(): void {
        letGo = true
        update()        // each of the two has to reach KWin by itself
        wanting.restart()
    }
    Timer {
        id: wanting
        interval: 50
        onTriggered: {
            surfaceWindow.letGo = false
            surfaceWindow.update()
        }
    }

    onVisibleChanged: {
        if (visible) {
            shownAt = Date.now()
            appWasActive = !!appWindow && appWindow.active
            requestActivate()
            content.forceActiveFocus()
        } else if (appWasActive && !appLeft && appWindow && !content.givesWay()) {
            appWindow.requestActivate()
        }
    }

    // Home minimizes the app's window under this surface. Asking for the focus would open it again.
    property bool appLeft: false
    Component.onCompleted: if (appWindow) windowWatch.watch(appWindow)
    Connections {
        target: windowWatch
        function onExposedChanged(window, exposed) {
            if (window === surfaceWindow.appWindow)
                surfaceWindow.appLeft = !exposed
        }
    }

    MirrorGuard {
        id: guard
        window: surfaceWindow
        content: content
        ownWindows: [surfaceWindow.appWindow, task]
    }

    readonly property Window task: MirrorTask {
        id: task
        width: surfaceWindow.width
        height: surfaceWindow.height
        running: content.held
        front: content.mirroring
        onLeft: {
            surfaceWindow.appWasActive = false      // the home screen is what the person wants now
            content.leaveMirror()
            if (surfaceWindow.appWindow && surfaceWindow.appWindow.wantsMirror)
                content.bringBack()                 // not home, but to this app
        }
        onReturned: content.bringBack()
        onOpened: content.raisePlayer((Date.now() - surfaceWindow.shownAt) / 1000)
        onChosen: {
            guard.letPlayerOpen()
            content.raisePlayer()
        }
        onClosed: {
            surfaceWindow.appWasActive = false
            content.stopMirror(true)
        }
    }

    Connections {
        target: content
        function onPlayerOpened() { task.reopen() }
    }

    readonly property Window curtain: Window {
        objectName: "mirrorCurtain"
        LayerShell.Window.scope: "couchloom-cast-mirror"
        LayerShell.Window.layer: LayerShell.Window.LayerBottom
        LayerShell.Window.anchors: LayerShell.Window.AnchorTop | LayerShell.Window.AnchorBottom
                                   | LayerShell.Window.AnchorLeft | LayerShell.Window.AnchorRight
        LayerShell.Window.keyboardInteractivity: LayerShell.Window.KeyboardInteractivityNone
        LayerShell.Window.exclusionZone: -1
        title: "Couchloom Cast"
        color: "black"
        width: surfaceWindow.width
        height: surfaceWindow.height
        visible: content.mirroring
    }

    SurfaceContent {
        id: content
        anchors.fill: parent
        focus: true
        LayoutMirroring.enabled: Qt.application.layoutDirection === Qt.RightToLeft
        LayoutMirroring.childrenInherit: true
    }
}
