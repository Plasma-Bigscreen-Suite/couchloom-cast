pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// T13–T16 and T23 Settings: the categories on the left (selection follows focus), the chosen one's rows
// in a panel on the right. Right or OK enters the panel; Left or Back returns to the categories.
BigscreenUI.Page {
    id: page
    objectName: "settingsPage"
    readonly property string screenId: ["T13", "T14", "T15", "T16", "T23"][current]
    readonly property real inset: 148 - leftPadding
    property int current: 0
    readonly property int browserAccess: 4     // the category App.openBrowserAccess() opens

    background: SectionBackground {}

    // Open a category and put focus on its first row (from other screens and tests).
    function choose(index: int): void {
        current = index
        Qt.callLater(() => { if (pane.item) pane.item.focusFirst() })
    }
    function showDevice(deviceId: string): void {
        choose(2)
        Qt.callLater(() => { if (pane.item && pane.item.show) pane.item.show(deviceId) })
    }
    function focusCategories(): void { categoryRepeater.itemAt(current).forceActiveFocus() }

    TopBar { x: page.inset; y: 37; width: page.availableWidth - page.inset - 64 }

    BigscreenUI.Label {
        x: page.inset
        y: 112
        text: i18n("Settings")
        color: Theme.text
        font.pixelSize: Theme.title
        font.weight: Font.Bold
        font.letterSpacing: -1
        Accessible.role: Accessible.Heading
    }

    ColumnLayout {
        id: categories
        objectName: "settingsCategories"
        x: page.inset - 3
        y: 219
        width: 311
        spacing: 16
        focus: true
        BigscreenUI.KeyNavigationGroup.orientation: Qt.Vertical
        Repeater {
            id: categoryRepeater
            model: [
                { text: i18n("Connections"), icon: Theme.icon("plug") },
                { text: i18n("Default players"), icon: "window-symbolic" },
                { text: i18n("Phone permissions"), icon: "smartphone-symbolic" },
                { text: i18n("TV preferences"), icon: "configure-symbolic" },
                { text: i18n("Browser access"), icon: "internet-services-symbolic" }
            ]
            delegate: CastRow {
                id: category
                required property var modelData
                required property int index
                objectName: "category" + index
                Layout.fillWidth: true
                Layout.preferredHeight: 60
                focus: index === page.current
                iconName: modelData.icon
                text: modelData.text
                selected: page.current === index
                separator: false
                chevron: false
                textItem.font.weight: selected ? Font.Bold : Font.Normal
                textItem.font.pixelSize: 21
                onActiveFocusChanged: if (activeFocus) page.current = index
                onClicked: if (pane.item) pane.item.focusFirst()
                Keys.onRightPressed: (event) => {
                    if (!LayoutMirroring.enabled && pane.item) { pane.item.focusFirst(); event.accepted = true }
                    else event.accepted = false
                }
                Keys.onLeftPressed: (event) => {
                    if (LayoutMirroring.enabled && pane.item) { pane.item.focusFirst(); event.accepted = true }
                    else event.accepted = false
                }
            }
        }
    }

    Loader {
        id: pane
        objectName: "settingsPane"
        x: 491 - page.leftPadding
        y: 198
        width: page.availableWidth - x - 60
        height: Math.min(475, page.height - y - 46)
        sourceComponent: [connections, players, permissions, preferences, browser][page.current]
        onLoaded: item.categories = Qt.binding(() => categoryRepeater.itemAt(page.current))
    }

    Component { id: connections; ConnectionsPane {} }
    Component { id: players; PlayersPane {} }
    Component { id: permissions; PermissionsPane {} }
    Component { id: preferences; PreferencesPane {} }
    Component { id: browser; BrowserPane {} }
}
