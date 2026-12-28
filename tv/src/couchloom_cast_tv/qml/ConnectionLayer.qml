import QtQuick
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// Shown until the receiver's first snapshot arrives: a busy indicator while connecting, and
// a placeholder with Try again when the receiver is not running. It never holds focus once
// the snapshot is there.
FocusScope {
    id: layer
    objectName: "connectionLayer"
    readonly property bool offline: cast.connection === "offline" && !cast.ready
    readonly property bool loading: cast.connection !== "offline" && !cast.ready
    visible: offline || loading
    focus: visible
    onVisibleChanged: if (visible) forceActiveFocus()

    Rectangle { anchors.fill: parent; color: Theme.canvas }
    Mark { x: Theme.margin; y: 43; size: 36 }

    Column {
        anchors.centerIn: parent
        spacing: 18
        visible: layer.loading
        BigscreenUI.BusyIndicator {
            anchors.horizontalCenter: parent.horizontalCenter
            visible: cast.awake     // not `running`: its fade never ends in a window nobody sees
            running: layer.loading
        }
        BigscreenUI.Label {
            anchors.horizontalCenter: parent.horizontalCenter
            text: i18n("Connecting to Couchloom Cast…")
            color: Theme.secondary
            font.pixelSize: Theme.body
        }
    }

    BigscreenUI.PlaceholderMessage {
        id: placeholder
        objectName: "offlineMessage"
        anchors.centerIn: parent
        width: Math.min(parent.width * 0.6, 720)
        visible: layer.offline
        focus: layer.offline
        iconName: "network-disconnect-symbolic"
        text: i18n("The Couchloom Cast receiver isn’t running")
        explanation: i18n("Casting needs the receiver service on this TV. Try again, or restart it with "
                          + "“systemctl --user restart couchloom-castd”.")
        helpfulAction: Kirigami.Action {
            text: i18n("Try again")
            icon.name: "view-refresh-symbolic"
            onTriggered: cast.retry()
        }
    }
}
