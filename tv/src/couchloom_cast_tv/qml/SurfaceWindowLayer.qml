import QtQuick
import QtQuick.Window
import org.kde.layershell as LayerShell

// The decision surface on Wayland: a layer-shell surface on the overlay layer, like Plasma
// Glance's, so it shows over a full-screen app (a player, Stremio TV) without the app losing
// its place. It takes the keyboard exclusively while a decision is open and lets go after.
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
        } else if (appWasActive && appWindow) {
            appWindow.requestActivate()
        }
    }

    SurfaceContent {
        id: content
        anchors.fill: parent
        focus: true
        LayoutMirroring.enabled: Qt.application.layoutDirection === Qt.RightToLeft
        LayoutMirroring.childrenInherit: true
    }
}
