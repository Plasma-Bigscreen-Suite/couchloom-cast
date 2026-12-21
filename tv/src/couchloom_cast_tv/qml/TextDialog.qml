import QtQuick
import QtQuick.Layouts
import QtQuick.Templates as T
import org.kde.bigscreen.ui as BigscreenUI

// A one-line text question (rename the TV, the browser address): KDE Bigscreen UI's Dialog,
// TextField and DialogButtonBox. Back cancels; focus goes back to the opener either way.
BigscreenUI.Dialog {
    id: dialog
    property string label: ""
    property alias value: field.text
    property alias placeholder: field.placeholderText
    property Item opener: null
    property int maximumLength: 64
    signal saved(string value)

    title: label
    openFocusItem: field
    width: Math.min(parent ? parent.width * 0.6 : 640, 700)
    background: DialogBackground {}
    onAboutToHide: if (opener) opener.forceActiveFocus()
    onAccepted: dialog.saved(field.text.trim())

    function ask(current: string, from: Item): void {
        field.text = current
        opener = from
        open()
    }

    header: T.Control {
        padding: 28
        bottomPadding: 6
        contentItem: BigscreenUI.Label {
            text: dialog.title
            color: Theme.text
            font.pixelSize: Theme.section
            font.weight: Font.Bold
            wrapMode: Text.Wrap
        }
    }
    contentItem: ColumnLayout {
        BigscreenUI.TextField {
            id: field
            objectName: "dialogField"
            Layout.fillWidth: true
            maximumLength: dialog.maximumLength
            color: Theme.text
            font.pixelSize: Theme.action
            Accessible.name: dialog.label
            KeyNavigation.down: buttons
            onAccepted: if (text.trim().length > 0) dialog.accept()
            background: Rectangle {
                radius: 10
                color: Theme.canvas
                border.width: field.activeFocus ? Theme.focusWidth : 1
                border.color: field.activeFocus ? Theme.mint : Theme.line
            }
        }
    }
    footer: BigscreenUI.DialogButtonBox {
        id: buttons
        dialog: dialog
        alignment: Qt.AlignRight
        padding: 24
        background: null
        CastButton {
            text: i18n("Save")
            primary: true
            enabled: field.text.trim().length > 0
            T.DialogButtonBox.buttonRole: T.DialogButtonBox.AcceptRole
        }
        CastButton {
            text: i18n("Cancel")
            flat: true
            T.DialogButtonBox.buttonRole: T.DialogButtonBox.RejectRole
        }
    }
}
