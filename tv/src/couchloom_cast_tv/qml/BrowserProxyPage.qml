pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.bigscreen.ui as BigscreenUI

// T24 Proxy configuration: what the owner's reverse proxy needs to reach this TV, as text for
// Caddy or nginx written by the receiver (browser.config), and as a QR code to take it along.
BigscreenUI.Page {
    id: page
    objectName: "browserProxyPage"
    readonly property string screenName: "browserProxy"
    readonly property string screenId: "T24"
    readonly property var browser: cast.snapshot.browser || {}
    readonly property var upstream: browser.upstream || {}
    readonly property bool overLan: upstream.place === "lan"
    property string proxy: "caddy"
    property string configText: ""
    property string asked: ""           // the request whose answer is wanted

    padding: 0
    background: SetupBackground {}

    function ask(kind: string): void {
        proxy = kind
        asked = cast.send("browser.config", { proxy: kind })
    }
    Component.onCompleted: ask("caddy")
    Connections {
        target: cast
        function onCommandFinished(id, command, ok, result, error) {
            if (command === "browser.config" && ok && (page.asked === "" || id === page.asked))
                page.configText = result.text
        }
    }

    TopBar { x: 64; y: 37; width: parent.width - 128 }

    BigscreenUI.Label {
        id: heading
        x: 90
        y: 104
        text: i18n("Proxy configuration")
        color: Theme.text
        font.pixelSize: Theme.title - 8
        font.weight: Font.Bold
        font.letterSpacing: -1
        Accessible.role: Accessible.Heading
    }
    BigscreenUI.Label {
        x: 90
        y: 162
        width: 690
        text: page.overLan
              ? i18n("Forward everything to %1, with the Host, Origin and X-Couchloom-Proxy headers and WebSocket.", page.upstream.url || "")
              : i18n("Forward everything to %1, with the Host and Origin headers and WebSocket.", page.upstream.url || "")
        color: Theme.secondary
        font.pixelSize: 18
        wrapMode: Text.Wrap
        maximumLineCount: 2
        elide: Text.ElideRight
    }

    // The text scrolls with Up and Down while it has focus; at its end the focus moves on.
    FocusScope {
        id: textBox
        objectName: "proxyText"
        x: 90
        y: 226
        width: 690
        height: 366
        activeFocusOnTab: true
        readonly property real step: 80
        readonly property real end: Math.max(0, textFlick.contentHeight - textFlick.height)
        Accessible.role: Accessible.StaticText
        Accessible.name: page.configText
        Keys.onDownPressed: {
            if (textFlick.contentY < end - 1)
                textFlick.contentY = Math.min(end, textFlick.contentY + step)
            else
                buttons.focusChosen()
        }
        Keys.onUpPressed: textFlick.contentY = Math.max(0, textFlick.contentY - step)
        Rectangle {
            anchors.fill: parent
            radius: Theme.buttonRadius
            color: Theme.palette ? Theme.canvas : Theme.raised
            border.width: 1
            border.color: Theme.line
        }
        FocusRing { anchors.fill: parent; shown: textBox.activeFocus }
        Flickable {
            id: textFlick
            anchors.fill: parent
            anchors.margins: 16
            contentHeight: code.implicitHeight
            clip: true
            interactive: false
            BigscreenUI.Label {
                id: code
                width: textFlick.width
                // a tab as two spaces: the certificate's line is cut here and whole in the QR code
                text: page.configText.replace(/\t/g, "  ").split("\n")
                      .map(line => line.length > 76 ? line.slice(0, 75) + "…" : line).join("\n")
                textFormat: Text.PlainText
                color: Theme.text
                font.family: "monospace"
                font.pixelSize: 14
                lineHeight: 1.15
                wrapMode: Text.NoWrap
                clip: true
                Accessible.ignored: true
            }
        }
    }

    RowLayout {
        id: buttons
        x: 90
        y: 622
        spacing: 22
        BigscreenUI.KeyNavigationGroup.orientation: Qt.Horizontal
        function focusChosen(): void { (page.proxy === "nginx" ? nginxButton : caddyButton).forceActiveFocus() }
        CastButton {
            id: caddyButton
            objectName: "caddyButton"
            focus: true
            primary: page.proxy === "caddy"
            text: "Caddy"
            KeyNavigation.up: textBox
            onClicked: page.ask("caddy")
        }
        CastButton {
            id: nginxButton
            objectName: "nginxButton"
            primary: page.proxy === "nginx"
            text: "nginx"
            KeyNavigation.up: textBox
            onClicked: page.ask("nginx")
        }
        CastButton {
            objectName: "proxyDone"
            iconName: "dialog-ok-symbolic"
            text: i18n("Done")
            KeyNavigation.up: textBox
            onClicked: page.Window.window.closeTop()
        }
    }

    ColumnLayout {
        x: 820
        y: 120
        width: 400
        spacing: 18
        QrPanel {
            objectName: "proxyQr"
            implicitWidth: 400
            implicitHeight: 400
            text: page.configText
            busy: page.configText === ""
            label: i18n("The proxy configuration as text")
        }
        BigscreenUI.Label {
            Layout.fillWidth: true
            horizontalAlignment: Text.AlignHCenter
            text: page.overLan ? i18n("Scan to copy the whole text. It holds this TV’s secret for the proxy: keep it to yourself.")
                               : i18n("Scan to copy the whole text.")
            color: Theme.text
            font.pixelSize: Theme.meta
            wrapMode: Text.Wrap
        }
        BigscreenUI.Label {
            Layout.fillWidth: true
            horizontalAlignment: Text.AlignHCenter
            text: i18n("Step by step, for other proxies too: %1", "github.com/Plasma-Bigscreen-Suite/couchloom-cast › web/docs/DEPLOY.md")
            color: Theme.secondary
            font.pixelSize: Theme.small
            wrapMode: Text.Wrap
        }
    }
}
