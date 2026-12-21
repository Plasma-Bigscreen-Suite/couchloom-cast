pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import QtQuick.Templates as T
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// T17 Pairing request: a phone that scanned this TV's code asks to pair. KDE Bigscreen UI's
// Dialog (modal, dimmed) shows the confirmation code to compare with the phone. Focus starts
// on Allow pairing; Back (the Dialog's own back handling) declines.
Item {
    id: view
    objectName: "pairingRequest"
    readonly property string screenId: "T17"
    property var request: ({})
    property Item surface
    property bool answered: false

    function resetFocus(): void { allowButton.forceActiveFocus() }
    function decide(allow: bool): void {
        if (answered)
            return
        answered = true
        surface.decide("pairing.decide", { pairing_id: request.pairing_id, allow: allow })
    }

    Component.onCompleted: dialog.open()

    BigscreenUI.Dialog {
        id: dialog
        objectName: "pairingDialog"
        width: 606
        padding: 40
        topPadding: 38
        bottomPadding: 0
        openFocusItem: allowButton
        closePolicy: T.Popup.NoAutoClose
        background: DecisionPanel { radius: 26 }
        T.Overlay.modal: Rectangle { color: Qt.rgba(0.02, 0.03, 0.05, 0.62) }
        onAccepted: view.decide(true)
        onRejected: view.decide(false)
        header: null

        contentItem: ColumnLayout {
            spacing: 0
            Rectangle {
                Layout.alignment: Qt.AlignHCenter
                implicitWidth: 72
                implicitHeight: 72
                radius: 18
                color: Theme.alpha(Theme.mint, 0.16)
                Kirigami.Icon {
                    anchors.centerIn: parent
                    width: 34; height: 34
                    source: view.request.platform === "ios" ? "phone-apple-iphone-symbolic" : "smartphone-symbolic"
                    fallback: "smartphone-symbolic"
                    color: Theme.mint
                    isMask: true
                }
            }
            BigscreenUI.Label {
                objectName: "pairingTitle"
                Layout.fillWidth: true
                Layout.topMargin: 30
                horizontalAlignment: Text.AlignHCenter
                text: i18n("Pair %1?", view.request.device_name || i18n("this phone"))
                color: Theme.text
                font.pixelSize: 36
                font.weight: Font.Bold
                font.letterSpacing: -0.5
                wrapMode: Text.Wrap
                maximumLineCount: 2
                elide: Text.ElideRight
                Accessible.role: Accessible.Heading
            }
            BigscreenUI.Label {
                Layout.fillWidth: true
                Layout.topMargin: 18
                horizontalAlignment: Text.AlignHCenter
                text: i18n("Confirm the same code on your phone.")
                color: Theme.secondary
                font.pixelSize: 20
                wrapMode: Text.Wrap
            }
            BigscreenUI.Label {
                objectName: "pairingCode"
                Layout.fillWidth: true
                Layout.topMargin: 22
                horizontalAlignment: Text.AlignHCenter
                text: view.request.confirm_code || ""
                color: Theme.mint
                font.pixelSize: 28
                font.weight: Font.Bold
                font.letterSpacing: 3
                font.features: { "tnum": 1 }
                Accessible.name: i18n("Code %1", (view.request.confirm_code || "").split("").join(" "))
            }
        }

        footer: BigscreenUI.DialogButtonBox {
            dialog: dialog
            alignment: Qt.AlignHCenter
            spacing: 22
            topPadding: 40
            bottomPadding: 44
            background: null
            CastButton {
                id: allowButton
                objectName: "allowButton"
                primary: true
                iconName: "dialog-ok-apply-symbolic"
                text: i18n("Allow pairing")
                T.DialogButtonBox.buttonRole: T.DialogButtonBox.AcceptRole
            }
            CastButton {
                objectName: "declineButton"
                iconName: "window-close-symbolic"
                text: i18n("Decline")
                T.DialogButtonBox.buttonRole: T.DialogButtonBox.RejectRole
            }
        }
    }
}
