import QtQuick

Rectangle {
    id: root

    color: Theme.surface
    radius: Theme.panelRadius
    border.width: 1
    border.color: Theme.edge

    Accessible.role: Accessible.StatusBar
    Accessible.name: Osd.text

    Icon {
        id: icon
        anchors.left: parent.left
        anchors.leftMargin: 16
        anchors.verticalCenter: parent.verticalCenter
        name: Osd.icon
        size: 20
        color: Theme.accent
    }

    Rectangle {
        id: track
        visible: Osd.value >= 0
        anchors.left: icon.right
        anchors.leftMargin: 14
        anchors.right: label.left
        anchors.rightMargin: 12
        anchors.verticalCenter: parent.verticalCenter
        height: 6
        radius: 3
        color: "#26ffffff"

        Rectangle {
            width: parent.width * Math.max(0, Math.min(1, Osd.value))
            height: parent.height
            radius: 3
            color: Theme.accent
            Behavior on width {
                NumberAnimation {
                    duration: Theme.anim * 0.5
                    easing.type: Easing.OutCubic
                }
            }
        }
    }

    KText {
        id: label
        anchors.right: parent.right
        anchors.rightMargin: 16
        anchors.verticalCenter: parent.verticalCenter
        width: track.visible ? 48 : root.width - 66
        horizontalAlignment: track.visible ? Text.AlignRight : Text.AlignLeft
        textFormat: Text.PlainText
        font.family: track.visible ? Theme.mono : Theme.font
        text: Osd.text
    }
}
