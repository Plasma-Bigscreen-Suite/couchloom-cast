import QtQuick

// The Couchloom Cast loop mark (mint and lavender), at the sizes in the references. Its size
// comes from `size` only, so a layout can place it without feeding back into the picture size.
Item {
    property real size: 28
    implicitWidth: size
    implicitHeight: Math.round(size * 42 / 48)
    Accessible.ignored: true

    Image {
        anchors.fill: parent
        source: Qt.resolvedUrl("../data/couchloom-cast-mark.svg")
        sourceSize.width: Math.ceil(parent.size * 3)
        sourceSize.height: Math.ceil(parent.size * 3 * 42 / 48)
        fillMode: Image.PreserveAspectFit
        smooth: true
    }
}
