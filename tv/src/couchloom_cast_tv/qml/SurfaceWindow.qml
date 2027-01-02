import QtQuick
import QtQuick.Window

// The decision surface as a plain top-level window: used on X11 and in tests, and on Wayland
// when the layer-shell module is missing. It stays on top and takes focus while a decision is
// open; a compositor may still refuse to raise it over another full-screen app (see README).
Window {
    id: surfaceWindow
    objectName: "surfaceWindow"
    property QtObject appWindow
    property bool appWasActive: false
    readonly property alias content: content

    title: "Couchloom Cast"
    flags: Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
    color: "transparent"
    width: appWindow ? appWindow.width : 1280
    height: appWindow ? appWindow.height : 720
    visibility: content.shown ? Window.FullScreen : Window.Hidden

    onVisibleChanged: {
        if (visible) {
            appWasActive = !!appWindow && appWindow.active
            requestActivate()
            content.forceActiveFocus()
        } else if (appWasActive && !appLeft && appWindow && !content.givesWay()) {
            // Only give focus back to our own window if it had it: an external app's focus is
            // restored by the receiver through the bridge.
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
        ownWindows: [surfaceWindow.appWindow]
    }

    SurfaceContent {
        id: content
        anchors.fill: parent
        focus: true
        LayoutMirroring.enabled: Qt.application.layoutDirection === Qt.RightToLeft
        LayoutMirroring.childrenInherit: true
    }
}
