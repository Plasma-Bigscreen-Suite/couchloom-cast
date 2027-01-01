import QtQuick
import QtQuick.Window
import org.kde.layershell as LayerShell

// The decision surface on Wayland: a layer-shell surface on the overlay layer, like Plasma
// Glance's, so it shows over a full-screen app (a player, Stremio TV) without the app losing
// its place. It takes the keyboard exclusively while a decision is open and lets go after.
//
// While a phone's screen is mirrored two more windows belong to it: a black curtain over the home
// screen, under the picture, and MirrorTask, which notices Home. Home ends the session: mirroring
// is something in front, and the TV cannot keep it there and show the home screen too.
Window {
    id: surfaceWindow
    objectName: "surfaceWindow"
    property QtObject appWindow
    property bool appWasActive: false
    readonly property alias content: content

    LayerShell.Window.scope: "couchloom-cast-decision"
    LayerShell.Window.layer: LayerShell.Window.LayerOverlay
    LayerShell.Window.anchors: LayerShell.Window.AnchorTop | LayerShell.Window.AnchorBottom
                               | LayerShell.Window.AnchorLeft | LayerShell.Window.AnchorRight
    LayerShell.Window.keyboardInteractivity: content.shown ? LayerShell.Window.KeyboardInteractivityExclusive
                                                           : LayerShell.Window.KeyboardInteractivityNone
    LayerShell.Window.exclusionZone: -1

    title: "Couchloom Cast"
    color: "transparent"
    width: appWindow ? appWindow.width : 1280
    height: appWindow ? appWindow.height : 720
    visible: content.shown

    onVisibleChanged: {
        if (visible) {
            appWasActive = !!appWindow && appWindow.active
            requestActivate()
            content.forceActiveFocus()
        } else if (appWasActive && !appLeft && appWindow) {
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
        window: surfaceWindow
        content: content
        ownWindows: [surfaceWindow.appWindow, task]
    }

    readonly property Window task: MirrorTask {
        id: task
        width: surfaceWindow.width
        height: surfaceWindow.height
        running: content.mirroring
        onLeft: {
            surfaceWindow.appWasActive = false      // the home screen is what the person wants now
            content.stopMirror(true)
        }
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
