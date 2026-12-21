import QtQuick
import QtQuick.Shapes

// The AirPlay symbol (a screen with a triangle at its base), drawn as strokes: the KDE icon
// theme has no AirPlay icon.
Item {
    id: glyph
    property color color: Theme.mint
    property real stroke: width * 0.07
    implicitWidth: 156
    implicitHeight: 140
    Accessible.ignored: true

    readonly property real w: width
    readonly property real h: height * 0.8
    readonly property real r: w * 0.12
    readonly property real gap: w * 0.2

    Shape {
    anchors.fill: parent
    preferredRendererType: Shape.CurveRenderer
    ShapePath {
        strokeColor: glyph.color
        strokeWidth: glyph.stroke
        fillColor: "transparent"
        capStyle: ShapePath.RoundCap
        joinStyle: ShapePath.RoundJoin
        // the screen, open at the bottom middle
        startX: glyph.w / 2 - glyph.gap; startY: glyph.h - glyph.stroke / 2
        PathLine { x: glyph.r + glyph.stroke / 2; y: glyph.h - glyph.stroke / 2 }
        PathArc { x: glyph.stroke / 2; y: glyph.h - glyph.r - glyph.stroke / 2; radiusX: glyph.r; radiusY: glyph.r }
        PathLine { x: glyph.stroke / 2; y: glyph.r + glyph.stroke / 2 }
        PathArc { x: glyph.r + glyph.stroke / 2; y: glyph.stroke / 2; radiusX: glyph.r; radiusY: glyph.r }
        PathLine { x: glyph.w - glyph.r - glyph.stroke / 2; y: glyph.stroke / 2 }
        PathArc { x: glyph.w - glyph.stroke / 2; y: glyph.r + glyph.stroke / 2; radiusX: glyph.r; radiusY: glyph.r }
        PathLine { x: glyph.w - glyph.stroke / 2; y: glyph.h - glyph.r - glyph.stroke / 2 }
        PathArc { x: glyph.w - glyph.r - glyph.stroke / 2; y: glyph.h - glyph.stroke / 2; radiusX: glyph.r; radiusY: glyph.r }
        PathLine { x: glyph.w / 2 + glyph.gap; y: glyph.h - glyph.stroke / 2 }
    }
    ShapePath {
        strokeColor: glyph.color
        strokeWidth: glyph.stroke
        fillColor: "transparent"
        joinStyle: ShapePath.RoundJoin
        // the triangle
        startX: glyph.w / 2; startY: glyph.height * 0.56
        PathLine { x: glyph.w / 2 + glyph.w * 0.24; y: glyph.height - glyph.stroke / 2 }
        PathLine { x: glyph.w / 2 - glyph.w * 0.24; y: glyph.height - glyph.stroke / 2 }
        PathLine { x: glyph.w / 2; y: glyph.height * 0.56 }
    }
    }
}
