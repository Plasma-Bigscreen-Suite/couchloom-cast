pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// T16 TV preferences: this TV's name, waking and switching the TV over HDMI-CEC, what happens
// when a guest wants to play, cast history (off unless turned on), media colours, and the secure
// browser address guest invites need. Everything is the receiver's setting (settings.set).
SettingsPane {
    id: pane
    objectName: "preferencesPane"
    readonly property var settings: cast.snapshot.settings || {}
    readonly property string tvName: settings["tv.name"] || (cast.snapshot.tv || {}).name || ""
    title: i18n("TV preferences")
    subtitle: i18n("%1 · Device and privacy", tvName)

    function set(key: string, value: var): void { cast.send("settings.set", { key: key, value: value }) }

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
        id: originRow
        objectName: "browserOrigin"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        iconName: "internet-services-symbolic"
        text: i18n("Browser address")
        value: pane.settings["browser.origin"] || i18n("Not set")
        valueColor: pane.settings["browser.origin"] ? Theme.secondary : Theme.warning
        onClicked: originDialog.ask(pane.settings["browser.origin"] || "https://", originRow)
    }
    CastRow {
        objectName: "openHistory"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        separator: false
        iconName: "view-history-symbolic"
        text: i18n("Cast history")
        onClicked: pane.Window.window.open("history")
    }

    TextDialog {
        id: renameDialog
        objectName: "renameDialog"
        label: i18n("TV name")
        placeholder: i18n("Living room")
        onSaved: (value) => cast.send("tv.rename", { name: value })
    }
    TextDialog {
        id: originDialog
        objectName: "originDialog"
        label: i18n("Secure browser address for guests")
        placeholder: "https://"
        maximumLength: 200
        onSaved: (value) => pane.set("browser.origin", value)
    }
}
