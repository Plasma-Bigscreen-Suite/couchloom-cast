pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// T13 Connections: the services the receiver uses (Immich, Music Assistant, Home Assistant) and
// the AirPlay receiver, each with its state. OK opens what can be done in a ContextDrawer:
// test it, disconnect it (after a question), or for AirPlay turn it on or off and see the guide.
// Setting a service up (addresses, tokens) happens on a phone, never by typing on the TV.
SettingsPane {
    id: pane
    objectName: "connectionsPane"
    title: i18n("Connections")
    subtitle: i18n("Choose a service to configure or test it.")
    property var list: null          // null while loading
    property string listError: ""
    property string requestId: ""
    property var menuFor: null
    property Item menuOpener: null
    readonly property var airplay: (cast.snapshot.receiver || {}).airplay || {}

    function load(): void {
        listError = ""
        requestId = cast.send("connections.list", {})
        if (requestId === "")
            listError = i18n("The receiver isn’t reachable.")
    }
    Component.onCompleted: load()

    Connections {
        target: cast
        function onCommandFinished(id, command, ok, result, error) {
            if (id === pane.requestId) {
                if (ok)
                    // the receiver answers a plain list; AirPlay has its own row from receiver.airplay
                    pane.list = Array.from((result && result.connections) || result || []).filter(c => c.id !== "airplay")
                else
                    pane.listError = (error && error.message) || i18n("Couldn’t load the connections.")
            } else if (ok && command === "connections.test") {
                pane.Window.window.notify(result && result.state === "connected" ? i18n("%1 works.", result.name || "")
                                          : (result && result.detail) || i18n("%1 isn’t working.", (result || {}).name || ""),
                                          result && result.state === "connected" ? "dialog-ok-symbolic" : "dialog-warning-symbolic")
                pane.load()
            } else if (ok && (command === "connections.disconnect" || command === "connections.configure")) {
                pane.load()
            }
        }
    }

    function stateText(c: var): string {
        return ({ connected: i18n("Connected"), error: i18n("Not working"), not_configured: i18n("Set up"),
                  unsupported: i18n("Not available"),
                  off: i18n("Off"), on: i18n("On"), checking: i18n("Checking…") })[c.state] || ""
    }
    function iconFor(kind: string): string {
        return ({ immich: "folder-pictures-symbolic", music_assistant: "music-note-16th-symbolic",
                  home_assistant: "go-home-symbolic" })[kind] || Theme.icon("plug")
    }
    function openMenu(c: var, opener: Item): void {
        menuFor = c
        menuOpener = opener
        menu.open()
    }

    BigscreenUI.BusyIndicator {
        Layout.alignment: Qt.AlignHCenter
        Layout.topMargin: 30
        visible: pane.list === null && pane.listError === ""
        running: visible
    }
    CastRow {
        objectName: "connectionsRetry"
        Layout.fillWidth: true
        visible: pane.listError !== ""
        iconName: "view-refresh-symbolic"
        text: i18n("Try again")
        description: pane.listError
        valueColor: Theme.warning
        onClicked: pane.load()
    }
    Repeater {
        model: pane.list || []
        delegate: CastRow {
            id: row
            required property var modelData
            objectName: "connection_" + modelData.id
            Layout.fillWidth: true
            Layout.preferredHeight: 85
            iconName: pane.iconFor(modelData.kind || modelData.id)
            text: modelData.name || ""
            description: modelData.detail || modelData.summary || ""
            value: pane.stateText(modelData)
            valueIcon: modelData.state === "connected" ? Theme.icon("check-circle")
                       : modelData.state === "error" ? "dialog-warning-symbolic" : ""
            valueColor: modelData.state === "connected" ? Theme.mint
                        : modelData.state === "error" ? Theme.warning : Theme.secondary
            onClicked: pane.openMenu(modelData, row)
        }
    }
    CastRow {
        id: airplayRow
        objectName: "connection_airplay"
        Layout.fillWidth: true
        Layout.preferredHeight: 85
        iconName: "tv-symbolic"
        text: i18n("AirPlay receiver")
        description: i18n("Audio, supported video and mirroring")
        separator: false
        value: !pane.airplay.enabled ? i18n("Off") : pane.airplay.reachable ? i18n("On") : i18n("Not reachable")
        valueColor: pane.airplay.enabled && !pane.airplay.reachable ? Theme.warning : Theme.secondary
        onClicked: pane.openMenu({ id: "airplay", name: text, airplay: true }, airplayRow)
    }

    BigscreenUI.ContextDrawer {
        id: menu
        objectName: "connectionMenu"
        openFocusItem: menuColumn
        background: Rectangle { color: Theme.palette ? "#111821" : Theme.raised }
        onAboutToHide: if (pane.menuOpener) pane.menuOpener.forceActiveFocus()
        header: BigscreenUI.ContextDrawerHeader {
            title: pane.menuFor ? pane.menuFor.name || "" : ""
            subtitle: pane.menuFor && pane.menuFor.message ? pane.menuFor.message : ""
            iconSource: "network-connect-symbolic"
        }
        content: ColumnLayout {
            id: menuColumn
            spacing: 6
            BigscreenUI.KeyNavigationGroup.orientation: Qt.Vertical
            readonly property bool isAirplay: !!(pane.menuFor && pane.menuFor.airplay)
            readonly property bool configured: !!pane.menuFor && pane.menuFor.state !== "not_configured"
            onActiveFocusChanged: if (activeFocus) (isAirplay ? airplayToggle : testRow).forceActiveFocus()
            CastRow {
                id: testRow
                objectName: "testConnection"
                Layout.fillWidth: true
                visible: !menuColumn.isAirplay && menuColumn.configured
                iconName: "network-connect-symbolic"
                text: i18n("Test connection")
                chevron: false
                onClicked: { cast.send("connections.test", { connection: pane.menuFor.id }); menu.close() }
            }
            CastRow {
                objectName: "configureOnPhone"
                Layout.fillWidth: true
                visible: !menuColumn.isAirplay
                iconName: "smartphone-symbolic"
                text: menuColumn.configured ? i18n("Change on a phone") : i18n("Set up on a phone")
                description: i18n("Open Couchloom Cast on a paired phone, then Settings, Connections.")
                chevron: false
                // Setting up needs addresses and keys typed on a phone; the TV says where.
                onClicked: {
                    menu.close()
                    pane.Window.window.notify(i18n("On a paired phone, open Couchloom Cast, then Settings, Connections."),
                                              "smartphone-symbolic")
                }
            }
            CastRow {
                objectName: "disconnect"
                Layout.fillWidth: true
                visible: !menuColumn.isAirplay && menuColumn.configured
                iconName: "network-disconnect-symbolic"
                text: i18n("Disconnect")
                chevron: false
                onClicked: { menu.close(); disconnectConfirm.ask(pane.menuOpener) }
            }
            CastSwitchRow {
                id: airplayToggle
                objectName: "airplayEnabled"
                Layout.fillWidth: true
                visible: menuColumn.isAirplay
                iconName: "tv-symbolic"
                text: i18n("AirPlay receiver")
                checked: !!pane.airplay.enabled
                onToggled: cast.send("settings.set", { key: "airplay.enabled", value: checked })
            }
            CastRow {
                objectName: "airplayGuide"
                Layout.fillWidth: true
                visible: menuColumn.isAirplay
                iconName: "help-about-symbolic"
                text: i18n("How to use AirPlay")
                chevron: false
                onClicked: { menu.close(); pane.Window.window.open("airplay") }
            }
            CastRow {
                objectName: "closeConnectionMenu"
                Layout.fillWidth: true
                iconName: "window-close-symbolic"
                text: i18n("Close")
                chevron: false
                onClicked: menu.close()
            }
        }
    }

    ConfirmDialog {
        id: disconnectConfirm
        objectName: "disconnectConfirm"
        title: i18n("Disconnect %1?", pane.menuFor ? pane.menuFor.name || "" : "")
        message: i18n("Casts that need it stop working until it is set up again on a phone.")
        confirmText: i18n("Disconnect")
        onConfirmed: cast.send("connections.disconnect", { connection: pane.menuFor.id })
    }
}
