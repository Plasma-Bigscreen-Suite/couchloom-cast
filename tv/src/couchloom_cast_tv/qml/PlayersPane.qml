pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// T14 Default players: where each kind of media opens. Each row is KDE Bigscreen UI's
// ComboBoxDelegate offering only players installed on this TV; Reset puts back the suggested ones.
// The receiver answers players.list with {players[], defaults{media type: id|null}}; the rows
// group its media types the way people think of them, and a choice is set for every type of a row.
SettingsPane {
    id: pane
    objectName: "playersPane"
    title: i18n("Default players")
    subtitle: i18n("Choose where each kind of media opens on this TV.")
    property var list: null
    property string listError: ""
    property string requestId: ""

    function load(): void {
        listError = ""
        requestId = cast.send("players.list", {})
        if (requestId === "")
            listError = i18n("The receiver isn’t reachable.")
    }
    Component.onCompleted: load()

    Connections {
        target: cast
        function onCommandFinished(id, command, ok, result, error) {
            if (id === pane.requestId) {
                if (ok)
                    pane.list = pane.playerRows(result || {})
                else
                    pane.listError = (error && error.message) || i18n("Couldn’t load the players.")
            } else if (ok && (command === "players.set_default" || command === "players.reset")) {
                pane.load()
            }
        }
    }

    readonly property var groups: [
        { type: "youtube", label: i18n("YouTube"), types: ["youtube_video", "youtube_playlist", "youtube_live"] },
        { type: "movie", label: i18n("Movies and series"), types: ["movie", "series", "episode"] },
        { type: "music", label: i18n("Music"), types: ["music_track", "music_album", "music_playlist", "music_search"] },
        { type: "photos", label: i18n("Photos and albums"), types: ["immich_assets", "immich_album"] },
        { type: "direct", label: i18n("Direct streams"), types: ["file", "stream"] },
        { type: "web", label: i18n("Web pages"), types: ["webpage"] }
    ]

    // One row per group with at least one installed player. The current player is the
    // default set for the group's first type, else the first installed one (the suggestion).
    function playerRows(result: var): var {
        const players = (result.players || []).filter(p => p.installed !== false)
        const defaults = result.defaults || {}
        const out = []
        for (const g of groups) {
            const choices = players.filter(p => (p.media_types || []).some(t => g.types.includes(t)))
            if (choices.length === 0)
                continue
            const chosen = defaults[g.types[0]]
            const player = choices.find(p => p.id === chosen) || choices[0]
            out.push({ type: g.type, label: g.label, types: g.types, player: player, choices: choices })
        }
        return out
    }

    function setDefault(row: var, playerId: string): void {
        const player = row.choices.find(p => p.id === playerId)
        for (const t of row.types)
            if (player && (player.media_types || []).includes(t))
                cast.send("players.set_default", { type: t, player: playerId })
    }

    function iconFor(type: string): string {
        return ({ youtube: "media-playback-start-symbolic", movie: "video-x-generic-symbolic",
                  series: "video-x-generic-symbolic", music: "music-note-16th-symbolic",
                  photos: "folder-pictures-symbolic", direct: "tv-symbolic", web: "internet-web-browser-symbolic" })[type]
               || "applications-multimedia-symbolic"
    }

    BigscreenUI.BusyIndicator {
        Layout.alignment: Qt.AlignHCenter
        Layout.topMargin: 30
        visible: running && cast.awake
        running: pane.list === null && pane.listError === ""
    }
    CastRow {
        objectName: "playersRetry"
        Layout.fillWidth: true
        visible: pane.listError !== ""
        iconName: "view-refresh-symbolic"
        text: i18n("Try again")
        description: pane.listError
        onClicked: pane.load()
    }
    Repeater {
        model: pane.list || []
        delegate: CastComboRow {
            id: row
            required property var modelData
            readonly property var choices: (modelData.choices || []).filter(c => c.installed !== false)
            objectName: "players_" + modelData.type
            Layout.fillWidth: true
            Layout.preferredHeight: 64
            iconName: pane.iconFor(modelData.type)
            text: modelData.label || modelData.type
            enabled: choices.length > 0
            model: choices
            textRole: "name"
            valueRole: "id"
            currentIndex: Math.max(0, choices.findIndex(c => c.id === (modelData.player || {}).id))
            onActivated: (index) => pane.setDefault(modelData, choices[index].id)
        }
    }
    CastRow {
        objectName: "resetPlayers"
        Layout.fillWidth: true
        visible: (pane.list || []).length > 0
        separator: false
        iconName: "edit-undo-symbolic"
        text: i18n("Use suggested players")
        description: i18n("Put every kind of media back on its suggested player.")
        chevron: false
        onClicked: cast.send("players.reset", {})
    }
}
