pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// Cast history (opt-in in TV preferences): what was cast here, newest first, grouped by day.
// OK on an entry offers Play again, Add to queue and Remove (history.replay re-resolves the
// stored link, so it plays like a new cast); Clear all asks first. When history is off the screen says so and how to turn it on; nothing is kept meanwhile.
BigscreenUI.Page {
    id: page
    objectName: "historyPage"
    readonly property string screenName: "history"
    readonly property string screenId: "T22"
    readonly property bool enabledHere: !!(cast.snapshot.settings || {})["history.enabled"]
    readonly property var entries: (cast.snapshot.history || []).map(e => Object.assign({ day: dayLabel(e.at) }, e))
    property var menuFor: null
    property Item menuOpener: null

    padding: 0
    background: SetupBackground {}

    function dayLabel(at: string): string {
        const days = cast.daysAgo(at)
        return days === 0 ? i18n("Today") : days === 1 ? i18n("Yesterday") : cast.dateText(at)
    }

    TopBar { x: 64; y: 37; width: parent.width - 128 }

    RowLayout {
        x: 90
        y: 112
        width: parent.width - 180
        BigscreenUI.Label {
            Layout.fillWidth: true
            text: i18n("Cast history")
            color: Theme.text
            font.pixelSize: Theme.title
            font.weight: Font.Bold
            font.letterSpacing: -1
            Accessible.role: Accessible.Heading
        }
        CastButton {
            id: clearButton
            objectName: "clearHistory"
            visible: page.enabledHere && page.entries.length > 0
            iconName: "edit-clear-history-symbolic"
            text: i18n("Clear all")
            KeyNavigation.down: list
            onClicked: clearConfirm.ask(clearButton)
        }
    }

    BigscreenUI.ListView {
        id: list
        objectName: "historyList"
        x: 82
        y: 190
        width: parent.width - 164
        height: parent.height - y - 30
        visible: page.enabledHere && page.entries.length > 0
        focus: visible
        leftMargin: 8
        rightMargin: 8
        topMargin: 8
        bottomMargin: 8
        spacing: 6
        model: page.entries
        KeyNavigation.up: clearButton.visible ? clearButton : null
        section.property: "day"
        section.delegate: BigscreenUI.Label {
            required property string section
            text: section
            color: Theme.mint
            font.pixelSize: Theme.meta
            font.weight: Font.Bold
            topPadding: 14
            bottomPadding: 6
            leftPadding: 16
        }
        delegate: CastRow {
            id: row
            required property var modelData
            required property int index
            width: ListView.view.width - 16
            height: 76
            objectName: "history_" + modelData.history_id
            iconName: ""
            text: modelData.title || ""
            description: [modelData.player, modelData.detail, cast.timeOf(modelData.at)].filter(x => !!x).join(" · ")
            onClicked: page.openMenu(modelData, row)
            leading: ArtImage {
                implicitWidth: 80
                implicitHeight: 45
                radius: 6
                ref: row.modelData.artwork || null
            }
            leadingPadding: 18
        }
    }

    BigscreenUI.PlaceholderMessage {
        objectName: page.enabledHere ? "historyEmpty" : "historyOff"
        anchors.centerIn: parent
        width: Math.min(680, parent.width - 160)
        visible: !list.visible
        focus: !list.visible
        iconName: "view-history-symbolic"
        text: page.enabledHere ? i18n("Nothing cast yet") : i18n("Cast history is off")
        explanation: page.enabledHere ? i18n("What you cast to this TV will show here.")
                                      : i18n("This TV doesn’t keep a list of what was cast. Turn it on in TV preferences.")
        helpfulAction: Kirigami.Action {
            text: page.enabledHere ? i18n("Back") : i18n("Open TV preferences")
            icon.name: page.enabledHere ? "go-previous-symbolic" : "configure-symbolic"
            onTriggered: page.enabledHere ? page.Window.window.closeTop() : page.Window.window.openSettings(3)
        }
    }

    function openMenu(entry: var, opener: Item): void {
        menuFor = entry
        menuOpener = opener
        menu.open()
    }

    BigscreenUI.ContextDrawer {
        id: menu
        objectName: "historyMenu"
        openFocusItem: menuColumn
        background: Rectangle { color: Theme.palette ? "#111821" : Theme.raised }
        onAboutToHide: if (page.menuOpener) page.menuOpener.forceActiveFocus()
        header: BigscreenUI.ContextDrawerHeader {
            title: page.menuFor ? page.menuFor.title || "" : ""
            subtitle: page.menuFor ? page.menuFor.player || "" : ""
            iconSource: "view-history-symbolic"
        }
        content: ColumnLayout {
            id: menuColumn
            spacing: 6
            BigscreenUI.KeyNavigationGroup.orientation: Qt.Vertical
            onActiveFocusChanged: if (activeFocus) replayRow.forceActiveFocus()
            CastRow {
                id: replayRow
                objectName: "replay"
                Layout.fillWidth: true
                iconName: "media-playback-start-symbolic"
                text: i18n("Play again")
                chevron: false
                onClicked: {
                    cast.send("history.replay", { history_id: page.menuFor.history_id, action: "play_now" })
                    menu.close()
                }
            }
            CastRow {
                objectName: "replayToQueue"
                Layout.fillWidth: true
                iconName: "media-playlist-append-symbolic"
                text: i18n("Add to queue")
                chevron: false
                onClicked: {
                    cast.send("history.replay", { history_id: page.menuFor.history_id, action: "queue" })
                    menu.close()
                }
            }
            CastRow {
                id: removeRow
                objectName: "removeEntry"
                Layout.fillWidth: true
                iconName: "list-remove-symbolic"
                text: i18n("Remove from history")
                chevron: false
                onClicked: { cast.send("history.delete", { history_id: page.menuFor.history_id }); menu.close() }
            }
            CastRow {
                objectName: "closeHistoryMenu"
                Layout.fillWidth: true
                iconName: "window-close-symbolic"
                text: i18n("Close")
                chevron: false
                onClicked: menu.close()
            }
        }
    }

    ConfirmDialog {
        id: clearConfirm
        objectName: "clearHistoryConfirm"
        title: i18n("Clear all cast history?")
        message: i18n("Everything in the list is removed from this TV.")
        confirmText: i18n("Clear all")
        onConfirmed: cast.send("history.clear", {})
    }
}
