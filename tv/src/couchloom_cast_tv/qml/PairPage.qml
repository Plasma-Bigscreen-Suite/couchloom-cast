pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import QtQuick.Templates as T
import org.kde.bigscreen.ui as BigscreenUI

// T03 Pair a phone: instructions and the manual code on the left, the QR code with its
// countdown on the right. The receiver makes the code; New code replaces (and so invalidates)
// the old one; leaving the screen withdraws it.
BigscreenUI.Page {
    id: page
    objectName: "pairPage"
    readonly property string screenName: "pair"
    readonly property string screenId: "T03"
    readonly property var offer: (cast.snapshot.pairing || {}).offer || null
    readonly property bool expired: offer !== null && cast.clockText !== "" && cast.secondsUntil(offer.expires_at) <= 0
    property bool asked: false

    background: SetupBackground {}

    Component.onCompleted: if (!offer || cast.secondsUntil(offer.expires_at) <= 0) requestCode()
    T.StackView.onRemoved: if (offer) cast.send("pairing.cancel", {})

    function requestCode(): void {
        asked = cast.send("pairing.offer", {}) !== ""
    }

    TopBar { x: 64; y: 37; width: parent.width - 128 }

    ColumnLayout {
        x: 92
        y: 176
        width: 560
        spacing: 0
        Eyebrow { text: i18n("Connect a device") }
        BigscreenUI.Label {
            Layout.fillWidth: true
            Layout.topMargin: 14
            text: i18n("Pair a phone")
            color: Theme.text
            font.pixelSize: 54
            font.weight: Font.Bold
            font.letterSpacing: -1
            wrapMode: Text.Wrap
            Accessible.role: Accessible.Heading
        }
        BigscreenUI.Label {
            Layout.fillWidth: true
            Layout.topMargin: 22
            text: i18n("Use the same Wi-Fi as this TV, then scan the code with your phone’s camera.")
            color: Theme.text
            opacity: 0.88
            font.pixelSize: 24
            lineHeight: 1.15
            wrapMode: Text.Wrap
        }
        BigscreenUI.Label {
            Layout.fillWidth: true
            Layout.topMargin: 40
            text: i18n("Or enter this code in Couchloom Cast")
            color: Theme.secondary
            font.pixelSize: Theme.body
        }
        BigscreenUI.Label {
            objectName: "pairCode"
            Layout.topMargin: 12
            text: page.offer && !page.expired ? page.offer.code : "····-····"
            color: page.expired ? Theme.secondary : Theme.text
            font.pixelSize: 38
            font.weight: Font.Bold
            font.letterSpacing: 5
            font.features: { "tnum": 1 }
            Accessible.name: page.offer ? page.offer.code.split("").join(" ") : i18n("No code yet")
        }
        RowLayout {
            Layout.topMargin: 40
            spacing: 30
            BigscreenUI.KeyNavigationGroup.orientation: Qt.Horizontal
            CastButton {
                objectName: "newCodeButton"
                focus: true
                primary: true
                iconName: "view-refresh-symbolic"
                text: i18n("New code")
                onClicked: page.requestCode()
            }
            CastButton {
                objectName: "cancelButton"
                flat: true
                text: i18n("Cancel")
                onClicked: page.Window.window.closeTop()
            }
        }
    }

    ColumnLayout {
        x: 824
        y: 181
        spacing: 26
        QrPanel {
            objectName: "pairQr"
            text: page.offer ? page.offer.qr : ""
            expired: page.expired
            busy: !page.offer
            label: i18n("Pairing code for this TV")
        }
        InfoLine {
            Layout.alignment: Qt.AlignHCenter
            iconName: "chronometer-symbolic"
            iconColor: Theme.secondary
            color: page.expired ? Theme.warning : Theme.secondary
            pixelSize: Theme.body
            bold: false
            text: !page.offer ? i18n("Making a code…")
                  : page.expired ? i18n("Code expired. Choose New code.")
                  : i18n("Code expires in %1", cast.countdown(page.offer.expires_at))
        }
    }
}
