pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.bigscreen.ui as BigscreenUI

// T23 Browser access: the HTTPS address iPhones and guests open, where the owner's reverse proxy
// runs, its configuration (T24), the test (T25) and the iPhone's first steps (T26). Everything
// comes from the snapshot's `browser` block; the receiver checks and stores the settings.
SettingsPane {
    id: pane
    objectName: "browserPane"
    readonly property var browser: cast.snapshot.browser || {}
    readonly property var upstream: browser.upstream || {}
    readonly property bool hasAddress: !!browser.origin
    title: i18n("Browser access (iPhone and guests)")
    subtitle: browser.state === "problem" ? i18n("Problem · %1", BrowserText.problem(browser))
              : browser.state === "set_up" ? i18n("Set up")
              : i18n("Off · iPhones and guests need a secure address for this TV")

    // Turned off (here or from a phone): the other rows are disabled, so the first one gets the focus.
    onHasAddressChanged: if (!hasAddress) Qt.callLater(() => { addressRow.focus = true })

    function set(key: string, value: var): void { cast.send("settings.set", { key: key, value: value }) }
    function testText(): string {
        const last = browser.last
        if (!last)
            return i18n("Not tested yet")
        return last.ok ? i18n("Every step passed · %1", BrowserText.testedAt(last))
                       : i18n("Found a problem · %1", BrowserText.testedAt(last))
    }

    CastRow {
        id: addressRow
        objectName: "browserAddress"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        iconName: "internet-services-symbolic"
        text: i18n("Address")
        value: pane.browser.origin || i18n("Not set")
        valueColor: pane.hasAddress ? Theme.secondary : Theme.warning
        onClicked: addressDialog.ask(pane.browser.origin || "https://", addressRow)
    }
    CastRow {
        id: placeRow
        objectName: "proxyPlace"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        iconName: "network-server-symbolic"
        text: i18n("Reverse proxy runs on")
        value: pane.upstream.proxy_address || i18n("This TV")
        onClicked: placeMenu.open()
    }
    CastRow {
        objectName: "proxyConfig"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        enabled: pane.hasAddress
        iconName: "text-x-generic-symbolic"
        text: i18n("Proxy configuration")
        value: pane.upstream.url || ""
        onClicked: pane.Window.window.open("browserProxy")
    }
    CastRow {
        objectName: "browserTest"
        Layout.fillWidth: true
        Layout.preferredHeight: 72
        enabled: pane.hasAddress
        iconName: "network-connect-symbolic"
        text: i18n("Test")
        description: pane.testText()
        value: pane.browser.checking ? i18n("Testing…") : ""
        valueColor: Theme.mint
        onClicked: {
            cast.send("browser.test", {})
            pane.Window.window.open("browserTest")
        }
    }
    CastRow {
        objectName: "browserPhone"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        enabled: pane.hasAddress
        iconName: "smartphone-symbolic"
        text: i18n("Set up an iPhone")
        onClicked: pane.Window.window.open("browserPhone")
    }
    CastRow {
        id: offRow
        objectName: "browserOff"
        Layout.fillWidth: true
        Layout.preferredHeight: 64
        separator: false
        enabled: pane.hasAddress
        iconName: "network-disconnect-symbolic"
        text: i18n("Turn off")
        chevron: false
        onClicked: offConfirm.ask(offRow)
    }

    TextDialog {
        id: addressDialog
        objectName: "browserAddressDialog"
        label: i18n("Secure address, such as https://cast.example.com")
        placeholder: "https://"
        maximumLength: 200
        onSaved: (value) => pane.set("browser.origin", value)
    }
    TextDialog {
        id: computerDialog
        objectName: "proxyAddressDialog"
        label: i18n("Address of the proxy’s computer. Only it may connect.")
        placeholder: "192.168.1.5"
        onSaved: (value) => pane.set("browser.proxy_address", value)
    }
    ConfirmDialog {
        id: offConfirm
        objectName: "browserOffConfirm"
        title: i18n("Turn off browser access?")
        message: i18n("iPhones and guests can no longer reach this TV in a browser. Turning it on again needs a new proxy configuration if the proxy runs on another computer.")
        confirmText: i18n("Turn off")
        onConfirmed: cast.send("browser.off", {})
    }
    BigscreenUI.ContextDrawer {
        id: placeMenu
        objectName: "proxyPlaceMenu"
        property bool askAddress: false
        openFocusItem: placeColumn
        background: Rectangle { color: Theme.palette ? "#111821" : Theme.raised }
        onAboutToHide: placeRow.forceActiveFocus()
        onClosed: {
            if (askAddress)
                computerDialog.ask(pane.upstream.proxy_address || "", placeRow)
            askAddress = false
        }
        header: BigscreenUI.ContextDrawerHeader {
            title: i18n("Reverse proxy runs on")
            subtitle: i18n("Another computer connects over your home network, encrypted.")
            iconSource: "network-server-symbolic"
        }
        content: ColumnLayout {
            id: placeColumn
            spacing: 6
            BigscreenUI.KeyNavigationGroup.orientation: Qt.Vertical
            onActiveFocusChanged: if (activeFocus) (pane.upstream.proxy_address ? onComputer : onTv).forceActiveFocus()
            CastRow {
                id: onTv
                objectName: "proxyOnTv"
                Layout.fillWidth: true
                iconName: "tv-symbolic"
                text: i18n("This TV")
                selected: !pane.upstream.proxy_address
                chevron: false
                onClicked: {
                    if (pane.upstream.proxy_address)
                        pane.set("browser.proxy_address", null)
                    placeMenu.close()
                }
            }
            CastRow {
                id: onComputer
                objectName: "proxyOnComputer"
                Layout.fillWidth: true
                iconName: "computer-symbolic"
                text: i18n("Another computer")
                value: pane.upstream.proxy_address || ""
                selected: !!pane.upstream.proxy_address
                onClicked: { placeMenu.askAddress = true; placeMenu.close() }
            }
        }
    }
}
