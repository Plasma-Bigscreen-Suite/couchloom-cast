pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// T18 Couchside hand-off: music cast to this TV plays in Couchside (through Music Assistant).
// This view says so and hands over: Open Couchside (focused) starts the Couchside app, pause and
// the queue stay one press away. When the music plays but Couchside's screen did not open, it says
// that, and Open Couchside has the receiver try the screen again (never the music). The background and accent come from the album art (Kirigami's
// ImageColors) when the TV preference allows it and the result is legible; otherwise the theme.
BigscreenUI.Page {
    id: page
    objectName: "couchsidePage"
    readonly property string screenName: "couchside"
    readonly property string screenId: "T18"
    readonly property var np: cast.snapshot.now_playing || null
    readonly property var media: np ? np.media || {} : {}
    readonly property string commandId: np && np.command_id || ""
    onCommandIdChanged: cast.followCommand(commandId)
    Component.onDestruction: cast.followCommand("")
    readonly property var partial: np && cast.commandDetail.partial || null
    readonly property bool useArtwork: ((cast.snapshot.settings || {})["artwork.colors"] || "artwork") === "artwork"
                                       && Theme.palette && colors.ready

    // contrast of two colours (WCAG relative luminance)
    function luminance(c: color): real {
        const f = v => v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4)
        return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b)
    }
    function contrast(a: color, b: color): real {
        const la = luminance(a), lb = luminance(b)
        return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05)
    }
    // From the artwork: a warm vivid colour (peach from a red or orange) for the accent and a
    // cool one (violet, blue) for the background, both pushed to a legible lightness; the theme's
    // colours when the accent would not reach 4.5:1 or the TV preference says "theme".
    function pick(warm: bool): color {
        let best = null, score = -1
        for (const entry of (colors.palette || [])) {
            const c = entry.color
            if (entry.ratio < 0.03 || c.hslHue < 0)
                continue
            const hue = c.hslHue * 360
            const isWarm = hue < 60 || hue > 330
            if (isWarm !== warm)
                continue
            const value = c.hslSaturation * Math.sqrt(entry.ratio)
            if (value > score) { score = value; best = c }
        }
        return best || (warm ? colors.highlight : colors.dominant)
    }
    readonly property color warmColor: pick(true)
    readonly property color coolColor: pick(false)
    readonly property color tone: useArtwork ? Qt.hsla(coolColor.hslHue, Math.min(0.55, coolColor.hslSaturation), 0.1, 1)
                                             : Theme.canvas
    readonly property color glow: useArtwork ? Qt.hsla((coolColor.hslHue + warmColor.hslHue) / 2, 0.45, 0.24, 1)
                                             : Theme.alpha(Theme.mint, 0.2)
    readonly property color accent: {
        if (!useArtwork)
            return Theme.mint
        let c = Qt.hsla(warmColor.hslHue, Math.min(1, warmColor.hslSaturation), 0.78, 1)
        for (let i = 0; i < 4 && contrast(c, tone) < 4.5; i++)
            c = Qt.lighter(c, 1.08)
        return contrast(c, tone) >= 4.5 ? c : Theme.mint
    }

    padding: 0
    background: Rectangle {
        color: page.tone
        Behavior on color { ColorAnimation { duration: Theme.panelMs } }
        Rectangle {
            anchors.fill: parent
            gradient: Gradient {
                orientation: Gradient.Horizontal
                GradientStop { position: 0; color: Theme.alpha(Theme.canvas, 0.6) }
                GradientStop { position: 1; color: Theme.alpha(page.glow, 0.9) }
            }
        }
    }

    Kirigami.ImageColors {
        id: colors
        readonly property bool ready: art.status === Image.Ready
        source: art
    }

    TopBar { x: 64; y: 37; width: parent.width - 128 }

    ColumnLayout {
        x: 88
        y: 192
        width: 560
        spacing: 0
        visible: !!page.np
        InfoLine {
            objectName: "playingIn"
            iconName: page.partial ? "dialog-warning-symbolic" : "audio-volume-high-symbolic"
            iconColor: page.partial ? Theme.warning : page.accent
            color: page.partial ? Theme.warning : page.accent
            pixelSize: 21
            text: page.partial ? page.partial.message || "" : i18n("Playing in %1", (page.np && page.np.player || {}).name || "Couchside")
        }
        BigscreenUI.Label {
            objectName: "songTitle"
            Layout.fillWidth: true
            Layout.topMargin: 34
            text: page.media.title || ""
            color: Theme.text
            font.pixelSize: Theme.display
            font.weight: Font.Bold
            font.letterSpacing: -1.5
            wrapMode: Text.Wrap
            maximumLineCount: 2
            elide: Text.ElideRight
            Accessible.role: Accessible.Heading
        }
        BigscreenUI.Label {
            Layout.fillWidth: true
            Layout.topMargin: 10
            text: page.media.subtitle || ""
            color: Theme.text
            opacity: 0.86
            font.pixelSize: 28
            elide: Text.ElideRight
        }
        RowLayout {
            Layout.topMargin: 50
            Layout.fillWidth: true
            spacing: 26
            visible: cast.durationMs > 0
            BigscreenUI.Label {
                text: cast.durationText(cast.positionMs / 1000)
                color: Theme.text
                font.pixelSize: 17
                font.features: { "tnum": 1 }
            }
            BigscreenUI.ProgressBar {
                objectName: "songProgress"
                Layout.fillWidth: true
                from: 0
                to: Math.max(1, cast.durationMs)
                value: cast.positionMs
                Kirigami.Theme.alternateBackgroundColor: page.accent
                Accessible.name: i18n("Song position")
                ProgressKnob { objectName: "songKnob"; color: page.accent }
            }
            BigscreenUI.Label {
                text: cast.durationText(cast.durationMs / 1000)
                color: Theme.text
                font.pixelSize: 17
                font.features: { "tnum": 1 }
            }
        }
        RowLayout {
            Layout.topMargin: 58
            spacing: 22
            BigscreenUI.KeyNavigationGroup.orientation: Qt.Horizontal
            CastButton {
                id: openButton
                objectName: "openCouchside"
                visible: !!page.partial || cast.appInstalled("couchside")
                focus: visible
                primary: true
                iconName: "music-note-16th-symbolic"
                text: i18n("Open Couchside")
                onClicked: {
                    if (page.partial)
                        cast.send("commands.show", { command_id: page.commandId })
                    else
                        cast.launchApp("couchside")
                }
            }
            CastRoundButton {
                objectName: "pauseMusic"
                Layout.leftMargin: openButton.visible ? 10 : 0
                focus: !openButton.visible
                visible: cast.can("pause") || cast.can("play")
                iconName: cast.playing ? "media-playback-pause-symbolic" : "media-playback-start-symbolic"
                Accessible.name: cast.playing ? i18n("Pause") : i18n("Play")
                onClicked: cast.control(cast.playing ? "pause" : "play", null)
            }
            CastRoundButton {
                objectName: "musicQueue"
                iconName: "media-playlist-append-symbolic"
                Accessible.name: i18n("Queue")
                onClicked: {
                    page.Window.window.closeTop()
                    page.Window.window.section(1)
                }
            }
        }
    }

    ArtImage {
        id: art
        objectName: "albumArt"
        x: 733
        y: 153
        width: 444
        height: 444
        radius: 16
        visible: !!page.np
        ref: page.media.artwork || null
        placeholderIcon: "media-optical-audio-symbolic"
    }

    BigscreenUI.PlaceholderMessage {
        objectName: "couchsideEmpty"
        anchors.centerIn: parent
        width: parent.width * 0.55
        visible: !page.np
        iconName: "media-optical-audio-symbolic"
        text: i18n("No music is playing")
        explanation: i18n("Cast a song or a playlist from a phone; it plays in Couchside.")
        helpfulAction: Kirigami.Action {
            text: i18n("Back to Home")
            icon.name: "go-home-symbolic"
            onTriggered: page.Window.window.closeTop()
        }
    }
}
