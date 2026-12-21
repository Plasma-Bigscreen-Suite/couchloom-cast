import QtQuick

// The round knob at the current position of a progress line (T07, T18), as in the references.
// Put it inside the ProgressBar: it follows the bar's visual position (mirrored right-to-left).
Rectangle {
    id: knob
    readonly property Item bar: parent
    width: 14
    height: 14
    radius: 7
    visible: bar.visualPosition !== undefined
    x: bar.visualPosition * bar.width - width / 2
    anchors.verticalCenter: bar.verticalCenter
    border.width: 0
}
