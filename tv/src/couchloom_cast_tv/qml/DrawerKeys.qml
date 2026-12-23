import QtQuick
import QtQuick.Templates as T

// Keeps the remote's keys in an open drawer. When the list of choices of a CastComboRow closes, Qt
// Quick gives the focus to the page under the drawer although the drawer is still open: the page
// would get the D-pad. A direct child of the column that holds the drawer's rows.
Item {
    id: keys
    objectName: "drawerKeys"
    required property var target      // the drawer
    visible: false                      // takes no room between the rows

    function keep(): void {
        const top = T.Overlay.overlay
        if (!keys.target.opened || !top)
            return
        for (let item = Window.window.activeFocusItem; item; item = item.parent)
            if (item === top)
                return                  // in the drawer, or in a list or question over it
        const row = Array.from(parent.children).find(c => c.focus && c.visible)
        if (row)
            row.forceActiveFocus()
    }
    Connections {
        target: keys.Window.window
        function onActiveFocusItemChanged() { Qt.callLater(keys.keep) }
    }
}
