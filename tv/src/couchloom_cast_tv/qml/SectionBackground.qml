import QtQuick

// Behind every rail section: the canvas with its soft top-right light, optional artwork framed
// like the references (HeroBackdrop), and the 96-unit rail band with its hairline. KDE Bigscreen
// UI's Sidebar is narrower (84) and draws only a fade, so the band is drawn here, under it.
Item {
    id: bg
    property var artwork: null
    property real railWidth: Theme.railWidth
    readonly property bool hasArtwork: artwork !== null && artwork !== undefined && artwork !== ""

    CanvasGlow { anchors.fill: parent }
    HeroBackdrop {
        anchors.fill: parent
        visible: bg.hasArtwork
        source: bg.hasArtwork && cast.artRevision >= 0 ? cast.art(bg.artwork) : ""
    }
    Rectangle {
        width: bg.railWidth
        height: parent.height
        color: Theme.rail
        Rectangle { anchors.right: parent.right; width: 1; height: parent.height; color: Theme.line }
    }
}
