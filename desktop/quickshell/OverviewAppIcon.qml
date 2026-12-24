import QtQuick

// Application icon from the icon theme, or a lettered tile when the
// application ships no icon.
Item {
    id: root

    property string source: ""
    property string label: ""
    property real size: 32

    implicitWidth: size
    implicitHeight: size

    readonly property bool hasImage: source !== "" && image.status !== Image.Error

    Image {
        id: image
        anchors.fill: parent
        visible: root.hasImage
        source: root.source
        sourceSize.width: Math.ceil(root.size * 2)
        sourceSize.height: Math.ceil(root.size * 2)
        fillMode: Image.PreserveAspectFit
        asynchronous: true
        smooth: true
        mipmap: true
    }

    Rectangle {
        anchors.fill: parent
        visible: !root.hasImage
        radius: Math.round(root.size * 0.28)
        color: Theme.accentWash
        border.width: 1
        border.color: Theme.edge

        Text {
            anchors.centerIn: parent
            text: (root.label.replace(/^[^A-Za-z0-9]+/, "").charAt(0) || "?").toUpperCase()
            textFormat: Text.PlainText
            color: Theme.accent
            font.family: Theme.font
            font.weight: Font.Bold
            font.pixelSize: Math.round(root.size * 0.48)
        }
    }
}
