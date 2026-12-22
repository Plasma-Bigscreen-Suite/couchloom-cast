import QtQuick

// The raised card a decision sits on over another app: dark, slightly translucent, with a hairline.
Rectangle {
    radius: 22
    color: Theme.palette ? Qt.rgba(0.075, 0.098, 0.125, 0.94) : Theme.raised
    border.width: 1
    border.color: Theme.alpha(Theme.text, 0.12)
}
