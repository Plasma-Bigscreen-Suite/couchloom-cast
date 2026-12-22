pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.bigscreen.ui as BigscreenUI

// The right-hand panel of Settings: a title, one line about it and its rows. The rows scroll
// to keep the focused one in view. Left (or Back) returns to the category list.
FocusScope {
    id: pane
    property string title: ""
    property string subtitle: ""
    property Item categories: null        // where Left and Back go
    default property alias rows: column.data
    readonly property alias column: column

    // Focus the first focusable row.
    function focusFirst(): void {
        for (let i = 0; i < column.children.length; i++) {
            const c = column.children[i]
            if (c.visible && c.enabled && c.focusPolicy !== undefined && c.focusPolicy !== Qt.NoFocus) {
                c.forceActiveFocus()
                return
            }
        }
        pane.forceActiveFocus()
    }

    Keys.onLeftPressed: (event) => {
        if (pane.categories && !LayoutMirroring.enabled) {
            pane.categories.forceActiveFocus()
            event.accepted = true
        } else {
            event.accepted = false
        }
    }
    Keys.onRightPressed: (event) => {
        if (pane.categories && LayoutMirroring.enabled) {
            pane.categories.forceActiveFocus()
            event.accepted = true
        } else {
            event.accepted = false
        }
    }
    BigscreenUI.BackHandler.enabled: !!pane.categories
    BigscreenUI.BackHandler.onActivated: pane.categories.forceActiveFocus()

    Rectangle {
        anchors.fill: parent
        radius: 20
        color: Theme.palette ? Qt.rgba(0.09, 0.122, 0.153, 0.72) : Theme.raised
        border.width: 1
        border.color: Theme.alpha(Theme.text, 0.1)
    }

    BigscreenUI.Label {
        id: heading
        x: 32
        y: 28
        width: parent.width - 64
        text: pane.title
        color: Theme.text
        font.pixelSize: Theme.heading
        font.weight: Font.Bold
        elide: Text.ElideRight
        Accessible.role: Accessible.Heading
    }
    BigscreenUI.Label {
        id: sub
        anchors.top: heading.bottom
        anchors.topMargin: 10
        x: 32
        width: parent.width - 64
        text: pane.subtitle
        visible: text !== ""
        color: Theme.secondary
        font.pixelSize: 17
        elide: Text.ElideRight
    }

    Flickable {
        id: flick
        // the rows sit inside by the focus ring's width, so the ring is never clipped
        x: 20 - Theme.focusWidth - Theme.focusGap
        y: 118 - Theme.focusWidth - Theme.focusGap
        width: parent.width - 2 * x
        height: parent.height - y - 8
        contentHeight: column.implicitHeight + 2 * (Theme.focusWidth + Theme.focusGap)
        clip: true
        interactive: false
        boundsBehavior: Flickable.StopAtBounds
        Behavior on contentY { NumberAnimation { duration: Theme.quick; easing.type: Easing.OutCubic } }

        ColumnLayout {
            id: column
            x: Theme.focusWidth + Theme.focusGap
            y: Theme.focusWidth + Theme.focusGap
            width: flick.width - 2 * x
            spacing: 4
            BigscreenUI.KeyNavigationGroup.orientation: Qt.Vertical
        }
    }

    // keep the focused row in view
    Connections {
        target: pane.Window.window
        function onActiveFocusItemChanged() {
            const item = pane.Window.window ? pane.Window.window.activeFocusItem : null
            if (!item || !pane.activeFocus)
                return
            let row = item
            while (row && row.parent !== column)
                row = row.parent
            if (!row)
                return
            const top = row.y - 8
            const bottom = row.y + row.height + 12
            if (top < flick.contentY)
                flick.contentY = Math.max(0, top)
            else if (bottom > flick.contentY + flick.height)
                flick.contentY = Math.min(flick.contentHeight - flick.height, bottom - flick.height)
        }
    }
}
