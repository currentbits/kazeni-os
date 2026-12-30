import QtQuick
import QtQuick.Shapes

// Line icons drawn on a 24 px grid (same paths as the design study).
Item {
    id: root

    property string name: "app"
    property color color: Theme.text
    property real size: 16
    property real strokeWidth: 1.85

    implicitWidth: size
    implicitHeight: size

    readonly property var paths: ({
            "wifi": "M2 8q10-9 20 0M5 12q7-6 14 0M8.5 16q3.5-3 7 0M12 19h.1",
            "bluetooth": "M6 6l12 12-6 4V2l6 4L6 18",
            "volume": "M3 9h4l5-4v14l-5-4H3z M16 9q3 3 0 6M19 6q6 6 0 12",
            "bell": "M5 17h14l-2-3V9a5 5 0 0 0-10 0v5zM10 21h4",
            "bellOff": "M3 3l18 18M10 4a5 5 0 0 1 7 5v4M7 10v4l-2 3h12M10 21h4",
            "mute": "M3 9h4l5-4v14l-5-4H3zM16 9l6 6m0-6-6 6",
            "battery": "M3 6h15q2 0 2 2v8q0 2-2 2H3q-2 0-2-2V8q0-2 2-2M23 10v4M5 10v4m3-4v4m3-4v4m3-4v4",
            "link": "M9 15l6-6 M8 10l-2 2a4 4 0 0 0 6 6l2-2 M16 14l2-2a4 4 0 0 0-6-6l-2 2",
            "branch": "M6 7v10 M6 14q12 0 12-7 M4 5a2 2 0 1 0 4 0 2 2 0 1 0-4 0 M16 5a2 2 0 1 0 4 0 2 2 0 1 0-4 0 M4 19a2 2 0 1 0 4 0 2 2 0 1 0-4 0",
            "fleet": "M9 3h6v5H9z M3 16h6v5H3z M15 16h6v5h-6z M12 8v4 M6 16v-4h12v4",
            "terminal": "m5 6 6 6-6 6m8 0h6",
            "files": "M2 6q0-2 2-2h5l3 3h8q2 0 2 2v9q0 2-2 2H4q-2 0-2-2z M2 10h20",
            "settings": "M4 8h4m4 0h8M4 16h9m4 0h3M8 8a2 2 0 1 0 4 0 2 2 0 1 0-4 0m5 8a2 2 0 1 0 4 0 2 2 0 1 0-4 0",
            "desktop": "M4 3h16q2 0 2 2v10q0 2-2 2H4q-2 0-2-2V5q0-2 2-2M12 17v4m-5 0h10",
            "search": "M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0m-2 6 6 6",
            "pulse": "M2 12h5l3-9 4 18 3-9h5",
            "image": "M3 3h18v18H3z M3 17l5-5 4 4 4-6 5 7M7 8h1",
            "close": "m6 6 12 12M6 18 18 6",
            "check": "m4 12 5 5 11-11",
            "pause": "M8 5v14M16 5v14",
            "clock": "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M12 7v5l3 2",
            "alert": "M12 3 2 21h20L12 3z M12 9v5m0 3h.1",
            "play": "M7 5v14l12-7z",
            "app": "M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z",
            "logout": "M15 4h3q2 0 2 2v12q0 2-2 2h-3M10 8l-4 4 4 4M6 12h10",
            "update": "M12 3v12M7 10l5 5 5-5M4 20h16",
            "calendar": "M5 5h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V7q0-2 2-2M7 3v4m10-4v4M3 10h18M8 15h1m3 0h1m3 0h1",
            "note": "M6 3h12q2 0 2 2v10l-6 6H6q-2 0-2-2V5q0-2 2-2M14 21v-6h6M8 8h8M8 12h5",
            "globe": "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M3 12h18M12 3c-5 4-5 14 0 18 5-4 5-14 0-18",
            "refresh": "M20 12a8 8 0 1 1-2.3-5.7M20 4v5h-5",
            "eye": "M2 12q4-7 10-7t10 7q-4 7-10 7T2 12M9 12a3 3 0 1 0 6 0 3 3 0 1 0-6 0",
            "eyeOff": "M3 3l18 18M10.6 5.1Q11.3 5 12 5q6 0 10 7-1.2 2.1-2.8 3.6M6.6 6.6Q3.9 8.3 2 12q4 7 10 7 2.6 0 4.8-1.3",
            "brightness": "M8 12a4 4 0 1 0 8 0 4 4 0 1 0-8 0M12 2v3m0 14v3M2 12h3m14 0h3M5 5l2 2m10 10 2 2M19 5l-2 2M7 17l-2 2",
            "moon": "M20 14.5A8.5 8.5 0 1 1 9.5 4a7 7 0 0 0 10.5 10.5z",
            "microphone": "M9 6a3 3 0 0 1 6 0v5a3 3 0 0 1-6 0zM5 11a7 7 0 0 0 14 0M12 18v3m-4 0h8",
            "microphoneOff": "M3 3l18 18M9 9v2a3 3 0 0 0 4.5 2.6M15 11V6a3 3 0 0 0-5.7-1.3M5 11a7 7 0 0 0 10.5 6M19 11q0 1.5-.6 2.8M12 18v3m-4 0h8",
            "next": "M5 5v14l11-7zM19 5v14",
            "previous": "M19 5v14L8 12zM5 5v14",
            "clipboard": "M9 4H6q-2 0-2 2v13q0 2 2 2h12q2 0 2-2V6q0-2-2-2h-3M9 2.5h6v4H9zM8 12h8m-8 4h5",
            "keyboard": "M4 5h16q2 0 2 2v10q0 2-2 2H4q-2 0-2-2V7q0-2 2-2M6 9h.1m3.9 0h.1m3.9 0h.1M18 9h.1M7 15h10",
            "lock": "M6 10h12q2 0 2 2v7q0 2-2 2H6q-2 0-2-2v-7q0-2 2-2M7 10V7a5 5 0 0 1 10 0v3M12 14v3",
            "drive": "M8 2h8v6H8zM6 8h12v11q0 3-3 3H9q-3 0-3-3zM10.5 4.5v1m3-1v1",
            "palette": "M12 3a9 9 0 1 0 0 18q2 0 2-2t1-3h3q3 0 3-4a9 9 0 0 0-9-9M7.5 11h.1M10 7h.1M15 7h.1"
        })

    Shape {
        width: 24
        height: 24
        scale: root.size / 24
        transformOrigin: Item.TopLeft
        preferredRendererType: Shape.CurveRenderer

        ShapePath {
            strokeColor: root.color
            strokeWidth: root.strokeWidth
            fillColor: "transparent"
            capStyle: ShapePath.RoundCap
            joinStyle: ShapePath.RoundJoin
            PathSvg {
                path: root.paths[root.name] || root.paths["app"]
            }
        }
    }
}
