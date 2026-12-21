import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// The brand line at the top of a screen: mark and name on the left, the room and the clock on
// the right, centred on y = 57 of the 1280 x 720 plane.
Item {
    id: bar
    property bool showMark: true
    property bool showRoom: true
    property bool showName: true
    implicitHeight: 40
    height: 40

    RowLayout {
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        spacing: 10
        visible: bar.showName
        Mark { visible: bar.showMark; size: 28 }
        BigscreenUI.Label {
            text: "Couchloom Cast"
            color: Theme.text
            font.pixelSize: 22
            font.weight: Font.Bold
            Accessible.role: Accessible.Heading
        }
    }
    RowLayout {
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        spacing: 14
        Kirigami.Icon {
            visible: bar.showRoom
            source: "monitor-symbolic"
            fallback: "tv-symbolic"
            implicitWidth: 22
            implicitHeight: 22
            color: Theme.text
            isMask: true
        }
        BigscreenUI.Label {
            visible: bar.showRoom
            text: (cast.snapshot.tv || {}).name || ""
            color: Theme.text
            opacity: 0.92
            font.pixelSize: 19
        }
        Rectangle {
            visible: bar.showRoom
            objectName: "roomDivider"
            Layout.leftMargin: 4
            Layout.rightMargin: 4
            Layout.preferredWidth: 1
            Layout.preferredHeight: 22
            color: Theme.alpha(Theme.text, 0.28)
        }
        BigscreenUI.Label {
            objectName: "clock"
            text: cast.clockText
            color: Theme.text
            font.pixelSize: 19
            font.weight: Font.Bold
            font.features: { "tnum": 1 }
        }
    }
}
