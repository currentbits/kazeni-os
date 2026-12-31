import QtQuick
import Quickshell
import Quickshell.Wayland

PanelWindow {
    id: root

    required property var modelData

    readonly property var entry: Notifications.history.find(entry => entry.id === Notifications.bannerId) || null
    // Only programs that ask for it with x-kazeni-banner show their text and buttons here.
    readonly property bool open: entry !== null && entry.open
    readonly property var bannerActions: open ? Notifications.actionsFor(entry).slice(0, 2) : []

    screen: modelData
    visible: entry !== null && !Notifications.quiet && !Notifications.presenting
        && Kazeni.panel === "" && Kazeni.focusedScreenName() === modelData.name
    anchors.top: true
    anchors.right: true
    margins.top: 8
    margins.right: 8
    implicitWidth: row.implicitWidth + 32 + (buttons.visible ? buttons.width + 8 : 0)
    implicitHeight: 46
    exclusionMode: ExclusionMode.Normal
    WlrLayershell.layer: WlrLayer.Overlay
    WlrLayershell.namespace: "kazeni-notification"
    color: "transparent"

    Rectangle {
        anchors.fill: parent
        color: Theme.surface
        radius: Theme.radius
        border.color: Theme.accentWash

        MouseArea {
            anchors.fill: parent
            cursorShape: Qt.PointingHandCursor
            Accessible.role: Accessible.Button
            Accessible.name: "Open notification centre"
            Accessible.onPressAction: Kazeni.open("notifications", root.modelData.name)
            onClicked: Kazeni.open("notifications", root.modelData.name)
        }

        Row {
            id: row
            x: 16
            anchors.verticalCenter: parent.verticalCenter
            spacing: 10

            Icon {
                name: "bell"
                color: Theme.accent
                anchors.verticalCenter: parent.verticalCenter
            }
            KText {
                width: Math.max(180, Math.min(implicitWidth, 320))
                textFormat: Text.PlainText
                maximumLineCount: 1
                text: root.open ? root.entry.summary : "New notification"
                anchors.verticalCenter: parent.verticalCenter
            }
        }

        Row {
            id: buttons
            visible: actions.count > 0
            anchors.right: parent.right
            anchors.rightMargin: 7
            anchors.verticalCenter: parent.verticalCenter
            spacing: 6

            Repeater {
                id: actions
                model: root.bannerActions.map(action => ({ entry: root.entry, action: action, label: action.text }))

                KButton {
                    required property var modelData
                    text: (modelData.label || "Open").replace(/\s+/g, " ").slice(0, 28)
                    onClicked: {
                        if (root.visible && Notifications.invoke(modelData.entry, modelData.action, modelData.label))
                            Notifications.bannerId = 0;
                    }
                }
            }
        }
    }
}
