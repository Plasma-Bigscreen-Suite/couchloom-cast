import QtQuick

// The focus mark: a 3-unit mint ring with a narrow dark gap, drawn outside the item it marks
// (anchors.fill the item). Lists and pages leave room for it so it is never clipped.
Item {
    id: ring
    property bool shown: false
    property real radius: Theme.buttonRadius
    property real gap: Theme.focusGap
    readonly property real outset: gap + Theme.focusWidth
    visible: shown
    opacity: shown ? 1 : 0
    Behavior on opacity { NumberAnimation { duration: Theme.quick } }

    Rectangle {  // the dark separation
        anchors.fill: parent
        anchors.margins: -ring.gap
        radius: ring.radius + ring.gap
        color: "transparent"
        border.width: ring.gap
        border.color: Theme.alpha(Theme.canvas, 0.85)
    }
    Rectangle {
        anchors.fill: parent
        anchors.margins: -ring.outset
        radius: ring.radius + ring.outset
        color: "transparent"
        border.width: Theme.focusWidth
        border.color: Theme.mint
    }
}
