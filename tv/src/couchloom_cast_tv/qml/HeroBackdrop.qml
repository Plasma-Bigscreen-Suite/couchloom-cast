import QtQuick

// A full-screen picture framed like the references: the image covers the screen, zoomed a
// little and anchored (alignX, alignY: 0 left/top ... 1 right/bottom of the overflow), with a
// scrim on the left only so the text there stays readable. Used for T02's artwork.
Item {
    id: hero
    property alias source: image.source
    property real zoom: 1.2
    property real alignX: 0.81
    property real alignY: 1
    property real scrim: 0.92            // darkness at the left edge
    readonly property bool ready: image.status === Image.Ready
    clip: true

    Image {
        id: image
        readonly property real cover: Math.max(hero.width / Math.max(1, implicitWidth),
                                               hero.height / Math.max(1, implicitHeight)) * hero.zoom
        width: implicitWidth * cover
        height: implicitHeight * cover
        x: -(width - hero.width) * hero.alignX
        y: -(height - hero.height) * hero.alignY
        fillMode: Image.Stretch
        asynchronous: true
        smooth: true
        mipmap: true
        opacity: hero.ready ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: Theme.panelMs } }
    }

    Rectangle {
        anchors.fill: parent
        visible: hero.ready
        gradient: Gradient {
            orientation: Gradient.Horizontal
            GradientStop { position: 0.0; color: Theme.alpha(Theme.canvas, hero.scrim) }
            GradientStop { position: 0.28; color: Theme.alpha(Theme.canvas, hero.scrim * 0.72) }
            GradientStop { position: 0.52; color: Theme.alpha(Theme.canvas, hero.scrim * 0.25) }
            GradientStop { position: 0.72; color: Theme.alpha(Theme.canvas, 0) }
        }
    }
    // the bottom rail of cards needs a little help too
    Rectangle {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        height: parent.height * 0.4
        visible: hero.ready
        gradient: Gradient {
            GradientStop { position: 0.0; color: Theme.alpha(Theme.canvas, 0) }
            GradientStop { position: 1.0; color: Theme.alpha(Theme.canvas, 0.55) }
        }
    }
}
