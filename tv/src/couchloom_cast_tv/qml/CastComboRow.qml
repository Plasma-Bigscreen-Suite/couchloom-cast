import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// KDE Bigscreen UI's ComboBoxDelegate as a Couchloom Cast row: the chosen value at the right.
// OK opens the library's choice dialog, which gives focus back to the row when it closes.
BigscreenUI.ComboBoxDelegate {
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
    icon.name: iconName
    icon.width: 22
    icon.height: 22
    icon.color: activeFocus ? Theme.mint : Theme.secondary
    leadingPadding: 0
    textItem.color: Theme.text
    textItem.font.pixelSize: Theme.action - 1
    textItem.font.weight: Font.DemiBold
    descriptionItem.visible: false
    Accessible.role: Accessible.ComboBox
    Accessible.name: text + ", " + displayText

    background: RowBackground { control: row; separator: row.separator }

    trailing: RowLayout {
        spacing: 10
        BigscreenUI.Label {
            text: row.displayText
            color: Theme.secondary
            font.pixelSize: Theme.meta
            Accessible.ignored: true
        }
        Kirigami.Icon {
            source: LayoutMirroring.enabled ? "go-previous-symbolic" : "go-next-symbolic"
            implicitWidth: 16
            implicitHeight: 16
            color: Theme.secondary
            isMask: true
        }
    }
}
