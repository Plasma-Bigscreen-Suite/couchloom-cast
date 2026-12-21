import QtQuick

// The background of a settings or list row: a quiet separator, a raised tint and the mint
// ring when focused, a soft mint tint when it is the selected one of a list.
Item {
    id: bg
    property Item control
    property bool selected: false
    property bool separator: true
    property bool card: false     // queue rows are separate cards
    property real radius: 12

    Rectangle {
        anchors.fill: parent
        radius: bg.radius
        color: bg.control && bg.control.activeFocus ? Theme.alpha(Theme.mint, 0.10)
             : bg.selected ? Theme.selected
             : bg.card ? Theme.alpha(Theme.raised, 0.85) : "transparent"
    }
    Rectangle {
        visible: bg.separator && !bg.card && !(bg.control && bg.control.activeFocus)
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        anchors.leftMargin: 12
        anchors.rightMargin: 12
        height: 1
        color: Theme.line
    }
    FocusRing {
        anchors.fill: parent
        radius: bg.radius
        gap: 0
        shown: bg.control && bg.control.activeFocus
    }
}
