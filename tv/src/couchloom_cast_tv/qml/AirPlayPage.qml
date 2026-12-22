pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// T19 AirPlay guide for iPhone and iPad: how to send video or audio and how to mirror the
// whole screen. The TV is called available only when the receiver says its AirPlay receiver is
// on and reachable; otherwise the screen says what is wrong and Receiver settings fixes it.
BigscreenUI.Page {
    id: page
    objectName: "airplayPage"
    readonly property string screenName: "airplay"
    readonly property string screenId: "T19"
    readonly property var airplay: (cast.snapshot.receiver || {}).airplay || {}
    readonly property string tvName: airplay.name || (cast.snapshot.settings || {})["tv.name"] || (cast.snapshot.tv || {}).name || ""
    readonly property bool enabledHere: !!airplay.enabled
    readonly property bool available: enabledHere && !!airplay.reachable

    padding: 0
    background: SetupBackground {}

    TopBar { x: 64; y: 37; width: parent.width - 128 }

    ColumnLayout {
        x: 90
        y: 186
        width: 560
        spacing: 0
        Eyebrow { text: i18n("iPhone and iPad") }
        BigscreenUI.Label {
            Layout.fillWidth: true
            Layout.topMargin: 22
            text: i18n("Use AirPlay")
            color: Theme.text
            font.pixelSize: Theme.title
            font.weight: Font.Bold
            font.letterSpacing: -1
            Accessible.role: Accessible.Heading
        }
        BigscreenUI.Label {
            Layout.fillWidth: true
            Layout.topMargin: 26
            text: i18n("For video or audio, open AirPlay in the app and choose %1.", page.tvName)
            color: Theme.text
            opacity: 0.9
            font.pixelSize: 21
            lineHeight: 1.2
            wrapMode: Text.Wrap
        }
        BigscreenUI.Label {
            Layout.fillWidth: true
            Layout.topMargin: 30
            text: i18n("To show your whole screen, open Control Center and choose Screen Mirroring, then this TV.")
            color: Theme.secondary
            font.pixelSize: 21
            lineHeight: 1.2
            wrapMode: Text.Wrap
        }
        RowLayout {
            Layout.topMargin: 52
            spacing: 22
            BigscreenUI.KeyNavigationGroup.orientation: Qt.Horizontal
            CastButton {
                objectName: "doneButton"
                focus: true
                primary: true
                iconName: "dialog-ok-symbolic"
                text: i18n("Done")
                onClicked: page.Window.window.closeTop()
            }
            CastButton {
                objectName: "receiverSettingsButton"
                iconName: "configure-symbolic"
                text: i18n("Receiver settings")
                onClicked: page.Window.window.openSettings(0)
            }
        }
    }

    ColumnLayout {
        x: 760
        y: 240
        width: 420
        spacing: 0
        AirPlayGlyph {
            objectName: "airplayIcon"
            Layout.alignment: Qt.AlignHCenter
            implicitWidth: 150
            implicitHeight: 136
            color: page.available ? Theme.mint : Theme.secondary
        }
        BigscreenUI.Label {
            Layout.fillWidth: true
            Layout.topMargin: 34
            horizontalAlignment: Text.AlignHCenter
            text: page.tvName
            color: Theme.text
            font.pixelSize: Theme.heading + 2
            font.weight: Font.Bold
            elide: Text.ElideRight
        }
        BigscreenUI.Label {
            objectName: "airplayAvailability"
            Layout.fillWidth: true
            Layout.topMargin: 14
            horizontalAlignment: Text.AlignHCenter
            text: page.available ? i18n("Available on this Wi-Fi network")
                  : page.enabledHere ? i18n("Not reachable right now. Check that the TV is on the same network.")
                  : i18n("AirPlay is off on this TV. Turn it on in Receiver settings.")
            color: page.available ? Theme.secondary : Theme.warning
            font.pixelSize: 18
            wrapMode: Text.Wrap
        }
    }
}
