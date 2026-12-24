import QtQuick
import Quickshell
import Quickshell.Wayland

PanelWindow {
    id: root

    required property var modelData

    screen: modelData
    visible: Notifications.bannerId !== 0 && !Notifications.quiet
        && Kazeni.panel === "" && Kazeni.focusedScreenName() === modelData.name
    anchors.top: true
    anchors.right: true
    margins.top: 8
    margins.right: 8
    implicitWidth: 250
    implicitHeight: 46
    exclusionMode: ExclusionMode.Normal
    WlrLayershell.layer: WlrLayer.Overlay
    WlrLayershell.namespace: "kazeni-notification"
    color: "transparent"

    Rectangle {
        anchors.fill: parent
        color: Theme.surface
        radius: Theme.radius
        border.color: Theme.edge

        Row {
            anchors.centerIn: parent
            spacing: 10

            Icon {
                name: "bell"
                color: Theme.accent
                anchors.verticalCenter: parent.verticalCenter
            }
            KText {
                text: "New notification"
                anchors.verticalCenter: parent.verticalCenter
            }
        }

        MouseArea {
            anchors.fill: parent
            cursorShape: Qt.PointingHandCursor
            Accessible.role: Accessible.Button
            Accessible.name: "Open notification centre"
            Accessible.onPressAction: Kazeni.open("notifications", root.modelData.name)
            onClicked: Kazeni.open("notifications", root.modelData.name)
        }
    }
}
