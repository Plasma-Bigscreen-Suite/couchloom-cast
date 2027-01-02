import QtQuick
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// A pairing or guest QR code: black on white with its quiet zone, never tinted by the theme,
// so phones can read it in any light. While no code is ready, a busy indicator; when the code
// has expired, it is hidden so nobody scans a dead code.
Rectangle {
    id: panel
    property string text: ""
    property bool expired: false
    property bool busy: false
    property string label: ""
    implicitWidth: 334
    implicitHeight: 334
    radius: 20
    color: "white"
    Accessible.role: Accessible.Graphic
    Accessible.name: label

    Image {
        objectName: "qrImage"
        anchors.fill: parent
        anchors.margins: 14
        visible: panel.text !== "" && !panel.expired
        source: panel.text !== "" ? cast.qr(panel.text) : ""
        sourceSize.width: width * 2
        sourceSize.height: height * 2
        fillMode: Image.PreserveAspectFit
        smooth: false
        cache: false
    }
    BigscreenUI.BusyIndicator {
        anchors.centerIn: parent
        visible: cast.awake
        running: panel.busy && panel.text === ""
        Kirigami.Theme.textColor: "#0C1118"
    }
    Column {
        anchors.centerIn: parent
        width: parent.width - 48
        spacing: 10
        visible: panel.expired
        Kirigami.Icon {
            anchors.horizontalCenter: parent.horizontalCenter
            source: "chronometer-symbolic"
            width: 48; height: 48
            color: "#4A5560"
            isMask: true
        }
        BigscreenUI.Label {
            width: parent.width
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            text: i18n("This code has expired")
            color: "#1C2630"
            font.pixelSize: Theme.body
            font.weight: Font.DemiBold
        }
    }
}
