import QtQuick
import QtQuick.Layouts
import org.kde.bigscreen.ui as BigscreenUI

// A coloured dot with its words, so colour is never the only signal.
RowLayout {
    property alias text: label.text
    property color color: Theme.mint
    spacing: 10
    Rectangle { width: 10; height: 10; radius: 5; color: parent.color; Layout.alignment: Qt.AlignVCenter }
    BigscreenUI.Label {
        id: label
        color: parent.color
        font.pixelSize: Theme.body
        font.weight: Font.DemiBold
    }
}
