pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.bigscreen.ui as BigscreenUI

// How the mirroring session runs, for someone looking into a bad picture: what the receiver
// measures (`mirror.stats`), asked for once a second while this is on screen and never otherwise.
// What it doesn't measure says so.
GridLayout {
    id: panel
    objectName: "mirrorDetails"
    property string mirrorId: ""
    readonly property var stats: cast.mirrorStats
    readonly property var video: stats.video || {}
    readonly property var audio: stats.audio || {}
    readonly property var renderer: video.renderer || {}

    function has(value: var): bool { return value !== undefined && value !== null }
    // "%1 …" filled with every value, or "Not available" when one of them isn't measured
    function fill(text: string, values: var): string {
        return values.every(has) ? values.reduce((t, v, i) => t.replace("%" + (i + 1), v), text)
                                 : i18n("Not available")
    }
    function number(value: var, scale: real, digits: int): var {
        return has(value) ? (value * scale).toFixed(digits) : null
    }
    readonly property string none: i18n("Not available")
    readonly property var connections: ({ connecting: i18n("Connecting"), connected: i18n("Connected"),
                                          disconnected: i18n("Interrupted"), failed: i18n("Failed") })
    readonly property var rows: [
        { id: "connection", name: i18n("Connection"),
          value: has(stats.connection) ? connections[stats.connection] || stats.connection : none },
        { id: "time", name: i18n("Time"), value: has(stats.since) ? cast.durationText(stats.since) : none },
        { id: "picture", name: i18n("Picture"), value: fill("%1 × %2", [video.width, video.height]) },
        { id: "codec", name: i18n("Video format"),
          value: !has(video.codec) ? none
               : video.decoder === "hardware" ? i18n("%1 (hardware)", video.codec)
               : video.decoder === "software" ? i18n("%1 (software)", video.codec) : video.codec },
        { id: "received", name: i18n("Received"),
          value: fill(i18n("%1 frames per second"), [number(video.received_fps, 1, 0)]) },
        { id: "decoded", name: i18n("Decoded"),
          value: fill(i18n("%1 frames per second"), [number(video.decoded_fps, 1, 0)]) },
        { id: "presented", name: i18n("Shown"),
          value: fill(i18n("%1 frames per second"), [number(video.presented_fps, 1, 0)]) },
        { id: "bitrate", name: i18n("Data rate"), value: fill(i18n("%1 Mbit/s"), [number(video.bitrate, 1e-6, 1)]) },
        { id: "lost", name: i18n("Lost packets"), value: fill("%1", [video.packets_lost]) },
        { id: "jitter", name: i18n("Jitter"), value: fill(i18n("%1 ms"), [number(video.jitter, 1000, 0)]) },
        { id: "dropped", name: i18n("Dropped frames"), value: fill("%1", [video.dropped]) },
        { id: "pending", name: i18n("Waiting frames"), value: fill("%1", [video.pending]) },
        { id: "stall", name: i18n("Longest pause"), value: fill(i18n("%1 s"), [number(video.longest_stall, 1, 1)]) },
        { id: "player", name: i18n("Picture player"),
          value: !has(renderer.backpressure) ? none
               : renderer.backpressure ? i18n("Falling behind") : i18n("Keeping up") },
        { id: "restarts", name: i18n("Player restarts"), value: fill("%1", [renderer.restarts]) },
        { id: "sound", name: i18n("Sound"),
          value: !has(audio.codec) ? none
               : has(audio.drift) ? i18n("%1, %2 ms off", audio.codec, number(audio.drift, 1000, 0)) : audio.codec }
    ]

    columns: 2
    columnSpacing: 36
    rowSpacing: 7

    Timer {
        interval: 1000
        repeat: true
        triggeredOnStart: true
        running: panel.visible && panel.mirrorId !== "" && cast.awake
        onTriggered: cast.requestMirrorStats(panel.mirrorId)
    }

    Repeater {
        model: panel.rows.length
        delegate: RowLayout {
            id: row
            required property int index
            readonly property var entry: panel.rows[index]
            Layout.fillWidth: true
            Layout.preferredWidth: 1
            spacing: 12
            BigscreenUI.Label {
                Layout.preferredWidth: 130
                text: row.entry.name
                color: Theme.secondary
                font.pixelSize: Theme.small
            }
            BigscreenUI.Label {
                objectName: "detail_" + row.entry.id
                Layout.fillWidth: true
                text: row.entry.value
                color: Theme.text
                font.pixelSize: Theme.small
                elide: Text.ElideRight
            }
        }
    }
}
