import QtQuick

// The raised panel behind dialogs and cards over media.
Rectangle {
    radius: Theme.panelRadius
    color: Theme.palette ? "#151D26" : Theme.raised
    border.width: 1
    border.color: Theme.line
}
