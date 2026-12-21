import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// KDE Bigscreen UI's ButtonDelegate as a Couchloom Cast row: icon, name, optional
// description, a value and a chevron at the right.
BigscreenUI.ButtonDelegate {
    id: row
    property string iconName: ""
    property string value: ""
    property color valueColor: Theme.secondary
    property string valueIcon: ""
    property bool chevron: true
    property bool selected: false
    property bool separator: true

    opacity: enabled ? 1 : 0.45
    implicitHeight: Math.max(56, implicitContentHeight + topPadding + bottomPadding)
    topInset: 0
    bottomInset: 0
    leftInset: 0
    rightInset: 0
    leftPadding: 16
    rightPadding: 16
    topPadding: 10
    bottomPadding: 10
    icon.name: iconName
    icon.width: 22
    icon.height: 22
    icon.color: selected || activeFocus ? Theme.mint : Theme.secondary
    leadingPadding: 0
    textItem.color: selected ? Theme.mint : Theme.text
    textItem.font.pixelSize: Theme.action - 1
    textItem.font.weight: Font.DemiBold
    descriptionItem.color: Theme.secondary
    descriptionItem.font.pixelSize: Theme.small + 1
    Accessible.role: Accessible.Button
    Accessible.name: description ? text + ", " + description + (value ? ", " + value : "")
                                 : text + (value ? ", " + value : "")

    background: RowBackground { control: row; selected: row.selected; separator: row.separator }

    trailingPadding: value !== "" || chevron || valueIcon !== "" ? 16 : 0
    trailing: RowLayout {
        spacing: 10
        Kirigami.Icon {
            visible: row.valueIcon !== ""
            source: row.valueIcon
            implicitWidth: 22   // Kirigami draws icons at standard sizes (16, 22, 32 ...)
            implicitHeight: 22
            color: row.valueColor
            isMask: true
        }
        BigscreenUI.Label {
            visible: row.value !== ""
            text: row.value
            color: row.valueColor
            font.pixelSize: Theme.body - 1
            font.weight: row.valueIcon !== "" ? Font.Medium : Font.Normal
            Accessible.ignored: true
        }
        Kirigami.Icon {
            visible: row.chevron
            source: LayoutMirroring.enabled ? "go-previous-symbolic" : "go-next-symbolic"
            implicitWidth: 16
            implicitHeight: 16
            color: Theme.secondary
            isMask: true
        }
    }
}
