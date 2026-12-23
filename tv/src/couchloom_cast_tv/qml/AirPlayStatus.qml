import QtQuick

// What AirPlay does on this TV, in words, from the receiver's `receiver.airplay` (CONTRACT
// section 14): used by the Connections settings (T13) and the AirPlay guide (T19), so both say the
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
        case "not_answering": return i18n("AirPlay stopped answering and is being started again.")
        case "failing": return i18n("AirPlay is not running: it keeps stopping. The TV tries again every few minutes.")
        }
        return i18n("Not reachable right now. Check that the TV is on the same network.")
    }

    // How its program has been doing, short enough for the menu's header; "" when it is off or the receiver does not say.
    function when(at: string): string { return cast.daysAgo(at) === 0 ? cast.timeOf(at) : cast.shortDate(at) }
    readonly property string healthText: {
        const health = airplay.health
        if (!on || !installed || !health)
            return ""
        const parts = [health.running_since ? i18n("Running since %1", when(health.running_since))
                                            : i18n("Not running")]
        if (health.restarts > 0 && health.last_exit)
            parts.push(i18n("Restarts: %1, last %2", health.restarts, when(health.last_exit.at)))
        if (health.version)
            parts.push(i18n("UxPlay %1", health.version))
        return parts.join(" · ")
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
