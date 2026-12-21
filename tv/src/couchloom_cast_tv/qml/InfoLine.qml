import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// An icon and a line of text ("Access ends at 10:42 PM").
RowLayout {
    property alias text: label.text
    property string iconName: ""
    property color iconColor: Theme.mint
    property color color: Theme.text
    property int pixelSize: Theme.action
    property bool bold: true
    spacing: 14
    Kirigami.Icon {
        source: parent.iconName
        // a standard icon size: Kirigami steps an icon down to the size below
        implicitWidth: parent.pixelSize >= 28 ? 32 : 22
        implicitHeight: implicitWidth
        color: parent.iconColor
        isMask: true
    }
    BigscreenUI.Label {
        id: label
        Layout.fillWidth: true
        color: parent.color
        font.pixelSize: parent.pixelSize
        font.weight: parent.bold ? Font.DemiBold : Font.Normal
        wrapMode: Text.Wrap
    }
}
