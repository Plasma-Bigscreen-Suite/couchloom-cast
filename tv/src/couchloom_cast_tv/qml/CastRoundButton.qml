import QtQuick
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// KDE Bigscreen UI's RoundButton in the Couchloom Cast look (transport and small actions).
BigscreenUI.RoundButton {
    id: control
    property bool primary: false
    property string iconName: ""
    property real size: Theme.roundButton
    property bool active: false   // an on/off control that is on (captions)

    implicitWidth: size
    implicitHeight: size
    padding: 0
    Accessible.name: text
    Accessible.role: Accessible.Button

    background: Item {
        Rectangle {
            anchors.fill: parent
            radius: width / 2
            color: control.primary ? Theme.mint
                 : control.activeFocus ? Theme.raisedHigh
                 : control.flat ? "transparent" : Theme.alpha(Theme.raised, 0.72)
            border.width: control.primary || (control.flat && !control.activeFocus) ? 0 : 1
            border.color: Theme.line
            opacity: control.enabled ? 1 : 0.45
        }
        FocusRing { anchors.fill: parent; radius: width / 2; shown: control.activeFocus }
    }
    contentItem: Item {
        Kirigami.Icon {
            anchors.centerIn: parent
            width: Math.round(control.size * (control.primary ? 0.42 : 0.4))
            height: width
            source: control.iconName
            isMask: true
            color: control.primary ? Theme.mintInk : (control.active ? Theme.mint : Theme.text)

            opacity: control.enabled ? 1 : 0.5
        }
    }
}
