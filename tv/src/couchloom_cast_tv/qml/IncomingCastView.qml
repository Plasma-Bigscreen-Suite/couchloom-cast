pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// T05 Incoming cast: someone (a guest, or a phone whose rule is "ask") wants to play something
// over what is on. Focus starts on the receiver's default for this request (Add to queue unless it
// says play now); Back declines. The receiver applies the default itself if nobody answers.
// A phone that wants to show its screen or play over AirPlay cannot wait in the queue: its default
// is to decline, and the choice is to allow it or not.
FocusScope {
    id: view
    objectName: "incomingCast"
    readonly property string screenId: "T05"
    property var request: ({})
    property Item surface
    readonly property var media: request.media || {}
    readonly property var sender: request.sender || {}
    readonly property bool cannotWait: request.default_action === "decline"
    // Play now ends an earlier cast; a film that nobody cast, or what a phone's screen covers, only pauses.
    readonly property var current: cast.snapshot.now_playing || null
    readonly property bool replaces: !cannotWait && current !== null && request.will_pause
                                     === (current.private ? "something private" : (current.media || {}).title)

    function resetFocus(): void {
        (cannotWait ? declineButton : request.default_action === "play_now" ? playButton : queueButton).forceActiveFocus()
    }
    function decide(decision: string): void {
        surface.decide("request.decide", { request_id: request.request_id, decision: decision })
    }

    Component.onCompleted: resetFocus()
    BigscreenUI.BackHandler.enabled: true
    BigscreenUI.BackHandler.onActivated: view.decide("decline")

    DecisionPanel {
        id: card
        x: 62
        y: parent.height - 61 - height
        width: Math.min(642, parent.width - 124)
        height: column.implicitHeight + 58
    }

    ColumnLayout {
        id: column
        x: card.x + 29
        y: card.y + 29
        width: card.width - 58
        spacing: 0
        RowLayout {
            spacing: 31
            Layout.fillWidth: true
            ArtImage {
                ref: view.media.artwork || null
                placeholderIcon: "media-playback-start-symbolic"
                Layout.preferredWidth: 119
                Layout.preferredHeight: 89
                radius: 9
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 4
                InfoLine {
                    iconName: "tv-symbolic"
                    pixelSize: 17
                    color: Theme.mint
                    text: view.sender.role === "guest" ? i18n("%1 · Guest", view.sender.name || "")
                                                       : (view.sender.device || view.sender.name || "")
                }
                BigscreenUI.Label {
                    objectName: "incomingTitle"
                    Layout.fillWidth: true
                    Layout.topMargin: 6
                    text: view.cannotWait ? i18n("Allow %1?", view.media.title || i18n("this"))
                                          : i18n("Play %1?", view.media.title || i18n("this"))
                    color: Theme.text
                    font.pixelSize: Theme.heading
                    font.weight: Font.Bold
                    elide: Text.ElideRight
                    maximumLineCount: 2
                    wrapMode: Text.Wrap
                    Accessible.role: Accessible.Heading
                }
                BigscreenUI.Label {
                    objectName: "incomingEffect"
                    Layout.fillWidth: true
                    text: view.replaces ? i18n("This will replace %1.", view.request.will_pause)
                          : view.request.will_pause ? i18n("This will pause %1.", view.request.will_pause)
                          : i18n("On %1", (view.request.player || {}).name || i18n("this TV"))
                    color: Theme.secondary
                    font.pixelSize: 18
                    elide: Text.ElideRight
                }
                BigscreenUI.Label {
                    objectName: "incomingNote"
                    Layout.fillWidth: true
                    visible: text !== ""
                    text: view.request.note || ""
                    color: Theme.secondary
                    font.pixelSize: 18
                    wrapMode: Text.Wrap
                }
            }
        }
        RowLayout {
            Layout.topMargin: 28
            spacing: 22
            BigscreenUI.KeyNavigationGroup.orientation: Qt.Horizontal
            CastButton {
                id: queueButton
                objectName: "queueButton"
                visible: !view.cannotWait
                primary: true
                iconName: "media-playlist-append-symbolic"
                text: i18n("Add to queue")
                onClicked: view.decide("queue")
            }
            CastButton {
                id: playButton
                objectName: "playNowButton"
                iconName: "media-playback-start-symbolic"
                text: view.cannotWait ? i18n("Allow") : i18n("Play now")
                onClicked: view.decide("play_now")
            }
            CastButton {
                id: declineButton
                objectName: "declineButton"
                flat: true
                text: i18n("Decline")
                onClicked: view.decide("decline")
            }
        }
    }
}
