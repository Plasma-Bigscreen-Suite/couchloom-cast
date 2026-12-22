import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// KDE Bigscreen UI's Button (OK through EnterKeyHandler, focus on press) drawn in the
// Couchloom Cast look: 56 high, 13-unit corners, mint fill for the primary action, raised
// fill for the others, text only when `flat`, and the shared focus ring.
BigscreenUI.Button {
    id: control
    property bool primary: false
    property string iconName: ""
    property color fill: primary ? Theme.mint : (flat ? "transparent" : Theme.raisedHigh)

    implicitHeight: Theme.buttonHeight
    leftPadding: 22
    rightPadding: 24
    topPadding: 0
    bottomPadding: 0
    Accessible.name: text
    Accessible.role: Accessible.Button

    background: Item {
        implicitWidth: 120
        implicitHeight: Theme.buttonHeight
        Rectangle {
            anchors.fill: parent
            radius: Theme.buttonRadius
            color: control.primary ? control.fill
                 : (control.activeFocus ? Theme.raisedHigh : control.fill)
            border.width: control.primary || control.flat ? 0 : 1
            border.color: Theme.line
            opacity: control.enabled ? 1 : 0.45
        }
        FocusRing { anchors.fill: parent; shown: control.activeFocus }
    }

    contentItem: RowLayout {
        spacing: 12
        Kirigami.Icon {
            visible: control.iconName !== ""
            source: control.iconName
            implicitWidth: 24
            implicitHeight: 24
            Layout.alignment: Qt.AlignVCenter
            color: control.primary ? Theme.mintInk : Theme.text

            isMask: true
            opacity: control.enabled ? 1 : 0.5
        }
        BigscreenUI.Label {
            Layout.alignment: Qt.AlignVCenter
            Layout.fillWidth: true
            text: control.text
            textFormat: Text.PlainText
            Accessible.ignored: true
            color: control.primary ? Theme.mintInk : Theme.text
            opacity: control.enabled ? 1 : 0.5
            font.pixelSize: Theme.action
            font.weight: Font.DemiBold
            elide: Text.ElideRight
            horizontalAlignment: Text.AlignHCenter
        }
    }
}
