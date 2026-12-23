import QtQuick

// What AirPlay does on this TV, in words, from the receiver's `receiver.airplay` (CONTRACT
// section 13): used by the Connections settings (T13) and the AirPlay guide (T19), so both say the
// same. A receiver older than AirPlay's own state reports only `enabled` and `reachable`.
QtObject {
    readonly property var airplay: (cast.snapshot.receiver || {}).airplay || {}
    readonly property bool installed: airplay.available !== false
    readonly property bool on: !!airplay.enabled
    readonly property bool ready: on && !!airplay.reachable
    readonly property bool starting: on && !ready && airplay.reason === "starting"
    readonly property bool active: !!airplay.active          // a phone is connected now
    readonly property string access: airplay.access || ""    // "" from an older receiver
    readonly property string choice: on ? (access || "anyone") : "off"

    readonly property var choices: [
        { text: i18n("Off"), value: "off" },
        { text: i18n("Anyone on this network"), value: "anyone" },
        { text: i18n("PIN shown on the TV"), value: "pin" },
        { text: i18n("Password"), value: "password" }
    ]

    // One word for the row's value.
    readonly property string stateText: !installed ? i18n("Not installed")
        : !on ? i18n("Off")
        : ready ? (active ? i18n("In use") : i18n("On"))
        : starting ? i18n("Starting…")
        : airplay.reason ? i18n("Not working") : i18n("Not reachable")

    // What is wrong, or "" when nothing is.
    readonly property string problem: {
        if (!installed)
            return i18n("AirPlay needs the uxplay package, which is not installed on this TV.")
        if (!on || ready)
            return ""
        switch (airplay.reason) {
        case "starting": return i18n("AirPlay is starting…")
        case "codecs": return i18n("This TV lacks the video or sound decoders AirPlay needs.")
        case "password_missing": return i18n("Set a password in Receiver settings to start AirPlay.")
        case "access_unsupported": return i18n("The uxplay on this TV is too old for this kind of access.")
        case "port_in_use": return i18n("Another program on this TV uses AirPlay’s network ports.")
        case "no_mdns": return i18n("Phones cannot find this TV: its Avahi service is not running.")
        case "stopped": return i18n("AirPlay stopped and is being started again.")
        }
        return i18n("Not reachable right now. Check that the TV is on the same network.")
    }

    // Who may use it, as a sentence for the guide.
    readonly property string accessText: {
        switch (access) {
        case "anyone": return i18n("Anyone on this network can use it.")
        case "pin": return i18n("A new device enters the PIN this TV shows.")
        case "password": return i18n("It asks for the AirPlay password.")
        }
        return ""
    }
}
