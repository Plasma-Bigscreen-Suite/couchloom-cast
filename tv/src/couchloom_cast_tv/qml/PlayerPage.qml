pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import QtQuick.Templates as T
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// T06 Direct player: KDE Bigscreen UI's PlayerOverlay over the picture of Couchloom Cast's own
// player. The picture itself is drawn by the direct player (media/, an mpv window); this view is
// only the chrome, bound to what the receiver says the player can do: positions are converted
// once in the model (wire seconds <-> milliseconds), seeking is offered only with the `seek`
// capability, and live media show a Live badge instead of a time to seek to. External apps'
// player views (Stremio TV, VacuumTube, Couchside) never get this overlay.
BigscreenUI.Page {
    id: page
    objectName: "playerPage"
    readonly property string screenName: "player"
    readonly property string screenId: "T06"
    readonly property var np: cast.snapshot.now_playing || null
    readonly property var media: np ? np.media || {} : {}
    readonly property var volume: np ? np.volume || {} : {}
    readonly property bool ours: !!np && (np.player || {}).id === "direct"

    padding: 0
    background: Rectangle {
        color: "black"
        // Fixture mode only: the artwork stands in for the video picture.
        ArtImage {
            objectName: "playerStandIn"
            anchors.fill: parent
            visible: cast.fixtureMode
            radius: 0
            color: "black"
            placeholderIcon: ""
            ref: page.media.artwork || null
        }
    }

    BigscreenUI.PlayerOverlay {
        id: overlay
        objectName: "playerOverlay"
        anchors.fill: parent
        focus: true
        visible: !!page.np
        overline: page.np ? ((page.np.sender || {}).device || (page.np.sender || {}).name || "") : ""
        title: page.media.title || ""
        metadata: (page.media.subtitle || "").split(" · ")
        position: cast.positionMs
        duration: cast.seekable ? cast.durationMs : 0
        playing: cast.playing
        busy: !!page.np && (page.np.status === "loading" || page.np.status === "buffering")
        hasPrevious: cast.can("previous")
        hasNext: cast.can("next")
        seekStep: 10000

        onPlayPauseRequested: cast.control(cast.playing ? "pause" : "play", null)
        onSeekRequested: (position) => {
            if (cast.seekable)
                cast.seekMs(position)
            else
                page.Window.window.notify(i18n("This is live, so it can’t be skipped through."), "media-record-symbolic")
        }
        onPreviousRequested: cast.control("previous", null)
        onNextRequested: cast.control("next", null)

        actions: [
            Kirigami.Action {
                text: i18n("Captions")
                icon.name: "media-view-subtitles-symbolic"
                visible: cast.can("captions")
                onTriggered: cast.control("captions", null)
            },
            Kirigami.Action {
                text: i18n("Queue")
                icon.name: "media-playlist-append-symbolic"
                onTriggered: {
                    page.Window.window.closeTop()
                    page.Window.window.section(1)
                }
            },
            Kirigami.Action {
                text: i18n("More")
                icon.name: "overflow-menu-symbolic"
                onTriggered: more.open()
            }
        ]
    }

    // Live media: the receiver offers no seek, so the overlay's time row says Live instead.
    Rectangle {
        objectName: "liveBadge"
        visible: !!page.np && cast.live && overlay.shown
        x: 64
        y: page.height - 44 - 56 - 30 - 38 - 14
        width: liveRow.implicitWidth + 28
        height: 34
        radius: 17
        color: Theme.alpha(Theme.canvas, 0.85)
        border.color: Theme.warning
        border.width: 1
        StatusDot {
            id: liveRow
            anchors.centerIn: parent
            text: i18n("Live")
            color: Theme.warning
        }
    }

    BigscreenUI.PlaceholderMessage {
        objectName: "playerEmpty"
        anchors.centerIn: parent
        width: parent.width * 0.6
        visible: !page.np
        iconName: "media-playback-stop-symbolic"
        text: i18n("Nothing is playing")
        explanation: i18n("Cast from a phone to play here.")
        helpfulAction: Kirigami.Action {
            text: i18n("Back to Home")
            icon.name: "go-home-symbolic"
            onTriggered: page.Window.window.closeTop()
        }
    }

    // More: stop and the volume this player allows (absolute, relative or none).
    BigscreenUI.ContextDrawer {
        id: more
        objectName: "playerMore"
        openFocusItem: moreActions
        background: Rectangle { color: Theme.palette ? "#111821" : Theme.raised }
        onAboutToHide: overlay.forceActiveFocus()
        header: BigscreenUI.ContextDrawerHeader {
            title: page.media.title || ""
            subtitle: page.volume.target ? i18n("Sound: %1", page.volume.target) : ""
            iconSource: "media-playback-start-symbolic"
        }
        content: ColumnLayout {
            id: moreActions
            spacing: 6
            BigscreenUI.KeyNavigationGroup.orientation: Qt.Vertical
            onActiveFocusChanged: if (activeFocus) stopRow.forceActiveFocus()
            readonly property bool hasVolume: page.volume.mode === "absolute" || page.volume.mode === "relative"
            CastRow {
                id: stopRow
                objectName: "stopPlayback"
                Layout.fillWidth: true
                iconName: "media-playback-stop-symbolic"
                text: i18n("Stop")
                chevron: false
                enabled: cast.can("stop")
                onClicked: { cast.control("stop", null); more.close(); page.Window.window.closeTop() }
            }
            CastRow {
                objectName: "volumeUp"
                Layout.fillWidth: true
                visible: moreActions.hasVolume
                iconName: "audio-volume-high-symbolic"
                text: i18n("Volume up")
                value: page.volume.mode === "absolute" ? Math.round((page.volume.level || 0) * 100) + "%" : ""
                chevron: false
                onClicked: cast.control("volume_up", null)
            }
            CastRow {
                objectName: "volumeDown"
                Layout.fillWidth: true
                visible: moreActions.hasVolume
                iconName: "audio-volume-low-symbolic"
                text: i18n("Volume down")
                chevron: false
                onClicked: cast.control("volume_down", null)
            }
            CastRow {
                objectName: "mute"
                Layout.fillWidth: true
                visible: moreActions.hasVolume
                iconName: page.volume.muted ? "audio-volume-muted-symbolic" : "audio-volume-medium-symbolic"
                text: page.volume.muted ? i18n("Unmute") : i18n("Mute")
                chevron: false
                onClicked: cast.control(page.volume.muted ? "unmute" : "mute", null)
            }
            BigscreenUI.Label {
                Layout.fillWidth: true
                Layout.margins: 12
                visible: !moreActions.hasVolume
                text: i18n("Volume is set on the TV itself for this player.")
                color: Theme.secondary
                font.pixelSize: Theme.meta
                wrapMode: Text.Wrap
            }
            CastRow {
                objectName: "closeMore"
                Layout.fillWidth: true
                iconName: "window-close-symbolic"
                text: i18n("Close")
                chevron: false
                onClicked: more.close()
            }
        }
    }
}
