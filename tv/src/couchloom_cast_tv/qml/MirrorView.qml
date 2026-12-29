pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.bigscreen.ui as BigscreenUI

// T12 Screen mirror: a phone's screen, full screen. The picture is the mirror player's own window
// under this surface; it fits, centres and letterboxes the picture itself, so nothing here depends
// on the picture's size and turning the phone changes nothing. This view is the clear pane over it
// that holds the remote's keys for the whole session:
//
//   OK      shows the controls, and hides them again (focus starts on Hide controls);
//   D-pad   moves between the controls; while they are hidden it does nothing;
//   Back    closes the connection details, else asks whether to stop.
//
// The controls go away by themselves after `hideAfter`. Until the first picture (and again if the
// player has to start over, and after the background) the pane is black, so what is behind never shows.
//
// An AirPlay session (mirror.kind "airplay") is drawn by UxPlay, which says nothing about the size
// of the picture and measures nothing: its picture counts as shown, and there are no details.
FocusScope {
    id: view
    objectName: "mirrorView"
    readonly property string screenId: "T12"
    property var mirror: ({})
    property Item surface
    readonly property var sender: mirror.sender || {}
    readonly property string device: sender.device || sender.name || i18n("A phone")
    readonly property bool airplay: mirror.kind === "airplay"
    readonly property bool video: mirror.content === "video"    // AirPlay: one video, not the screen
    readonly property string stopText: video ? i18n("Stop video") : i18n("Stop mirroring")
    readonly property bool live: mirror.state === "live" && (airplay || mirror.width > 0)   // the player has its window
                                 && !resuming
    // back from the background: the phone may take a while to send again
    readonly property bool resuming: mirror.resuming === true

    // the phone sends nothing any more; the session ends by itself when the connection is given up
    readonly property bool stalled: live && mirror.stalled === true

    property bool controls: false       // the temporary controls are up
    property bool details: false        // with the connection details, asked for by the person
    property int hideAfter: 3000

    function resetFocus(): void {
        (controls ? hideButton : keys).forceActiveFocus()
    }
    function wake(): void {             // the person does something: the controls stay a little longer
        if (idle.running)
            idle.restart()
    }
    function show(): void {
        controls = true
        resetFocus()
    }
    function hide(): void {
        controls = false
        details = false
        resetFocus()
    }
    function stop(): void { surface.stopMirror(false) }

    onLiveChanged: if (live && !confirm.visible) show()
    onStalledChanged: if (stalled && !confirm.visible) show()
    Component.onCompleted: live ? show() : resetFocus()

    Timer {
        id: idle
        interval: view.hideAfter
        running: view.controls && !view.details && !view.stalled && !confirm.visible
        onTriggered: view.hide()
    }

    BigscreenUI.BackHandler.enabled: !confirm.visible
    BigscreenUI.BackHandler.onActivated: {
        if (view.details) {
            view.details = false
            detailsButton.forceActiveFocus()
        } else {
            confirm.ask(view.controls ? hideButton : keys)
        }
    }

    // Whatever the controls don't use ends here: OK brings them up, the D-pad goes nowhere. Volume
    // and the other keys are left alone.
    Keys.onPressed: event => {
        const ok = [Qt.Key_Return, Qt.Key_Enter, Qt.Key_Select].indexOf(event.key) >= 0
        const dpad = [Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down].indexOf(event.key) >= 0
        if (!ok && !dpad)
            return
        event.accepted = true
        if (view.controls)
            view.wake()
        else if (ok && !event.isAutoRepeat)
            view.show()
    }
    Item {
        id: keys
        objectName: "mirrorKeys"
        focus: true
        Accessible.role: Accessible.Pane
        Accessible.name: i18n("Screen mirroring from %1. OK shows the controls.", view.device)
    }

    // Fixture mode only: a still stands in for the phone's picture, fitted as the player fits it.
    Rectangle {
        objectName: "mirrorStandIn"
        anchors.fill: parent
        visible: cast.fixtureMode
        color: "black"
        ArtImage {
            readonly property real fit: view.mirror.width > 0 && view.mirror.height > 0
                                        ? Math.min(view.width / view.mirror.width, view.height / view.mirror.height) : 0
            objectName: "mirrorStandInPicture"
            anchors.centerIn: parent
            width: fit > 0 ? view.mirror.width * fit : parent.width
            height: fit > 0 ? view.mirror.height * fit : parent.height
            radius: 0
            color: "black"
            ref: cast.snapshot._mirror_frame || null
        }
    }

    Rectangle {
        objectName: "mirrorCover"
        anchors.fill: parent
        visible: !view.live
        color: "black"
        Column {
            anchors.centerIn: parent
            spacing: 18
            BigscreenUI.BusyIndicator {
                anchors.horizontalCenter: parent.horizontalCenter
                visible: cast.awake
                running: !view.live
            }
            BigscreenUI.Label {
                objectName: "mirrorConnecting"
                anchors.horizontalCenter: parent.horizontalCenter
                text: view.resuming ? i18n("Waiting for the screen of %1…", view.device)
                                    : i18n("Connecting to %1…", view.device)
                color: Theme.secondary
                font.pixelSize: Theme.body
            }
        }
    }

    Item {
        id: overlay
        objectName: "mirrorControls"
        anchors.fill: parent
        opacity: view.controls ? 1 : 0
        visible: opacity > 0
        Behavior on opacity { NumberAnimation { duration: Theme.quick } }

        DecisionPanel {
            id: card
            objectName: "mirrorCard"
            x: 62
            y: parent.height - 61 - height
            width: Math.min(760, parent.width - 124)
            height: column.implicitHeight + 58
        }
        ColumnLayout {
            id: column
            x: card.x + 29
            y: card.y + 29
            width: card.width - 58
            spacing: 0
            InfoLine {
                iconName: "monitor-symbolic"
                pixelSize: 17
                color: Theme.mint
                text: view.video ? i18n("AirPlay video") : view.airplay ? i18n("AirPlay screen mirroring")
                      : i18n("Screen mirroring")
            }
            BigscreenUI.Label {
                objectName: "mirrorTitle"
                Layout.fillWidth: true
                Layout.topMargin: 12
                text: view.device
                color: Theme.text
                font.pixelSize: Theme.heading
                font.weight: Font.Bold
                elide: Text.ElideRight
                Accessible.role: Accessible.Heading
            }
            InfoLine {
                objectName: "mirrorAudio"
                readonly property bool playing: view.mirror.audio === "playing"
                Layout.fillWidth: true
                Layout.topMargin: 8
                visible: text !== ""      // a receiver that doesn't share sound says nothing about it
                iconName: playing ? "audio-volume-high-symbolic" : "audio-volume-muted-symbolic"
                iconColor: playing ? Theme.mint : Theme.secondary
                color: Theme.secondary
                pixelSize: 18
                bold: false
                text: ({ playing: i18n("Sound plays on this TV"),
                         off: view.resuming ? "" : i18n("Sound stays on the phone"),     // it is not known yet
                         unavailable: i18n("Sound isn’t available") })[view.mirror.audio] || ""
            }
            InfoLine {
                objectName: "mirrorStalled"
                Layout.fillWidth: true
                Layout.topMargin: 8
                visible: view.stalled
                iconName: "network-disconnect-symbolic"
                iconColor: Theme.warning
                color: Theme.warning
                pixelSize: 18
                bold: false
                text: i18n("The phone has stopped sending its screen")
            }
            MirrorDetails {
                id: detailsPanel
                Layout.fillWidth: true
                Layout.topMargin: 22
                visible: view.details
                mirrorId: view.mirror.mirror_id || ""
            }
            RowLayout {
                Layout.topMargin: 28
                spacing: 22
                BigscreenUI.KeyNavigationGroup.orientation: Qt.Horizontal
                CastButton {
                    id: hideButton
                    objectName: "hideControls"
                    primary: true
                    text: i18n("Hide controls")
                    onClicked: view.hide()
                    onActiveFocusChanged: view.wake()
                }
                CastButton {
                    id: detailsButton
                    objectName: "connectionDetails"
                    visible: !view.airplay
                    text: view.details ? i18n("Hide details") : i18n("Connection details")
                    onClicked: view.details = !view.details
                    onActiveFocusChanged: view.wake()
                }
                CastButton {
                    objectName: "stopMirroring"
                    iconName: "media-playback-stop-symbolic"
                    text: view.stopText
                    onClicked: view.stop()
                    onActiveFocusChanged: view.wake()
                }
            }
        }
    }

    ConfirmDialog {
        id: confirm
        objectName: "stopMirroringConfirm"
        title: view.video ? i18n("Stop the video from %1?", view.device) : i18n("Stop mirroring %1?", view.device)
        message: view.video ? i18n("The video stops, and the phone is disconnected from this TV.")
                            : i18n("The phone’s screen stops showing on this TV.")
        confirmText: view.stopText
        onConfirmed: view.stop()
    }
}
