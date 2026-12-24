import QtQuick

// Keyboard-focusable compact button used inside panels.
Rectangle {
    id: root

    property string text: ""
    property string iconName: ""
    property real labelWidth: Infinity

    signal clicked

    implicitWidth: row.implicitWidth + 22
    implicitHeight: 32
    radius: Theme.radius
    color: mouse.pressed ? Theme.accentWash : mouse.containsMouse || activeFocus ? Theme.hover : Theme.lift
    scale: mouse.pressed && !Settings.reduceMotion ? 0.975 : 1
    Behavior on scale { NumberAnimation { duration: Theme.anim * 0.6; easing.type: Easing.OutCubic } }
    Behavior on color { ColorAnimation { duration: Theme.anim * 0.75 } }
    border.width: 1
    border.color: activeFocus ? Theme.accent : Theme.hair
    activeFocusOnTab: true

    Accessible.role: Accessible.Button
    Accessible.name: text
    Accessible.onPressAction: root.clicked()

    Keys.onReturnPressed: root.clicked()
    Keys.onEnterPressed: root.clicked()
    Keys.onSpacePressed: root.clicked()

    Row {
        id: row
        anchors.centerIn: parent
        spacing: 8

        Icon {
            visible: root.iconName !== ""
            name: root.iconName
            size: 15
            color: Theme.accent
            anchors.verticalCenter: parent.verticalCenter
        }
        KText {
            text: root.text
            textFormat: Text.PlainText
            width: Math.min(implicitWidth, root.labelWidth)
            font.pixelSize: 12
            anchors.verticalCenter: parent.verticalCenter
        }
    }

    MouseArea {
        id: mouse
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onClicked: root.clicked()
    }
}
