import QtQuick

// Labelled switch. Emits toggled(); the owner updates `checked`.
Item {
    id: root

    property string text: ""
    property bool checked: false

    signal toggled

    implicitWidth: 280
    implicitHeight: 34
    activeFocusOnTab: true

    Accessible.role: Accessible.CheckBox
    Accessible.name: text
    Accessible.checkable: true
    Accessible.checked: checked
    Accessible.onPressAction: root.toggled()
    Accessible.onToggleAction: root.toggled()

    Keys.onSpacePressed: root.toggled()
    Keys.onReturnPressed: root.toggled()
    Keys.onEnterPressed: root.toggled()

    KText {
        anchors.left: parent.left
        anchors.right: track.left
        anchors.rightMargin: 12
        anchors.verticalCenter: parent.verticalCenter
        text: root.text
    }

    Rectangle {
        id: track
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        width: 38
        height: 22
        radius: 11
        color: root.checked ? Theme.mint : "#5a6470"
        border.width: root.activeFocus ? 2 : 0
        border.color: Theme.accent

        Rectangle {
            width: 16
            height: 16
            radius: 8
            y: 3
            x: root.checked ? track.width - width - 3 : 3
            color: root.checked ? Theme.base : "#ffffff"

            Behavior on x {
                NumberAnimation {
                    duration: Theme.anim
                    easing.type: Easing.OutCubic
                }
            }
        }
    }

    MouseArea {
        anchors.fill: parent
        cursorShape: Qt.PointingHandCursor
        onClicked: {
            root.forceActiveFocus();
            root.toggled();
        }
    }
}
