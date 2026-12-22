import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// KDE Bigscreen UI's SwitchDelegate as a Couchloom Cast row. The library's SwitchIndicator
// is kept; only its colours are set (mint when on).
BigscreenUI.SwitchDelegate {
    id: row
    property string iconName: ""
    property bool separator: true

    implicitHeight: Math.max(56, implicitContentHeight + topPadding + bottomPadding)
    topInset: 0
    bottomInset: 0
    leftInset: 0
    rightInset: 0
    leftPadding: 16
    rightPadding: 16
    topPadding: 10
    bottomPadding: 10
    Accessible.role: Accessible.CheckBox
    Accessible.name: text + (description ? ", " + description : "")
    Accessible.checked: checked

    background: RowBackground { control: row; separator: row.separator }

    contentItem: RowLayout {
        spacing: 0
        Kirigami.Icon {
            visible: row.iconName !== ""
            source: row.iconName
            implicitWidth: 22
            implicitHeight: 22
            Layout.rightMargin: 18
            color: row.activeFocus ? Theme.mint : Theme.secondary
            isMask: true
        }
        ColumnLayout {
            Layout.fillWidth: true
            spacing: 2
            BigscreenUI.Label {
                Layout.fillWidth: true
                text: row.text
                color: Theme.text
                font.pixelSize: Theme.action - 1
                font.weight: Font.DemiBold
                elide: Text.ElideRight
                Accessible.ignored: true
            }
            BigscreenUI.Label {
                Layout.fillWidth: true
                visible: row.description !== ""
                text: row.description
                color: Theme.secondary
                font.pixelSize: Theme.small + 1
                wrapMode: Text.Wrap
                Accessible.ignored: true
            }
        }
        BigscreenUI.SwitchIndicator {
            Layout.leftMargin: 16
            Layout.alignment: Qt.AlignVCenter
            implicitHeight: 26
            checked: row.checked
            highlighted: row.activeFocus
            enabled: row.enabled
        }
    }
}
