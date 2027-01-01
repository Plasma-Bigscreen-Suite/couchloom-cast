pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// T25 Test of browser access: what the receiver found when it opened its own public address, step
// by step, each with a plain reason and what to change.
BigscreenUI.Page {
    id: page
    objectName: "browserTestPage"
    readonly property string screenName: "browserTest"
    readonly property string screenId: "T25"
    readonly property var browser: cast.snapshot.browser || {}
    readonly property bool checking: !!browser.checking
    readonly property var last: browser.last || null
    readonly property var steps: last && !checking ? last.steps : []

    padding: 0
    background: SetupBackground {}

    function look(state: string): var {
        switch (state) {
        case "pass": return { icon: "dialog-ok-symbolic", color: Theme.mint, text: i18n("Passed") }
        case "warn": return { icon: "dialog-warning-symbolic", color: Theme.warning, text: i18n("Warning") }
        case "fail": return { icon: "dialog-error-symbolic", color: Theme.danger, text: i18n("Failed") }
        }
        return { icon: "list-remove-symbolic", color: Theme.secondary, text: i18n("Not reached") }
    }

    TopBar { x: 64; y: 37; width: parent.width - 128 }

    BigscreenUI.Label {
        x: 90
        y: 104
        width: parent.width - 180
        text: page.checking ? i18n("Testing…")
              : !page.last ? i18n("Not tested yet")
              : page.last.ok ? i18n("Browser access works") : i18n("Browser access has a problem")
        objectName: "testHeading"
        color: Theme.text
        font.pixelSize: Theme.title - 8
        font.weight: Font.Bold
        font.letterSpacing: -1
        Accessible.role: Accessible.Heading
    }
    BigscreenUI.Label {
        x: 90
        y: 160
        width: parent.width - 180
        text: page.browser.origin || ""
        color: Theme.secondary
        font.pixelSize: 18
        elide: Text.ElideRight
    }

    BigscreenUI.BusyIndicator {
        objectName: "testBusy"
        anchors.centerIn: parent
        visible: page.checking && cast.awake
        running: page.checking
    }

    ColumnLayout {
        x: 90
        y: 204
        width: parent.width - 180
        spacing: 2
        Repeater {
            model: page.steps
            delegate: RowLayout {
                id: line
                required property var modelData
                readonly property var shown: page.look(modelData.state)
                objectName: "step_" + modelData.id
                readonly property string reasonText: modelData.reason
                    ? BrowserText.reason(modelData.reason, modelData.detail || "") : shown.text
                Layout.fillWidth: true
                Layout.preferredHeight: 48
                spacing: 16
                Kirigami.Icon {
                    source: line.shown.icon
                    implicitWidth: 22
                    implicitHeight: 22
                    color: line.shown.color
                    isMask: true
                }
                BigscreenUI.Label {
                    Layout.preferredWidth: 220
                    text: BrowserText.step(line.modelData.id)
                    color: Theme.text
                    font.pixelSize: Theme.body
                    font.weight: Font.DemiBold
                    elide: Text.ElideRight
                }
                BigscreenUI.Label {
                    Layout.fillWidth: true
                    text: line.reasonText
                    color: line.modelData.reason ? line.shown.color : Theme.secondary
                    font.pixelSize: Theme.meta
                    wrapMode: Text.Wrap
                    maximumLineCount: 2
                    elide: Text.ElideRight
                }
            }
        }
    }

    RowLayout {
        x: 90
        y: 630
        spacing: 22
        BigscreenUI.KeyNavigationGroup.orientation: Qt.Horizontal
        CastButton {
            objectName: "testDone"
            focus: true
            primary: true
            iconName: "dialog-ok-symbolic"
            text: i18n("Done")
            onClicked: page.Window.window.closeTop()
        }
        CastButton {
            objectName: "testAgain"
            iconName: "view-refresh-symbolic"
            text: i18n("Test again")
            onClicked: if (!page.checking) cast.send("browser.test", {})
        }
    }
}
