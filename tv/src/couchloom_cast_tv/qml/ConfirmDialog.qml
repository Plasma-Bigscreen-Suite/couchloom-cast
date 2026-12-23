import QtQuick
import QtQuick.Layouts
import QtQuick.Templates as T
import org.kde.bigscreen.ui as BigscreenUI

// A yes/no question before something that cannot be undone (remove a phone, clear history):
// KDE Bigscreen UI's Dialog and DialogButtonBox. Focus starts on the safe answer; Back is no;
// focus returns to the opener.
BigscreenUI.Dialog {
    id: dialog
    property string message: ""
    property string confirmText: i18n("Remove")
    property Item opener: null
    signal confirmed()

    width: Math.min(parent ? parent.width * 0.55 : 640, 640)
    background: DialogBackground {}
    openFocusItem: keepButton
    onAboutToHide: if (opener) opener.forceActiveFocus()
    onAccepted: dialog.confirmed()

    function ask(from: Item): void {
        opener = from
        open()
    }

    header: T.Control {
        padding: 28
        bottomPadding: 6
        // a template has no size of its own: without this the message is drawn over the title
        implicitWidth: implicitContentWidth + leftPadding + rightPadding
        implicitHeight: implicitContentHeight + topPadding + bottomPadding
        contentItem: BigscreenUI.Label {
            text: dialog.title
            color: Theme.text
            font.pixelSize: Theme.section
            font.weight: Font.Bold
            wrapMode: Text.Wrap
            Accessible.role: Accessible.Heading
        }
    }
    contentItem: BigscreenUI.Label {
        text: dialog.message
        color: Theme.secondary
        font.pixelSize: Theme.body
        wrapMode: Text.Wrap
    }
    footer: BigscreenUI.DialogButtonBox {
        dialog: dialog
        padding: 24
        background: null
        CastButton {
            objectName: "confirmButton"
            text: dialog.confirmText
            T.DialogButtonBox.buttonRole: T.DialogButtonBox.AcceptRole
        }
        CastButton {
            id: keepButton
            objectName: "keepButton"
            primary: true
            text: i18n("Keep")
            T.DialogButtonBox.buttonRole: T.DialogButtonBox.RejectRole
        }
    }
}
