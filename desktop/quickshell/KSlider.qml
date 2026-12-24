import QtQuick

// 0..1 slider. Emits moved(value); the owner updates `value`.
Item {
    id: root

    property real value: 0
    property string label: ""
    readonly property real clamped: Math.max(0, Math.min(1, value))

    signal moved(real value)

    function emitClamped(v) {
        root.moved(Math.max(0, Math.min(1, v)));
    }

    implicitWidth: 180
    implicitHeight: 24
    activeFocusOnTab: true

    Accessible.role: Accessible.Slider
    Accessible.name: label

    Keys.onLeftPressed: emitClamped(value - 0.05)
    Keys.onRightPressed: emitClamped(value + 0.05)
    Keys.onDownPressed: emitClamped(value - 0.05)
    Keys.onUpPressed: emitClamped(value + 0.05)

    Rectangle {
        id: track
        anchors.verticalCenter: parent.verticalCenter
        width: parent.width
        height: 4
        radius: 2
        color: "#26ffffff"

        Rectangle {
            width: parent.width * root.clamped
            height: parent.height
            radius: 2
            color: Theme.accent
        }
    }

    Rectangle {
        width: 14
        height: 14
        radius: 7
        anchors.verticalCenter: parent.verticalCenter
        x: (root.width - width) * root.clamped
        color: Theme.text
        border.width: root.activeFocus ? 2 : 0
        border.color: Theme.accent
    }

    MouseArea {
        anchors.fill: parent
        cursorShape: Qt.PointingHandCursor
        onPressed: mouse => {
            root.forceActiveFocus();
            root.emitClamped(mouse.x / width);
        }
        onPositionChanged: mouse => {
            if (pressed)
                root.emitClamped(mouse.x / width);
        }
        onWheel: wheel => root.emitClamped(root.value + (wheel.angleDelta.y > 0 ? 0.05 : -0.05))
    }
}
