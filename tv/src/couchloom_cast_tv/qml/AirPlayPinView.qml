pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import QtQuick.Templates as T
import org.kde.bigscreen.ui as BigscreenUI

// The AirPlay PIN: an iPhone, iPad or Mac that connects for the first time asks for the code on
// the TV. Nothing is decided here: the receiver takes the PIN away once the phone is in, leaves
// or two minutes have passed. Close and Back only hide it.
Item {
    id: view
    objectName: "airplayPin"
    property var request: ({})
    property Item surface
    property bool answered: false
    readonly property string pin: request.pin || ""

    function resetFocus(): void { closeButton.forceActiveFocus() }
    function close(): void {
        if (answered)
            return
        answered = true
        surface.decide("airplay.close_pin", { pin_id: request.pin_id })
    }

    Component.onCompleted: dialog.open()

    BigscreenUI.Dialog {
        id: dialog
        objectName: "airplayPinDialog"
        width: 606
        padding: 40
        topPadding: 38
        bottomPadding: 0
        openFocusItem: closeButton
        closePolicy: T.Popup.NoAutoClose
        background: DecisionPanel { radius: 26 }
        T.Overlay.modal: Rectangle { color: Qt.rgba(0.02, 0.03, 0.05, 0.62) }
        onRejected: view.close()
        header: null

        contentItem: ColumnLayout {
            spacing: 0
            AirPlayGlyph {
                Layout.alignment: Qt.AlignHCenter
                implicitWidth: 72
                implicitHeight: 66
                color: Theme.mint
            }
            BigscreenUI.Label {
                objectName: "airplayPinTitle"
                Layout.fillWidth: true
                Layout.topMargin: 30
                horizontalAlignment: Text.AlignHCenter
                text: i18n("AirPlay PIN")
                color: Theme.text
                font.pixelSize: 36
                font.weight: Font.Bold
                font.letterSpacing: -0.5
                wrapMode: Text.Wrap
                Accessible.role: Accessible.Heading
            }
            BigscreenUI.Label {
                Layout.fillWidth: true
                Layout.topMargin: 18
                horizontalAlignment: Text.AlignHCenter
                text: i18n("Enter this PIN on your iPhone, iPad or Mac.")
                color: Theme.secondary
                font.pixelSize: 20
                wrapMode: Text.Wrap
            }
            BigscreenUI.Label {
                objectName: "airplayPinCode"
                Layout.fillWidth: true
                Layout.topMargin: 22
                horizontalAlignment: Text.AlignHCenter
                text: view.pin
                color: Theme.mint
                font.pixelSize: Theme.display
                font.weight: Font.Bold
                font.letterSpacing: 12
                font.features: { "tnum": 1 }
                Accessible.name: i18n("PIN %1", view.pin.split("").join(" "))
            }
        }

        footer: BigscreenUI.DialogButtonBox {
            dialog: dialog
            alignment: Qt.AlignHCenter
            topPadding: 32
            bottomPadding: 44
            background: null
            CastButton {
                id: closeButton
                objectName: "closePinButton"
                iconName: "window-close-symbolic"
                text: i18n("Close")
                T.DialogButtonBox.buttonRole: T.DialogButtonBox.RejectRole
            }
        }
    }
}
