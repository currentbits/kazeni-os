import QtQuick

// Flat hit area for the top bar. Children are laid out in a row.
Rectangle {
    id: root

    default property alias content: row.data
    property string label: ""
    property int padding: 7
    property bool scrollEnabled: false

    signal clicked
    signal scrolled(int delta)

    implicitWidth: row.implicitWidth + padding * 2
    implicitHeight: Theme.barHeight - 8
    radius: 5
    color: mouse.containsMouse || activeFocus ? Theme.hover : "transparent"
    border.width: activeFocus ? 1 : 0
    border.color: Theme.accent

    Keys.onReturnPressed: root.clicked()
    Keys.onEnterPressed: root.clicked()
    Keys.onSpacePressed: root.clicked()

    Accessible.role: Accessible.Button
    Accessible.name: label
    Accessible.onPressAction: root.clicked()

    Behavior on color {
        ColorAnimation {
            duration: Theme.anim
        }
    }

    Row {
        id: row
        anchors.centerIn: parent
        spacing: 6
    }

    MouseArea {
        id: mouse
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onClicked: root.clicked()
        onWheel: wheel => {
            wheel.accepted = root.scrollEnabled;
            if (root.scrollEnabled)
                root.scrolled(wheel.angleDelta.y);
        }
    }
}
