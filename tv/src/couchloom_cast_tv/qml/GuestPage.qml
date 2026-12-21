pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// T04 Guest access: a distinct guest QR (a browser link, no app), when it ends, how many
// guests are in, Add 30 minutes and End access. An expired invite is disabled and its code
// hidden; guest invites need the browser address, so without one the screen says how to set it.
BigscreenUI.Page {
    id: page
    objectName: "guestPage"
    readonly property string screenName: "guest"
    readonly property string screenId: "T04"
    readonly property var guest: cast.snapshot.guest || {}
    readonly property var invite: guest.invite || null
    readonly property var sessions: guest.sessions || []
    readonly property bool browserReady: !!(cast.snapshot.receiver || {}).browser_origin
    readonly property bool expired: invite !== null && cast.clockText !== "" && cast.secondsUntil(invite.expires_at) <= 0
    readonly property bool active: invite !== null && !expired

    background: SetupBackground {}

    TopBar { x: 64; y: 37; width: parent.width - 128 }

    ColumnLayout {
        x: 92
        y: 176
        width: 600
        spacing: 0
        Eyebrow { text: i18n("Guest access") }
        BigscreenUI.Label {
            Layout.fillWidth: true
            Layout.topMargin: 14
            text: i18n("Invite your guests")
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
            text: page.browserReady
                  ? i18n("Scan to join in a browser. Guests can queue media and ask to play it now.")
                  : i18n("Guests join in a browser, so this TV needs its secure browser address first. "
                         + "Set it in Settings, TV preferences.")
            color: Theme.text
            opacity: 0.88
            font.pixelSize: 24
            lineHeight: 1.15
            wrapMode: Text.Wrap
        }
        ColumnLayout {
            Layout.topMargin: 40
            spacing: 18
            visible: page.browserReady
            InfoLine {
                objectName: "guestEnds"
                iconName: "clock-symbolic"
                text: page.active ? i18n("Access ends at %1", cast.timeOf(page.invite.expires_at))
                      : page.expired ? i18n("This invite has ended")
                      : i18n("Guest access is off")
                color: page.active ? Theme.text : Theme.secondary
            }
            InfoLine {
                objectName: "guestCount"
                iconName: Theme.icon("people")
                visible: page.active
                text: page.sessions.length === 1 ? i18n("1 guest connected")
                                                 : i18n("%1 guests connected", page.sessions.length)
            }
        }
        RowLayout {
            Layout.topMargin: 44
            spacing: 22
            BigscreenUI.KeyNavigationGroup.orientation: Qt.Horizontal
            CastButton {
                objectName: "extendButton"
                visible: page.active
                focus: page.active
                primary: true
                iconName: "list-add-symbolic"
                text: i18n("Add 30 minutes")
                onClicked: cast.send("guest.extend", { minutes: 30 })
            }
            CastButton {
                objectName: "endButton"
                visible: page.active
                iconName: "system-log-out-symbolic"
                text: i18n("End access")
                onClicked: cast.send("guest.end", {})
            }
            CastButton {
                objectName: "startGuestButton"
                visible: !page.active && page.browserReady
                focus: !page.active && page.browserReady
                primary: true
                iconName: "list-add-symbolic"
                text: page.expired ? i18n("New invite") : i18n("Start guest access")
                onClicked: cast.send("guest.open", {})
            }
            CastButton {
                objectName: "guestSettingsButton"
                visible: !page.browserReady
                focus: !page.browserReady
                primary: true
                iconName: "configure-symbolic"
                text: i18n("Open TV preferences")
                onClicked: {
                    page.Window.window.openSettings(3)
                }
            }
        }
    }

    ColumnLayout {
        x: 824
        y: 181
        spacing: 26
        visible: page.browserReady
        QrPanel {
            objectName: "guestQr"
            text: page.active ? page.invite.url : ""
            expired: page.expired
            busy: false
            label: i18n("Guest invite for this TV")
            BigscreenUI.Label {
                anchors.centerIn: parent
                width: parent.width - 60
                visible: page.invite === null
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                text: i18n("Start guest access to show an invite")
                color: "#1C2630"
                font.pixelSize: Theme.body
            }
        }
        InfoLine {
            Layout.alignment: Qt.AlignHCenter
            iconName: "internet-services-symbolic"
            iconColor: Theme.secondary
            color: Theme.secondary
            pixelSize: Theme.body
            bold: false
            text: i18n("No app required")
        }
    }
}
