pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// T01 Welcome: first run. Full-bleed artwork with a left scrim, the wordmark and clock, the
// editable room name, Pair a phone (focused) and Set up later (enters T02).
BigscreenUI.Page {
    id: page
    objectName: "welcomePage"
    readonly property string screenName: "welcome"
    readonly property string screenId: "T01"
    readonly property var snap: cast.snapshot
    readonly property string roomName: (snap.settings || {})["tv.name"] || (snap.tv || {}).name || ""
    // Production starts without sample pictures; only a fixture names one.
    readonly property var backdrop: snap._backdrop || null

    background: Item {
        BigscreenUI.AmbientBackground {
            anchors.fill: parent
            visible: !page.backdrop
            color: Theme.canvas
            tint: Theme.palette ? "#2C8C9A" : Theme.mint
            intensity: 0.3
        }
        Image {
            anchors.fill: parent
            visible: !!page.backdrop
            source: page.backdrop ? cast.art(page.backdrop) : ""
            fillMode: Image.PreserveAspectCrop
            asynchronous: true
        }
        Rectangle {  // the left scrim
            anchors.fill: parent
            visible: !!page.backdrop
            gradient: Gradient {
                orientation: Gradient.Horizontal
                GradientStop { position: 0.0; color: Theme.alpha(Theme.canvas, 0.94) }
                GradientStop { position: 0.36; color: Theme.alpha(Theme.canvas, 0.78) }
                GradientStop { position: 0.62; color: Theme.alpha(Theme.canvas, 0.15) }
                GradientStop { position: 1.0; color: Theme.alpha(Theme.canvas, 0.0) }
            }
        }
    }

    TopBar { x: 64; y: 37; width: parent.width - 128; showRoom: false }

    ColumnLayout {
        x: 78
        y: 220
        width: 560
        spacing: 0
        BigscreenUI.Label {
            Layout.fillWidth: true
            text: i18n("Set up this TV")
            color: Theme.text
            font.pixelSize: Theme.display
            font.weight: Font.Bold
            font.letterSpacing: -1
            wrapMode: Text.Wrap
            Accessible.role: Accessible.Heading
        }
        BigscreenUI.Label {
            Layout.fillWidth: true
            Layout.topMargin: 26
            text: i18n("Pair your phone to send videos, music and photos over your home network.")
            color: Theme.text
            opacity: 0.9
            font.pixelSize: 24
            lineHeight: 1.15
            wrapMode: Text.Wrap
        }
        CastButton {
            id: roomButton
            objectName: "roomNameButton"
            Layout.topMargin: 34
            Layout.leftMargin: -14
            flat: true
            implicitHeight: 48
            leftPadding: 14
            rightPadding: 14
            text: page.roomName
            Accessible.name: i18n("Room name, %1. Change it", page.roomName)
            KeyNavigation.down: pairButton
            onClicked: renameDialog.ask(page.roomName, roomButton)
            contentItem: RowLayout {
                spacing: 14
                Kirigami.Icon {
                    source: "tv-symbolic"
                    implicitWidth: 26; implicitHeight: 26
                    color: Theme.mint; isMask: true
                }
                BigscreenUI.Label {
                    text: page.roomName
                    color: Theme.text
                    font.pixelSize: 22
                    font.weight: Font.Bold
                }
                Kirigami.Icon {
                    Layout.leftMargin: 12
                    source: "document-edit-symbolic"
                    implicitWidth: 22; implicitHeight: 22
                    color: Theme.secondary; isMask: true
                }
            }
        }
        RowLayout {
            Layout.topMargin: 38
            spacing: 34
            BigscreenUI.KeyNavigationGroup.orientation: Qt.Horizontal
            KeyNavigation.up: roomButton
            CastButton {
                id: pairButton
                objectName: "pairButton"
                focus: true
                primary: true
                iconName: "view-barcode-qr-symbolic"
                text: i18n("Pair a phone")
                KeyNavigation.up: roomButton
                onClicked: page.Window.window.open("pair")
            }
            CastButton {
                objectName: "laterButton"
                flat: true
                text: i18n("Set up later")
                KeyNavigation.up: roomButton
                onClicked: {
                    cast.send("settings.set", { key: "setup.done", value: true })
                    page.Window.window.closeTop()
                }
            }
        }
    }

    TextDialog {
        id: renameDialog
        objectName: "renameDialog"
        label: i18n("Name this TV")
        placeholder: i18n("Living room")
        onSaved: (value) => cast.send("tv.rename", { name: value })
    }
}
