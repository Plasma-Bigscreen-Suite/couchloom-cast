pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// T19 AirPlay guide for iPhone, iPad and Mac: one line each on mirroring, music, videos from an app
// and links (which AirPlay cannot carry). The TV is called available only when the receiver says
// phones can find it, with who may use it; otherwise the screen says what is wrong and Receiver
// settings fixes it.
BigscreenUI.Page {
    id: page
    objectName: "airplayPage"
    readonly property string screenName: "airplay"
    readonly property string screenId: "T19"
    readonly property string tvName: airplay.airplay.name || (cast.snapshot.settings || {})["tv.name"] || (cast.snapshot.tv || {}).name || ""

    AirPlayStatus { id: airplay }

    padding: 0
    background: SetupBackground {}

    TopBar { x: 64; y: 37; width: parent.width - 128 }

    ColumnLayout {
        x: 90
        y: 142
        width: 580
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
        Repeater {
            model: [
                { name: "mirror", icon: "monitor-symbolic",
                  text: i18n("Show your screen: open Control Center, Screen Mirroring, then choose %1.", page.tvName) },
                { name: "music", icon: "music-note-16th-symbolic",
                  text: i18n("Play music: tap AirPlay in the music app, then choose this TV.") },
                { name: "video", icon: "media-playback-start-symbolic",
                  text: i18n("Play a video: tap AirPlay in the YouTube app. Netflix and other protected apps cannot send theirs.") },
                { name: "links", icon: "internet-services-symbolic",
                  text: i18n("Share a link: use the Shortcut or the web app. Set “Browser address” in TV preferences first.") }
            ]
            delegate: InfoLine {
                required property var modelData
                required property int index
                objectName: "airplay_" + modelData.name
                Layout.fillWidth: true
                Layout.topMargin: index === 0 ? 28 : 18
                iconName: modelData.icon
                text: modelData.text
                pixelSize: Theme.body
                bold: false
            }
        }
        RowLayout {
            Layout.topMargin: 40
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
            color: airplay.ready ? Theme.mint : Theme.secondary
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
            text: airplay.problem !== "" ? airplay.problem
                  : airplay.ready ? i18n("Available on this Wi-Fi network")
                  : i18n("AirPlay is off on this TV. Turn it on in Receiver settings.")
            color: airplay.ready || airplay.starting ? Theme.secondary : Theme.warning
            font.pixelSize: 18
            wrapMode: Text.Wrap
        }
        BigscreenUI.Label {
            objectName: "airplayAccessLine"
            Layout.fillWidth: true
            Layout.topMargin: 8
            visible: airplay.ready && text !== ""
            horizontalAlignment: Text.AlignHCenter
            text: airplay.accessText
            color: Theme.secondary
            font.pixelSize: 18
            wrapMode: Text.Wrap
        }
    }
}
