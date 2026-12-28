pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// T13 Connections: the services the receiver uses (Immich, Music Assistant, Home Assistant) and
// the AirPlay receiver, each with its state. OK opens what can be done in a ContextDrawer:
// test it, disconnect it (after a question), or for AirPlay say who may use it and see the guide.
// Only the AirPlay password, which people type on their iPhone, is typed here. Music Assistant's
// address and token come from Couchside's sign-in on this TV, which the receiver reads itself
// (`connections.import`; the token never reaches this app), and its speaker is picked from a list.
// Immich is set up in a terminal; the menu shows the command.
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
    property string checking: ""     // the service whose settings are being tried
    AirPlayStatus { id: airplay }

    function load(): void {
        listError = ""
        requestId = cast.send("connections.list", {})
        if (requestId === "")
            listError = i18n("The receiver isn’t reachable.")
    }
    // Settings is made with the window, before the receiver is reached: ask when it is looked at.
    readonly property bool shown: visible && !!pane.Window.window
    onShownChanged: if (shown) load()

    Connections {
        target: cast
        function onCommandFinished(id, command, ok, result, error) {
            if (id === pane.requestId) {
                if (ok) {
                    // the receiver answers a plain list; AirPlay has its own row from receiver.airplay
                    pane.list = Array.from((result && result.connections) || result || []).filter(c => c.id !== "airplay")
                    pane.refreshMenu()
                } else {
                    pane.listError = (error && error.message) || i18n("Couldn’t load the connections.")
                }
            } else if (!ok && error && error.code === "conflict" && pane.airplayChange
                       && command === pane.airplayChange.command) {
                pane.askAirplay()           // a phone connected in the meantime
            } else if (command.startsWith("connections.") && command !== "connections.list") {
                pane.checking = ""
                if (!ok)
                    return pane.refreshMenu()   // the window shows the receiver's reason
                const state = (result || {}).state
                // settings that don't work are not kept, so that is always said
                if (command === "connections.test" || command === "connections.import" || state === "error")
                    pane.Window.window.notify(state === "connected" ? i18n("%1 works.", result.name || "")
                                              : (result && result.detail) || i18n("%1 isn’t working.", (result || {}).name || ""),
                                              state === "connected" ? "dialog-ok-symbolic" : "dialog-warning-symbolic")
                pane.load()
            }
        }
        function onConnectionChanged() {
            pane.checking = ""
            if (pane.shown && cast.connection === "online")
                pane.load()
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
    // -- AirPlay ---------------------------------------------------------------------------------
    // Changing how AirPlay works disconnects the phone that uses it: the receiver refuses that
    // without `force`, and here a question comes first.
    property var airplayChange: null        // {command, args} waiting for the answer
    function changeAirplay(command: string, args: var): void {
        airplayChange = { command: command, args: args }
        if (airplay.active)
            askAirplay()
        else
            cast.send(command, args)
    }
    function askAirplay(): void { leaveMenu(() => airplayConfirm.ask(airplayRow)) }
    function chooseAccess(choice: string): void {
        if (choice === airplay.choice)
            return
        if (choice === "off")
            changeAirplay("settings.set", { key: "airplay.enabled", value: false })
        else if (choice === "password" && !airplay.airplay.password_set)
            askPassword()
        else
            changeAirplay("connections.configure",
                          { connection: "airplay", values: { access: choice, enabled: "true" } })
    }
    function askPassword(): void { leaveMenu(() => passwordDialog.ask("", airplayRow)) }

    // A question opens once the menu is gone: the menu gives focus back to its row as it closes.
    property var afterMenu: null
    function leaveMenu(then: var): void {
        if (!menu.visible)
            return then()
        afterMenu = then
        menu.close()
    }
    function openMenu(c: var, opener: Item): void {
        showInMenu(c)
        menuOpener = opener
        menu.open()
    }
    function showInMenu(c: var): void {
        const state = c.state === "not_configured" ? i18n("Not set up") : stateText(c)
        menuFor = c.airplay ? c : Object.assign({}, c, { message: [state, c.detail].filter(x => !!x).join(" · ") })
        speakerRow.sync()
        shareRow.checked = shareRow.shared
    }
    // The open menu follows the list: also a choice that was refused goes back.
    function refreshMenu(): void {
        const c = menuFor && !menuFor.airplay ? list.find(x => x.id === menuFor.id) : null
        if (menu.visible && c)
            showInMenu(c)
    }
    // Ask the receiver to try a service with these settings; the row says so until it answers.
    function tryOut(command: string, args: var): void {
        if (cast.send(command, args) !== "")
            checking = args.connection
        else
            refreshMenu()
    }
    // One of the settings the receiver describes for the service in the menu, or null.
    function field(key: string): var {
        const fields = ((menuFor || {}).fields || {}).fields || []
        return fields.find(f => f.key === key) || null
    }

    BigscreenUI.BusyIndicator {
        Layout.alignment: Qt.AlignHCenter
        Layout.topMargin: 30
        visible: running && cast.awake
        running: pane.list === null && pane.listError === ""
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
        model: (pane.list || []).length      // a count: the rows, and the focus, outlive a new list
        delegate: CastRow {
            id: row
            required property int index
            readonly property var modelData: pane.list[index] || {}
            readonly property string state: pane.checking === modelData.id ? "checking" : modelData.state || ""
            objectName: "connection_" + modelData.id
            Layout.fillWidth: true
            Layout.preferredHeight: 85
            iconName: pane.iconFor(modelData.kind || modelData.id)
            text: modelData.name || ""
            description: modelData.detail || modelData.summary || ""
            value: pane.stateText({ state: state })
            valueIcon: state === "connected" ? Theme.icon("check-circle")
                       : state === "error" ? "dialog-warning-symbolic" : ""
            valueColor: state === "connected" ? Theme.mint
                        : state === "error" ? Theme.warning : Theme.secondary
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
        description: airplay.problem || i18n("Screen mirroring, music and YouTube videos from Apple devices")
        separator: false
        value: airplay.stateText
        valueColor: airplay.ready ? Theme.mint
                    : airplay.starting || (airplay.installed && !airplay.on) ? Theme.secondary : Theme.warning
        onClicked: pane.openMenu({ id: "airplay", name: text, airplay: true }, airplayRow)
    }

    BigscreenUI.ContextDrawer {
        id: menu
        objectName: "connectionMenu"
        openFocusItem: menuColumn
        background: Rectangle { color: Theme.palette ? "#111821" : Theme.raised }
        onAboutToHide: if (pane.menuOpener) pane.menuOpener.forceActiveFocus()
        onClosed: {
            const then = pane.afterMenu
            pane.afterMenu = null
            if (then)
                then()
        }
        header: BigscreenUI.ContextDrawerHeader {
            title: pane.menuFor ? pane.menuFor.name || "" : ""
            objectName: "connectionMenuHeader"
            // For AirPlay, live: since when it runs, how often it had to be started again, its version.
            subtitle: !pane.menuFor ? "" : pane.menuFor.airplay ? airplay.healthText : pane.menuFor.message || ""
            iconSource: "network-connect-symbolic"
        }
        content: ColumnLayout {
            id: menuColumn
            spacing: 6
            BigscreenUI.KeyNavigationGroup.orientation: Qt.Vertical
            readonly property bool isAirplay: !!(pane.menuFor && pane.menuFor.airplay)
            readonly property string service: pane.menuFor && !isAirplay ? pane.menuFor.id : ""
            readonly property bool configured: !!pane.menuFor && !["not_configured", "off"].includes(pane.menuFor.state)
            // The first row that is there: which ones are depends on the service and its state.
            onActiveFocusChanged: {
                if (activeFocus)
                    Array.from(children).find(c => c.visible && c.enabled && c.focusPolicy > Qt.NoFocus).forceActiveFocus()
            }
            DrawerKeys { target: menu }
            CastRow {
                id: testRow
                objectName: "testConnection"
                Layout.fillWidth: true
                visible: !menuColumn.isAirplay && menuColumn.configured
                iconName: "network-connect-symbolic"
                text: i18n("Test connection")
                chevron: false
                onClicked: { pane.tryOut("connections.test", { connection: pane.menuFor.id }); menu.close() }
            }
            CastComboRow {
                id: speakerRow
                objectName: "musicSpeaker"
                Layout.fillWidth: true
                readonly property var setting: menuColumn.service === "music_assistant" ? pane.field("player_id") : null
                readonly property var speakers: {
                    const known = Array.from((setting || {}).choices || [])
                    const chosen = (setting || {}).value || ""
                    if (chosen && !known.some(c => c.id === chosen))
                        known.push({ id: chosen, name: i18n("Not in Music Assistant") })
                    return [{ id: "", name: i18n("This TV’s own speaker") }].concat(known)
                }
                visible: menuColumn.configured && speakers.length > 1
                iconName: "audio-volume-high-symbolic"
                text: i18n("Speaker")
                model: speakers
                textRole: "name"
                valueRole: "id"
                function sync(): void {
                    currentIndex = speakers.findIndex(c => c.id === ((setting || {}).value || ""))
                }
                // only what is given changes: the address and the token stay
                onActivated: (index) => pane.tryOut("connections.configure",
                    { connection: "music_assistant", values: { player_id: speakers[index].id } })
            }
            CastRow {
                objectName: "couchsideSignIn"
                Layout.fillWidth: true
                visible: menuColumn.service === "music_assistant"
                iconName: "music-note-16th-symbolic"
                text: i18n("Use Couchside’s sign-in")
                description: i18n("Connects the way Couchside on this TV does.")
                chevron: false
                onClicked: {
                    pane.tryOut("connections.import", { connection: "music_assistant", source: "couchside" })
                    menu.close()
                }
            }
            CastSwitchRow {
                id: shareRow
                objectName: "shareWithHomeAssistant"
                Layout.fillWidth: true
                readonly property bool shared: !!(pane.field("enabled") || {}).value
                visible: menuColumn.service === "home_assistant" && !!pane.field("enabled")
                iconName: "go-home-symbolic"
                text: i18n("Share with Home Assistant")
                description: i18n("Through Bigscreen Bridge")
                onToggled: pane.tryOut("connections.configure",
                                       { connection: "home_assistant", values: { enabled: checked ? "true" : "false" } })
            }
            BigscreenUI.Label {
                objectName: "setupHint"
                Layout.fillWidth: true
                Layout.margins: 16
                visible: menuColumn.service === "immich"
                text: (menuColumn.configured ? i18n("To use another address or key, run this in a terminal on this TV:")
                                             : i18n("To enter Immich’s address and an API key, run this in a terminal on this TV:"))
                      + "\n\n" + cast.connectCommand + " immich"
                color: Theme.secondary
                font.pixelSize: Theme.body - 1
                wrapMode: Text.Wrap
            }
            CastRow {
                objectName: "disconnect"
                Layout.fillWidth: true
                visible: !menuColumn.isAirplay && menuColumn.configured
                iconName: "network-disconnect-symbolic"
                text: i18n("Disconnect")
                chevron: false
                onClicked: pane.leaveMenu(() => disconnectConfirm.ask(pane.menuOpener))
            }
            CastComboRow {
                id: airplayAccess
                objectName: "airplayAccess"
                Layout.fillWidth: true
                visible: menuColumn.isAirplay
                iconName: "tv-symbolic"
                text: i18n("Who can use AirPlay")
                model: airplay.choices
                textRole: "text"
                valueRole: "value"
                // Shows what the receiver says, also after a choice that was refused or taken back.
                function sync(): void { currentIndex = airplay.choices.findIndex(c => c.value === airplay.choice) }
                Component.onCompleted: sync()
                onActivated: (index) => {
                    pane.chooseAccess(airplay.choices[index].value)
                    sync()
                }
                Connections {
                    target: airplay
                    function onChoiceChanged() { airplayAccess.sync() }
                }
            }
            CastRow {
                objectName: "airplayPassword"
                Layout.fillWidth: true
                visible: menuColumn.isAirplay && airplay.choice === "password"
                iconName: "dialog-password-symbolic"
                text: airplay.airplay.password_set ? i18n("Change the password") : i18n("Set a password")
                chevron: false
                onClicked: pane.askPassword()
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
        id: airplayConfirm
        objectName: "airplayConfirm"
        title: i18n("Disconnect the phone that uses AirPlay?")
        message: i18n("Someone is using AirPlay on this TV now. Changing this disconnects them.")
        confirmText: i18n("Change and disconnect")
        onConfirmed: cast.send(pane.airplayChange.command, Object.assign({ force: true }, pane.airplayChange.args))
    }
    TextDialog {
        id: passwordDialog
        objectName: "airplayPasswordDialog"
        label: i18n("AirPlay password (6 characters or more, no spaces)")
        onSaved: (value) => pane.changeAirplay("connections.configure",
            { connection: "airplay", values: { access: "password", enabled: "true", password: value } })
    }
    ConfirmDialog {
        id: disconnectConfirm
        objectName: "disconnectConfirm"
        title: i18n("Disconnect %1?", pane.menuFor ? pane.menuFor.name || "" : "")
        message: ({
            music_assistant: i18n("Music can’t be cast to this TV until you use Couchside’s sign-in again."),
            immich: i18n("Photos can’t be cast to this TV until Immich is set up again in a terminal."),
            home_assistant: i18n("Home Assistant can’t cast to this TV until you share it again here.")
        })[(pane.menuFor || {}).id] || i18n("Casts that need it stop working until it is connected again.")
        confirmText: i18n("Disconnect")
        onConfirmed: cast.send("connections.disconnect", { connection: pane.menuFor.id })
    }
}
