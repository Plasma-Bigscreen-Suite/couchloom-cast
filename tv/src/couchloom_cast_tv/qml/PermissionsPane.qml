pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// T15 Phone permissions: what one trusted phone may do on this TV. When it is busy (play now,
// ask, queue only, not at all), waking the TV, the remote, private albums, setting up browser access and using the assistant are the receiver's
// permissions for that device (whether it shows in history is the phone's private session switch); Remove access revokes the pairing after a question.
SettingsPane {
    id: pane
    objectName: "permissionsPane"
    readonly property var devices: cast.snapshot.devices || []
    property string deviceId: ""
    readonly property var device: devices.find(d => d.device_id === deviceId) || devices[0] || null
    readonly property var perms: device ? device.permissions || {} : {}

    title: device ? device.device_name || device.name : i18n("Phone permissions")
    subtitle: device ? i18n("Trusted phone · Change its permissions at any time.") : ""

    function show(id: string): void { deviceId = id }
    function setPermission(key: string, value: var): void {
        cast.send("devices.set_permission", { device_id: device.device_id, key: key, value: value })
    }
    // The assistant from this phone: allowing it allows speaking and typing too, each of which can then be taken away.
    function setAssistant(on: bool): void {
        setPermission("assist_use", on)
        if (on) {
            setPermission("assist_remote_audio", true)
            setPermission("assist_text", true)
        }
    }

    CastComboRow {
        id: interruptRow
        objectName: "interruptRule"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        visible: !!pane.device
        iconName: "media-playback-start-symbolic"
        text: i18n("When TV is busy")
        readonly property var choices: [
            { text: i18n("Play now"), value: "play_now" },
            { text: i18n("Ask on TV"), value: "ask" },
            { text: i18n("Add to queue"), value: "queue_only" },
            { text: i18n("Don’t allow"), value: "block" }
        ]
        model: choices
        textRole: "text"
        valueRole: "value"
        currentIndex: Math.max(0, choices.findIndex(c => c.value === pane.perms.interrupt))
        onActivated: (index) => pane.setPermission("interrupt", choices[index].value)
    }
    CastSwitchRow {
        objectName: "permWake"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        visible: !!pane.device
        iconName: "tv-symbolic"
        text: i18n("Wake this TV")
        checked: !!pane.perms.wake
        onToggled: pane.setPermission("wake", checked)
    }
    CastSwitchRow {
        objectName: "permRemote"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        visible: !!pane.device
        iconName: "input-gamepad-symbolic"
        text: i18n("Use the remote")
        checked: !!pane.perms.remote
        onToggled: pane.setPermission("remote", checked)
    }
    CastSwitchRow {
        objectName: "permPrivateAlbums"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        visible: !!pane.device
        iconName: "folder-pictures-symbolic"
        text: i18n("Browse private albums")
        checked: !!pane.perms.private_albums
        onToggled: pane.setPermission("private_albums", checked)
    }
    CastSwitchRow {
        objectName: "permConfigure"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        visible: !!pane.device
        iconName: "internet-services-symbolic"
        text: i18n("Set up browser access")
        checked: !!pane.perms.configure
        onToggled: pane.setPermission("configure", checked)
    }
    // Above the three switches, so it is on screen before the remote reaches the first of them.
    BigscreenUI.Label {
        objectName: "assistMicrophoneNote"
        Layout.fillWidth: true
        Layout.leftMargin: 16
        Layout.rightMargin: 16
        Layout.topMargin: 16
        Layout.bottomMargin: 4
        visible: !!pane.device
        text: i18n("Muting the TV’s microphone does not stop a phone you allow here.")
        color: Theme.secondary
        font.pixelSize: 17
        wrapMode: Text.Wrap
    }
    CastSwitchRow {
        id: assistUse
        objectName: "permAssistUse"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        visible: !!pane.device
        iconName: "im-user-symbolic"
        text: i18n("Use the assistant")
        checked: !!pane.perms.assist_use
        onToggled: pane.setAssistant(checked)
    }
    CastSwitchRow {
        objectName: "permAssistSpeak"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        visible: !!pane.device
        enabled: assistUse.checked
        opacity: enabled ? 1 : 0.45
        iconName: "audio-input-microphone-symbolic"
        text: i18n("Speak through this phone")
        checked: !!pane.perms.assist_use && !!pane.perms.assist_remote_audio
        onToggled: pane.setPermission("assist_remote_audio", checked)
    }
    CastSwitchRow {
        objectName: "permAssistType"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        visible: !!pane.device
        enabled: assistUse.checked
        opacity: enabled ? 1 : 0.45
        iconName: "input-keyboard-symbolic"
        text: i18n("Type requests")
        checked: !!pane.perms.assist_use && !!pane.perms.assist_text
        onToggled: pane.setPermission("assist_text", checked)
    }
    CastRow {
        id: removeRow
        objectName: "removeAccess"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        visible: !!pane.device
        iconName: "network-disconnect-symbolic"
        text: i18n("Remove access")
        onClicked: removeConfirm.ask(removeRow)
    }
    CastComboRow {
        objectName: "otherPhone"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        visible: pane.devices.length > 1
        separator: false
        iconName: "smartphone-symbolic"
        text: i18n("Phone")
        model: pane.devices.map(d => ({ text: d.device_name || d.name, value: d.device_id }))
        textRole: "text"
        valueRole: "value"
        currentIndex: Math.max(0, pane.devices.indexOf(pane.device))
        onActivated: (index) => pane.deviceId = pane.devices[index].device_id
    }

    BigscreenUI.PlaceholderMessage {
        objectName: "noPhones"
        Layout.fillWidth: true
        Layout.topMargin: 20
        visible: !pane.device
        iconName: "smartphone-symbolic"
        text: i18n("No phones are paired")
        explanation: i18n("Pair a phone to cast to this TV and to choose what it may do.")
        helpfulAction: Kirigami.Action {
            text: i18n("Pair a phone")
            icon.name: "list-add-symbolic"
            onTriggered: pane.Window.window.open("pair")
        }
    }

    ConfirmDialog {
        id: removeConfirm
        objectName: "removeAccessConfirm"
        title: i18n("Remove %1?", pane.device ? pane.device.device_name || pane.device.name : "")
        message: i18n("This phone can no longer cast to or control this TV. It can pair again with a new code.")
        onConfirmed: {
            cast.send("devices.revoke", { device_id: pane.device.device_id })
            pane.deviceId = ""
        }
    }
}
