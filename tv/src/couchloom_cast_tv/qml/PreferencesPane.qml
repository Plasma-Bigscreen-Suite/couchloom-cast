pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// T16 TV preferences: this TV's name, waking and switching the TV over HDMI-CEC, what happens
// when a guest wants to play, whether what a cast paused goes on after it, whether a mirrored
// phone on its side fills the screen, cast history (off
// unless turned on), media colours, the way to
// Browser access (T23), and updates. Everything is the receiver's setting
// (settings.set); Update now asks the host's updater through the receiver (update.request,
// CONTRACT section 12) and shows its progress from the snapshot's `update` block.
SettingsPane {
    id: pane
    objectName: "preferencesPane"
    readonly property var settings: cast.snapshot.settings || {}
    readonly property string tvName: settings["tv.name"] || (cast.snapshot.tv || {}).name || ""
    title: i18n("TV preferences")
    subtitle: i18n("%1 · Device and privacy", tvName)

    function set(key: string, value: var): void { cast.send("settings.set", { key: key, value: value }) }

    // -- updates --------------------------------------------------------------------------------
    readonly property var update: cast.snapshot.update || {}
    readonly property bool updateAvailable: !!update.available
    readonly property bool updating: !!update.phase && update.phase !== "idle"
    // The last run did not finish, so the receiver asks for another after the next start-up (not for
    // a request nobody took).
    readonly property bool triesAgain: {
        const last = update.last
        return !!last && !updating && settings["update.auto"] !== false && last.reason !== "not_started"
            && (last.outcome === "failed" || last.outcome === "skipped")
    }
    // What an update now would stop (the receiver refuses without `force` too).
    readonly property bool busy: {
        const s = cast.snapshot
        const now = s.now_playing
        return !!s.mirror
            || (!!now && ["opening", "ready", "playing", "paused"].indexOf(now.status) >= 0)
            || (!!s.photos && !!s.photos.playing)
            || (s.transfers || []).some(t => t.state === "receiving" || t.state === "validating")
    }

    function phaseText(phase: string): string {
        switch (phase) {
        case "requested": return i18n("Starting…")
        case "checking": return i18n("Checking…")
        case "waiting": return i18n("Waiting for playback to end")
        case "downloading": return i18n("Downloading…")
        case "installing": return i18n("Installing…")
        case "restarting": return i18n("Restarting…")
        }
        return ""
    }
    function reasonText(reason: string): string {
        switch (reason) {
        case "offline": return i18n("GitHub could not be reached")
        case "rate_limited": return i18n("GitHub asked to wait; try again later")
        case "no_release": return i18n("no release was found")
        case "no_package": return i18n("the release has nothing for this TV")
        case "checksum": return i18n("the download did not match its checksum")
        case "install_failed": return i18n("installing did not work")
        case "unknown_version": return i18n("this TV’s version is unknown")
        case "not_started": return i18n("the updater did not start")
        case "interrupted": return i18n("it was interrupted")
        }
        return i18n("something went wrong")
    }
    function resultText(last: var): string {
        if (!last)
            return i18n("Not checked yet")
        let text
        if (last.outcome === "updated")
            text = i18n("Updated to %1", last.to || "")
        else if (last.outcome === "up_to_date")
            text = i18n("Up to date")
        else if (last.outcome === "skipped")
            text = last.reason === "auto_off" ? i18n("Skipped: automatic updates are off")
                                              : i18n("Skipped: something was playing")
        else
            text = i18n("Failed: %1", reasonText(last.reason || ""))
        const when = cast.daysAgo(last.at) === 0 ? cast.timeOf(last.at) : cast.dateText(last.at)
        return when ? i18n("%1 · %2", text, when) : text
    }
    function updateNow(force: bool): void { cast.send("update.request", { force: force }) }

    Connections {
        target: cast
        function onCommandFinished(id, command, ok, result, error) {
            // Something started playing after the row was pressed: ask first, as for a busy TV.
            if (!ok && command === "update.request" && error && error.code === "conflict")
                updateConfirm.ask(updateRow)
        }
    }

    CastRow {
        id: nameRow
        objectName: "tvName"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        iconName: "document-edit-symbolic"
        text: i18n("TV name")
        value: pane.tvName
        onClicked: renameDialog.ask(pane.tvName, nameRow)
    }
    CastSwitchRow {
        objectName: "cecWake"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        iconName: "system-shutdown-symbolic"
        text: i18n("Wake and switch HDMI")
        checked: !!pane.settings["cec.wake_and_switch"]
        onToggled: pane.set("cec.wake_and_switch", checked)
    }
    CastComboRow {
        objectName: "guestDecision"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        iconName: "im-user-symbolic"
        text: i18n("When a guest wants to play")
        readonly property var choices: [
            { text: i18n("Ask on TV"), value: "ask" },
            { text: i18n("Add to queue"), value: "queue_only" },
            { text: i18n("Don’t allow"), value: "block" }
        ]
        model: choices
        textRole: "text"
        valueRole: "value"
        currentIndex: Math.max(0, choices.findIndex(c => c.value === (pane.settings["guest.decision"] || "ask")))
        onActivated: (index) => pane.set("guest.decision", choices[index].value)
    }
    CastComboRow {
        objectName: "castAfter"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        iconName: "media-playback-pause-symbolic"
        text: i18n("After a cast ends")
        readonly property var choices: [
            { text: i18n("Keep paused"), value: "keep_paused" },
            { text: i18n("Resume"), value: "resume" }
        ]
        model: choices
        textRole: "text"
        valueRole: "value"
        currentIndex: Math.max(0, choices.findIndex(c => c.value === (pane.settings["cast.after"] || "keep_paused")))
        onActivated: (index) => pane.set("cast.after", choices[index].value)
    }
    CastSwitchRow {
        objectName: "fillLandscape"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        iconName: "view-fullscreen-symbolic"
        text: i18n("Fill the screen in landscape")
        description: i18n("Cuts the sides of a mirrored phone")
        checked: pane.settings["mirror.fill_landscape"] !== false
        onToggled: pane.set("mirror.fill_landscape", checked)
    }
    CastSwitchRow {
        objectName: "historyEnabled"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        iconName: "view-history-symbolic"
        text: i18n("Save cast history")
        checked: !!pane.settings["history.enabled"]
        onToggled: pane.set("history.enabled", checked)
    }
    CastComboRow {
        objectName: "mediaColors"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        iconName: "color-management-symbolic"
        text: i18n("Media colors")
        readonly property var choices: [
            { text: i18n("From artwork"), value: "artwork" },
            { text: i18n("Theme colors"), value: "theme" }
        ]
        model: choices
        textRole: "text"
        valueRole: "value"
        currentIndex: Math.max(0, choices.findIndex(c => c.value === (pane.settings["artwork.colors"] || "artwork")))
        onActivated: (index) => pane.set("artwork.colors", choices[index].value)
    }
    CastRow {
        objectName: "browserOrigin"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        iconName: "internet-services-symbolic"
        text: i18n("Browser access")
        value: pane.settings["browser.origin"] || i18n("Not set")
        valueColor: pane.settings["browser.origin"] ? Theme.secondary : Theme.warning
        onClicked: pane.Window.window.openBrowserAccess()
    }
    CastRow {
        objectName: "openHistory"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        iconName: "view-history-symbolic"
        text: i18n("Cast history")
        onClicked: pane.Window.window.open("history")
    }
    CastSwitchRow {
        objectName: "autoUpdate"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        enabled: pane.updateAvailable
        iconName: "update-none-symbolic"
        text: i18n("Automatic updates")
        description: pane.triesAgain ? i18n("Tries again at start-up, never while something plays")
                                     : i18n("Every night, never while something plays")
        checked: pane.updateAvailable && pane.settings["update.auto"] !== false
        onToggled: pane.set("update.auto", checked)
    }
    CastRow {
        id: updateRow
        objectName: "updateNow"
        Layout.fillWidth: true
        Layout.preferredHeight: 72
        separator: false
        enabled: pane.updateAvailable
        iconName: "system-software-update-symbolic"
        text: i18n("Update now")
        description: pane.updateAvailable
                     ? i18n("Version %1 · %2", pane.update.version || "", pane.resultText(pane.update.last))
                     : i18n("Version %1 · Updates are not set up on this TV",
                            pane.update.version || (cast.snapshot.tv || {}).version || "")
        value: pane.updating ? pane.phaseText(pane.update.phase) : ""
        valueColor: Theme.mint
        chevron: !pane.updating
        onClicked: {
            if (pane.updating)
                return
            if (pane.busy)
                updateConfirm.ask(updateRow)
            else
                pane.updateNow(false)
        }
    }

    TextDialog {
        id: renameDialog
        objectName: "renameDialog"
        label: i18n("TV name")
        placeholder: i18n("Living room")
        onSaved: (value) => cast.send("tv.rename", { name: value })
    }
    ConfirmDialog {
        id: updateConfirm
        objectName: "updateConfirm"
        title: i18n("Update now?")
        message: i18n("Something is playing on this TV. Updating now stops it and restarts Couchloom Cast.")
        confirmText: i18n("Update now")
        onConfirmed: pane.updateNow(true)
    }
}
