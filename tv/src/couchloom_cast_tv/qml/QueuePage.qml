pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.bigscreen.ui as BigscreenUI

// T07 Shared queue: what is playing on the left with its progress, the numbered upcoming list
// on the right with who added each item. Focus starts on the first upcoming row; OK opens the
// remote action menu (Move up, Move down, Remove, Retry) in KDE Bigscreen UI's ContextDrawer.
BigscreenUI.Page {
    id: page
    objectName: "queuePage"
    readonly property string screenId: "T07"
    readonly property var snap: cast.snapshot
    readonly property var queue: snap.queue || {}
    readonly property var items: queue.items || []
    readonly property var np: snap.now_playing
    readonly property real inset: 148 - leftPadding
    property var menuItem: null
    property Item menuOpener: null

    background: SectionBackground {}

    TopBar { x: page.inset; y: 37; width: page.availableWidth - page.inset - 64 }

    BigscreenUI.Label {
        x: page.inset
        y: 128
        text: i18n("Shared queue")
        color: Theme.text
        font.pixelSize: Theme.title
        font.weight: Font.Bold
        font.letterSpacing: -1
        Accessible.role: Accessible.Heading
    }

    // -- now playing --------------------------------------------------------------------------
    ColumnLayout {
        id: current
        x: page.inset + 2
        y: 232
        width: 396
        spacing: 0
        BigscreenUI.Label {
            text: i18n("Now playing")
            color: Theme.text
            font.pixelSize: 22
            font.weight: Font.Bold
            Accessible.role: Accessible.Heading
        }
        BigscreenUI.ItemDelegate {
            id: currentCard
            objectName: "nowPlayingCard"
            Layout.topMargin: 26
            Layout.preferredWidth: 396
            Layout.preferredHeight: 222
            visible: !!page.np
            padding: 0
            leftPadding: 0
            rightPadding: 0
            topPadding: 0
            bottomPadding: 0
            topInset: 0
            bottomInset: 0
            leftInset: 0
            rightInset: 0
            text: page.np ? (page.np.media || {}).title || "" : ""
            Accessible.role: Accessible.Button
            Accessible.name: i18n("Now playing: %1. Open", text)
            BigscreenUI.EnterKeyHandler.enabled: true
            KeyNavigation.right: upNext
            onClicked: {
                const player = page.np ? (page.np.player || {}).id : ""
                if (player === "couchside")
                    page.Window.window.open("couchside")
                else if (player === "immich_viewer")
                    page.Window.window.open("slideshow")
                else
                    page.Window.window.open("player")
            }
            background: FocusRing { shown: currentCard.activeFocus; radius: 14 }
            contentItem: ArtImage {
                ref: page.np ? (page.np.media || {}).artwork : null
                radius: 14
                placeholderIcon: "media-playback-start-symbolic"
            }
        }
        BigscreenUI.Label {
            Layout.topMargin: 28
            Layout.fillWidth: true
            visible: !!page.np
            text: page.np ? (page.np.media || {}).title || "" : ""
            color: Theme.text
            font.pixelSize: 28
            font.weight: Font.Bold
            elide: Text.ElideRight
        }
        BigscreenUI.Label {
            Layout.topMargin: 4
            Layout.fillWidth: true
            visible: !!page.np
            text: page.np ? [(page.np.player || {}).name, (page.np.sender || {}).name].filter(x => !!x).join(" · ") : ""
            color: Theme.secondary
            font.pixelSize: Theme.body
            elide: Text.ElideRight
        }
        RowLayout {
            Layout.topMargin: 22
            Layout.fillWidth: true
            visible: !!page.np && cast.durationMs > 0
            spacing: 22
            BigscreenUI.Label {
                text: cast.durationText(cast.positionMs / 1000)
                color: Theme.text
                font.pixelSize: Theme.meta
                font.features: { "tnum": 1 }
            }
            BigscreenUI.ProgressBar {
                Layout.fillWidth: true
                from: 0
                to: Math.max(1, cast.durationMs)
                value: cast.positionMs
                Accessible.name: i18n("Playback position")
                ProgressKnob { objectName: "positionKnob"; color: Theme.mint }
            }
            BigscreenUI.Label {
                text: cast.durationText(cast.durationMs / 1000)
                color: Theme.text
                font.pixelSize: Theme.meta
                font.features: { "tnum": 1 }
            }
        }
        StatusDot {
            Layout.topMargin: 16
            visible: !!page.np && cast.live
            text: i18n("Live")
            color: Theme.warning
        }
        BigscreenUI.Label {
            Layout.topMargin: 26
            Layout.fillWidth: true
            visible: !page.np
            text: i18n("Nothing is playing. Items you queue from a phone start here in order.")
            color: Theme.secondary
            font.pixelSize: Theme.body
            wrapMode: Text.Wrap
        }
    }

    // -- up next ------------------------------------------------------------------------------
    RowLayout {
        x: 619 - page.leftPadding
        y: 232
        width: 590
        BigscreenUI.Label {
            Layout.fillWidth: true
            text: i18n("Up next · %1", page.items.length)
            color: Theme.text
            font.pixelSize: 22
            font.weight: Font.Bold
            Accessible.role: Accessible.Heading
        }
        InfoLine {
            visible: (page.queue.contributors || 0) > 0
            iconName: Theme.icon("people")
            iconColor: Theme.secondary
            color: Theme.secondary
            pixelSize: Theme.body
            bold: false
            text: page.queue.contributors === 1 ? i18n("1 person") : i18n("%1 people", page.queue.contributors)
        }
    }

    BigscreenUI.Label {
        x: 619 - page.leftPadding
        y: 262
        width: 590
        objectName: "queuePaused"
        visible: !!page.queue.paused_reason
        text: ({ awaiting_person: i18n("Paused: the current item is waiting for someone to pick a source in Stremio TV."),
                 stopped: i18n("Paused: open the first item and choose Play now to go on."),
                 tv_in_use: i18n("Waiting: something else is playing on this TV.")
              })[page.queue.paused_reason] || i18n("Paused: the player for the next item isn’t available.")
        color: Theme.warning
        font.pixelSize: Theme.meta
        wrapMode: Text.Wrap
    }

    BigscreenUI.ListView {
        id: upNext
        objectName: "upNext"
        x: 619 - page.leftPadding - 8
        y: 274
        width: 590 + 16
        height: page.height - 274 - 24
        leftMargin: 8
        rightMargin: 8
        topMargin: 10
        bottomMargin: 10
        spacing: 16
        focus: true
        model: page.items
        KeyNavigation.left: currentCard.visible ? currentCard : null
        delegate: BigscreenUI.ButtonDelegate {
            id: row
            required property var modelData
            required property int index
            width: ListView.view.width - ListView.view.leftMargin - ListView.view.rightMargin
            height: 106
            topInset: 0
            bottomInset: 0
            leftPadding: 20
            rightPadding: 24
            text: (modelData.media || {}).title || ""
            Accessible.role: Accessible.Button
            Accessible.name: i18n("%1, number %2, %3 from %4. Actions", text, index + 1,
                                  (modelData.player || {}).name || "", (modelData.sender || {}).name || "")
            onClicked: page.openMenu(modelData, row)
            onPressed: ListView.view.currentIndex = index
            background: RowBackground { control: row; card: true; radius: 14 }
            contentItem: RowLayout {
                spacing: 0
                Kirigami.Icon {
                    source: Theme.icon("grip")
                    implicitWidth: 22; implicitHeight: 22
                    color: Theme.secondary; isMask: true
                    Layout.rightMargin: 16
                }
                ArtImage {
                    ref: (row.modelData.media || {}).artwork
                    Layout.preferredWidth: 72
                    Layout.preferredHeight: 72
                    radius: 8
                }
                ColumnLayout {
                    Layout.leftMargin: 22
                    Layout.fillWidth: true
                    spacing: 4
                    BigscreenUI.Label {
                        Layout.fillWidth: true
                        text: row.text
                        color: Theme.text
                        font.pixelSize: 22
                        font.weight: Font.Bold
                        elide: Text.ElideRight
                        Accessible.ignored: true
                    }
                    BigscreenUI.Label {
                        Layout.fillWidth: true
                        text: [(row.modelData.player || {}).name, (row.modelData.sender || {}).name].filter(x => !!x).join(" · ")
                              + (row.modelData.status === "failed" ? " · " + i18n("Couldn’t play") : "")
                        color: row.modelData.status === "failed" ? Theme.warning : Theme.secondary
                        font.pixelSize: 18
                        elide: Text.ElideRight
                        Accessible.ignored: true
                    }
                }
                BigscreenUI.Label {
                    text: (row.modelData.media || {}).live ? i18n("Live")
                          : cast.durationText((row.modelData.media || {}).duration)
                    color: Theme.secondary
                    font.pixelSize: 18
                    font.features: { "tnum": 1 }
                    Accessible.ignored: true
                }
                Kirigami.Icon {
                    Layout.leftMargin: 28
                    source: Theme.icon("more")
                    implicitWidth: 22; implicitHeight: 22
                    color: Theme.text; isMask: true
                }
            }
        }
    }

    BigscreenUI.PlaceholderMessage {
        objectName: "queueEmpty"
        x: 619 - page.leftPadding
        y: 330
        width: 590
        visible: page.items.length === 0
        iconName: "media-playlist-append-symbolic"
        text: i18n("Nothing up next")
        explanation: i18n("Phones and guests add to this queue with Add to queue.")
    }

    // -- the remote action menu ---------------------------------------------------------------
    function openMenu(item: var, opener: Item): void {
        menuItem = item
        menuOpener = opener
        menu.open()
    }

    function focusFirst(column: Item): void {
        for (let i = 0; i < column.children.length; i++) {
            const c = column.children[i]
            if (c.visible && c.enabled && c.activeFocusOnTab !== false && c.focusPolicy !== undefined) {
                c.forceActiveFocus()
                return
            }
        }
    }

    function itemIndex(item: var): int {
        for (let i = 0; i < items.length; i++)
            if (items[i].item_id === item.item_id)
                return i
        return -1
    }

    function move(item: var, delta: int): void {
        const i = itemIndex(item)
        const target = i + delta
        if (i < 0 || target < 0 || target >= items.length)
            return
        // "before" names the item it goes in front of (null: the end)
        const before = delta < 0 ? items[target].item_id
                     : (target + 1 < items.length ? items[target + 1].item_id : null)
        cast.send("queue.move", { item_id: item.item_id, before: before, base_revision: (snap.queue || {}).revision ?? snap.revision })
        upNext.currentIndex = target
    }

    BigscreenUI.ContextDrawer {
        id: menu
        objectName: "queueMenu"
        openFocusItem: actions
        background: Rectangle { color: Theme.palette ? "#111821" : Theme.raised }
        onAboutToHide: if (page.menuOpener) page.menuOpener.forceActiveFocus()
        header: BigscreenUI.ContextDrawerHeader {
            title: page.menuItem ? (page.menuItem.media || {}).title || "" : ""
            subtitle: page.menuItem ? i18n("Added by %1", (page.menuItem.sender || {}).name || "") : ""
            iconSource: "media-playlist-append-symbolic"
        }
        content: ColumnLayout {
            id: actions
            spacing: 6
            BigscreenUI.KeyNavigationGroup.orientation: Qt.Vertical
            onActiveFocusChanged: if (activeFocus) page.focusFirst(actions)
            readonly property var can: page.menuItem ? (page.menuItem.can || []) : []
            readonly property int at: page.menuItem ? page.itemIndex(page.menuItem) : -1
            CastRow {
                objectName: "startQueue"
                Layout.fillWidth: true
                visible: actions.at === 0 && ["stopped", "tv_in_use"].indexOf(page.queue.paused_reason) >= 0
                iconName: "media-playback-start-symbolic"
                text: i18n("Play now")
                chevron: false
                onClicked: { cast.send("queue.skip", {}); menu.close() }
            }
            CastRow {
                id: firstAction
                objectName: "moveUp"
                Layout.fillWidth: true
                iconName: "go-up-symbolic"
                text: i18n("Move up")
                chevron: false
                enabled: actions.can.indexOf("move") >= 0 && actions.at > 0
                onClicked: { page.move(page.menuItem, -1); menu.close() }
            }
            CastRow {
                objectName: "moveDown"
                Layout.fillWidth: true
                iconName: "go-down-symbolic"
                text: i18n("Move down")
                chevron: false
                enabled: actions.can.indexOf("move") >= 0 && actions.at >= 0 && actions.at < page.items.length - 1
                onClicked: { page.move(page.menuItem, 1); menu.close() }
            }
            CastRow {
                objectName: "retry"
                Layout.fillWidth: true
                visible: actions.can.indexOf("retry") >= 0
                iconName: "view-refresh-symbolic"
                text: i18n("Try again")
                chevron: false
                onClicked: { cast.send("queue.retry", { item_id: page.menuItem.item_id }); menu.close() }
            }
            CastRow {
                objectName: "remove"
                Layout.fillWidth: true
                iconName: "list-remove-symbolic"
                text: i18n("Remove from queue")
                chevron: false
                enabled: actions.can.indexOf("remove") >= 0
                onClicked: { cast.send("queue.remove", { item_id: page.menuItem.item_id }); menu.close() }
            }
            CastRow {
                objectName: "close"
                Layout.fillWidth: true
                iconName: "window-close-symbolic"
                text: i18n("Close")
                chevron: false
                onClicked: menu.close()
            }
        }
    }
}
