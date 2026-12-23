pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.bigscreen.ui as BigscreenUI

// T26 Set up an iPhone: one code opens the web app's iPhone steps (pairing, Add to Home Screen), the
// other installs the Shortcut that adds this TV to the share sheet, once its link is set.
BigscreenUI.Page {
    id: page
    objectName: "browserPhonePage"
    readonly property string screenName: "browserPhone"
    readonly property string screenId: "T26"
    readonly property var browser: cast.snapshot.browser || {}
    readonly property var phone: browser.phone || {}

    padding: 0
    background: SetupBackground {}

    TopBar { x: 64; y: 37; width: parent.width - 128 }

    ColumnLayout {
        x: 90
        y: 176
        width: 440
        spacing: 0
        Eyebrow { text: i18n("iPhone and iPad") }
        BigscreenUI.Label {
            Layout.fillWidth: true
            Layout.topMargin: 18
            text: i18n("Set up an iPhone")
            color: Theme.text
            font.pixelSize: Theme.title - 4
            font.weight: Font.Bold
            font.letterSpacing: -1
            wrapMode: Text.Wrap
            Accessible.role: Accessible.Heading
        }
        BigscreenUI.Label {
            Layout.fillWidth: true
            Layout.topMargin: 24
            text: i18n("1. Scan the first code with the Camera app. Pair, then add the page to the Home Screen.")
            color: Theme.text
            opacity: 0.9
            font.pixelSize: 21
            lineHeight: 1.2
            wrapMode: Text.Wrap
        }
        BigscreenUI.Label {
            objectName: "shortcutText"
            Layout.fillWidth: true
            Layout.topMargin: 20
            text: page.phone.shortcut_url
                  ? i18n("2. Scan the second code to add the Shortcut. Then share a link from any app to this TV.")
                  : i18n("2. To share links from any app, build the Shortcut once; the page shows how.")
            color: Theme.text
            opacity: 0.9
            font.pixelSize: 21
            lineHeight: 1.2
            wrapMode: Text.Wrap
        }
        BigscreenUI.Label {
            objectName: "phoneProblem"
            Layout.fillWidth: true
            Layout.topMargin: 20
            visible: page.browser.state === "problem"
            text: i18n("The last test found a problem, so this may not work yet.")
            color: Theme.warning
            font.pixelSize: Theme.meta + 1
            wrapMode: Text.Wrap
        }
        CastButton {
            objectName: "phoneDone"
            Layout.topMargin: 40
            focus: true
            primary: true
            iconName: "dialog-ok-symbolic"
            text: i18n("Done")
            onClicked: page.Window.window.closeTop()
        }
    }

    RowLayout {
        x: 590
        y: 206
        width: 610
        spacing: 30
        ColumnLayout {
            spacing: 16
            QrPanel {
                objectName: "phoneQr"
                implicitWidth: 290
                implicitHeight: 290
                text: page.phone.setup_url || ""
                label: i18n("Opens the web app’s iPhone steps")
            }
            BigscreenUI.Label {
                Layout.preferredWidth: 290
                horizontalAlignment: Text.AlignHCenter
                text: i18n("1. Web app")
                color: Theme.text
                font.pixelSize: Theme.body
                font.weight: Font.DemiBold
            }
        }
        ColumnLayout {
            visible: !!page.phone.shortcut_url
            spacing: 16
            QrPanel {
                objectName: "shortcutQr"
                implicitWidth: 290
                implicitHeight: 290
                text: page.phone.shortcut_url || ""
                label: i18n("Installs the Shortcut")
            }
            BigscreenUI.Label {
                Layout.preferredWidth: 290
                horizontalAlignment: Text.AlignHCenter
                text: i18n("2. Shortcut")
                color: Theme.text
                font.pixelSize: Theme.body
                font.weight: Font.DemiBold
            }
        }
        Item { Layout.fillWidth: true }
    }
}
