pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// T02 Receiver home: readiness, the room's name, Pair a phone and Guest access, and the recent
// casts rail (a calm invitation to cast when there is no history).
BigscreenUI.Page {
    id: page
    objectName: "homePage"
    readonly property string screenId: "T02"
    readonly property var snap: cast.snapshot
    readonly property var history: snap.history || []
    readonly property var receiver: snap.receiver || {}
    readonly property real inset: 148 - leftPadding

    background: SectionBackground {
        artwork: page.snap.now_playing ? ((page.snap.now_playing.media || {}).artwork || null)
                                       : (page.history.length > 0 ? page.history[0].artwork : null)
    }

    TopBar {
        x: page.inset
        y: 37
        width: page.availableWidth - page.inset - 64
        showMark: false
        showRoom: false
    }

    ColumnLayout {
        id: hero
        x: page.inset
        y: 140
        width: page.availableWidth - page.inset - 64
        spacing: 0

        StatusDot {
            text: page.receiver.state === "starting" ? i18n("Starting…")
                : page.receiver.state === "degraded" ? i18n("Some services need attention")
                : i18n("Ready to receive")
            color: page.receiver.state === "degraded" ? Theme.warning
                 : page.receiver.state === "starting" ? Theme.lavender : Theme.mint
        }
        BigscreenUI.Label {
            objectName: "roomTitle"
            Layout.fillWidth: true
            Layout.topMargin: 14
            text: (page.snap.tv || {}).name || i18n("This TV")
            color: Theme.text
            font.pixelSize: Theme.display
            font.weight: Font.Bold
            font.letterSpacing: -1
            elide: Text.ElideRight
            Accessible.role: Accessible.Heading
        }
        RowLayout {
            id: actions
            Layout.topMargin: 24
            spacing: 18
            BigscreenUI.KeyNavigationGroup.orientation: Qt.Horizontal
            KeyNavigation.down: recent.count > 0 ? recent : (historyButton.visible ? historyButton : null)
            CastButton {
                id: pairButton
                objectName: "pairButton"
                focus: true
                primary: true
                iconName: "smartphone-symbolic"
                text: i18n("Pair a phone")
                onClicked: page.Window.window.open("pair")
            }
            CastButton {
                objectName: "guestButton"
                iconName: Theme.icon("people")
                text: i18n("Guest access")
                onClicked: page.Window.window.open("guest")
            }
        }
    }

    RowLayout {
        id: recentHeader
        x: page.inset
        y: 420
        width: page.availableWidth - page.inset - 64
        BigscreenUI.Label {
            Layout.fillWidth: true
            text: i18n("Recent casts")
            color: Theme.text
            font.pixelSize: Theme.section
            font.weight: Font.Bold
            Accessible.role: Accessible.Heading
        }
        CastButton {
            id: historyButton
            objectName: "historyButton"
            flat: true
            implicitHeight: 40
            leftPadding: 12
            rightPadding: 12
            text: i18n("View history")
            iconName: ""
            KeyNavigation.down: recent.count > 0 ? recent : null
            KeyNavigation.up: pairButton
            onClicked: page.Window.window.open("history")
            contentItem: RowLayout {
                spacing: 10
                BigscreenUI.Label { text: historyButton.text; color: Theme.secondary; font.pixelSize: Theme.body }
                Kirigami.Icon {
                    source: LayoutMirroring.enabled ? "go-previous-symbolic" : "go-next-symbolic"
                    implicitWidth: 16; implicitHeight: 16; color: Theme.secondary; isMask: true
                }
            }
        }
    }

    BigscreenUI.ContentRail {
        id: recent
        objectName: "recentRail"
        x: 0
        y: 466
        width: page.availableWidth
        height: 220
        visible: count > 0
        leftPadding: page.inset
        rightPadding: 64
        spacing: 20
        model: page.history
        KeyNavigation.up: pairButton
        // KDE Bigscreen UI's MediaCard draws the artwork and focus; its own labels have a fixed
        // light style, so the title (bold) and the secondary line are drawn under it here.
        delegate: FocusScope {
            id: entry
            required property var modelData
            required property int index
            implicitWidth: card.width
            implicitHeight: card.height + labels.implicitHeight + 14
            BigscreenUI.MediaCard {
                id: card
                objectName: "recentCard" + entry.index
                focus: true
                artworkWidth: 251
                artworkHeight: 131
                source: cast.artRevision >= 0 ? cast.art(entry.modelData.artwork) : ""
                placeholderIconName: "media-playback-start-symbolic"
                Accessible.name: [entry.modelData.title, entry.modelData.player].filter(x => !!x).join(", ")
                Kirigami.Theme.highlightColor: Theme.mint
                onClicked: cast.send("history.replay", { history_id: entry.modelData.history_id, action: "play_now" })
            }
            ColumnLayout {
                id: labels
                y: card.height + 12 + (card.activeFocus ? 8 : 0)
                width: card.width
                spacing: 2
                Behavior on y { NumberAnimation { duration: Theme.quick } }
                BigscreenUI.Label {
                    Layout.fillWidth: true
                    text: entry.modelData.title || ""
                    color: Theme.text
                    font.pixelSize: Theme.action
                    font.weight: Font.DemiBold
                    elide: Text.ElideRight
                    Accessible.ignored: true
                }
                BigscreenUI.Label {
                    Layout.fillWidth: true
                    text: [entry.modelData.player, entry.modelData.detail].filter(x => !!x).join(" · ")
                    color: Theme.secondary
                    font.pixelSize: Theme.meta + 1
                    elide: Text.ElideRight
                    Accessible.ignored: true
                }
            }
        }
    }

    // No history: a calm invitation to cast.
    ColumnLayout {
        objectName: "emptyHistory"
        x: page.inset
        y: 470
        width: Math.min(640, page.width - page.inset - 64)
        visible: recent.count === 0
        spacing: 8
        BigscreenUI.Label {
            Layout.fillWidth: true
            text: (page.snap.settings || {})["history.enabled"]
                  ? i18n("Nothing cast yet")
                  : i18n("Nothing cast yet. Cast history is off.")
            color: Theme.text
            font.pixelSize: Theme.action
            font.weight: Font.DemiBold
            wrapMode: Text.Wrap
        }
        BigscreenUI.Label {
            Layout.fillWidth: true
            text: i18n("Share a video, song or photo from a paired phone and it opens here.")
            color: Theme.secondary
            font.pixelSize: Theme.body
            wrapMode: Text.Wrap
        }
    }
}
