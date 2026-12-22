import QtQuick
import QtQuick.Shapes

// The canvas with the reference's soft teal light from the top right corner. A still radial
// gradient (nothing moves, so reduced motion changes nothing); a plain canvas when an accessible
// system theme is in use.
Rectangle {
    id: canvas
    color: Theme.canvas

    Shape {
        anchors.fill: parent
        visible: Theme.palette
        preferredRendererType: Shape.CurveRenderer
        ShapePath {
            strokeWidth: -1
            fillGradient: RadialGradient {
                centerX: canvas.width; centerY: 0
                centerRadius: canvas.width * 0.58
                focalX: centerX; focalY: centerY
                GradientStop { position: 0; color: Qt.rgba(0.1, 0.22, 0.26, 1) }
                GradientStop { position: 0.45; color: Qt.rgba(0.07, 0.15, 0.18, 0.55) }
                GradientStop { position: 1; color: Qt.rgba(0.047, 0.067, 0.094, 0) }
            }
            startX: 0; startY: 0
            PathLine { x: canvas.width; y: 0 }
            PathLine { x: canvas.width; y: canvas.height }
            PathLine { x: 0; y: canvas.height }
            PathLine { x: 0; y: 0 }
        }
    }
}
