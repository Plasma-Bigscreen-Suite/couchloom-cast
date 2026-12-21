pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import QtQuick.Shapes
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// T12 Screen mirror: a visible live session from a phone. The phone's picture is drawn by the
// mirror sink (media/, an mpv window under this surface); this view frames it at the phone's
// aspect ratio, says whose screen it is and keeps Stop mirroring one press away. Back asks
// before stopping, so a stray press doesn't end someone's session.
FocusScope {
    id: view
    objectName: "mirrorView"
    readonly property string screenId: "T12"
    property var mirror: ({})
    property Item surface
    readonly property var sender: mirror.sender || {}
    readonly property real aspect: (mirror.width > 0 && mirror.height > 0) ? mirror.width / mirror.height : 9 / 16

    // the picture's place: as tall as the screen allows, centred, at the phone's aspect ratio
    readonly property real frameHeight: Math.max(0, Math.min(height - 70, (width * 0.5) / Math.max(0.1, aspect)))
    readonly property rect frame: Qt.rect((width - frameHeight * aspect) / 2, (height - frameHeight) / 2,
                                          frameHeight * aspect, frameHeight)

    function resetFocus(): void { stopButton.forceActiveFocus() }
    Component.onCompleted: resetFocus()
    BigscreenUI.BackHandler.enabled: !confirm.visible
    BigscreenUI.BackHandler.onActivated: confirm.ask(stopButton)

    // The backdrop around the picture, drawn in four bands so the picture's place stays clear for
    // the mirror sink underneath.
    Repeater {
        model: [
            Qt.rect(0, 0, view.width, view.frame.y),
            Qt.rect(0, view.frame.y + view.frame.height, view.width, view.height - view.frame.y - view.frame.height),
            Qt.rect(0, view.frame.y, view.frame.x, view.frame.height),
            Qt.rect(view.frame.x + view.frame.width, view.frame.y, view.width - view.frame.x - view.frame.width, view.frame.height)
        ]
        delegate: Item {
            required property rect modelData
            x: modelData.x; y: modelData.y; width: modelData.width; height: modelData.height
            clip: true
            Shape {
                x: -parent.x; y: -parent.y; width: view.width; height: view.height
                ShapePath {
                    strokeWidth: -1
                    fillGradient: RadialGradient {
                        centerX: view.width * 0.42; centerY: view.height * 0.5
                        centerRadius: view.width * 0.62
                        focalX: centerX; focalY: centerY
                        GradientStop { position: 0; color: Theme.palette ? "#11403F" : Theme.raised }
                        GradientStop { position: 1; color: Theme.palette ? "#070B10" : Theme.canvas }
                    }
                    startX: 0; startY: 0
                    PathLine { x: view.width; y: 0 }
                    PathLine { x: view.width; y: view.height }
                    PathLine { x: 0; y: view.height }
                    PathLine { x: 0; y: 0 }
                }
            }
        }
    }

    // Fixture mode only: a still stands in for the phone's live picture.
    Rectangle {
        objectName: "mirrorStandIn"
        visible: cast.fixtureMode
        x: view.frame.x; y: view.frame.y; width: view.frame.width; height: view.frame.height
        color: "#05080C"
        ArtImage {
            anchors.centerIn: parent
            width: parent.width
            height: parent.width
            radius: 0
            ref: cast.snapshot._mirror_frame || null
        }
    }

    Rectangle {
        objectName: "mirrorFrame"
        x: view.frame.x - 1; y: view.frame.y - 1
        width: view.frame.width + 2; height: view.frame.height + 2
        radius: 14
        color: "transparent"
        border.width: 2
        border.color: Theme.alpha(Theme.text, 0.14)
    }

    ColumnLayout {
        x: 72
        width: view.frame.x - 72 - 40
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 99
        spacing: 0
        InfoLine {
            iconName: "monitor-symbolic"
            pixelSize: 20
            text: i18n("Screen mirroring")
        }
        BigscreenUI.Label {
            objectName: "mirrorTitle"
            Layout.fillWidth: true
            Layout.topMargin: 26
            text: view.sender.device || view.sender.name || i18n("A phone")
            color: Theme.text
            font.pixelSize: 40
            font.weight: Font.Bold
            font.letterSpacing: -1
            wrapMode: Text.Wrap
            maximumLineCount: 2
            elide: Text.ElideRight
            Accessible.role: Accessible.Heading
        }
        BigscreenUI.Label {
            Layout.fillWidth: true
            Layout.topMargin: 6
            visible: view.mirror.state !== "live"
            text: view.mirror.state === "connecting" ? i18n("Connecting…") : i18n("Waiting for the picture…")
            color: Theme.secondary
            font.pixelSize: Theme.body
        }
        CastButton {
            id: stopButton
            objectName: "stopMirroring"
            Layout.topMargin: 36
            iconName: "media-playback-stop-symbolic"
            text: i18n("Stop mirroring")
            onClicked: view.surface.decide("mirror.stop", { mirror_id: view.mirror.mirror_id })
        }
    }

    ConfirmDialog {
        id: confirm
        objectName: "stopMirroringConfirm"
        title: i18n("Stop mirroring %1?", view.sender.device || view.sender.name || "")
        message: i18n("The phone’s screen stops showing on this TV.")
        confirmText: i18n("Stop mirroring")
        onConfirmed: view.surface.decide("mirror.stop", { mirror_id: view.mirror.mirror_id })
    }
}
