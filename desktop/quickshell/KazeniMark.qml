import QtQuick
import QtQuick.Shapes

// The two-stroke K from assets/kazeni.svg, drawn as vector so it can take
// the theme accent at any size.
Item {
    id: root

    property real size: 18
    property color color: Theme.accent

    implicitWidth: size
    implicitHeight: size

    Shape {
        width: 96
        height: 96
        scale: root.size / 96
        transformOrigin: Item.TopLeft
        preferredRendererType: Shape.CurveRenderer

        ShapePath {
            fillColor: root.color
            strokeWidth: -1
            PathSvg {
                path: "M8 88V29C8 14 17 7 30 6v41C43 35 50 6 79 6h12C61 23 50 77 8 88Z"
            }
        }
        ShapePath {
            fillColor: root.color
            strokeWidth: -1
            PathSvg {
                path: "M38 74C46 68 52 61 57 54c15 4 17 26 35 32-29 9-37-15-54-12Z"
            }
        }
    }
}
