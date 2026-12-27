import QtQuick
import QtQuick.Layouts
import Quickshell
import Quickshell.Wayland
import Quickshell.Hyprland
import Quickshell.Services.UPower

// Slim dark top bar: K launcher mark, workspaces and focused window on the
// left, clock in the centre, Kitsu and system controls on the right.
PanelWindow {
    id: bar

    required property var modelData
    readonly property string screenName: modelData.name
    readonly property var monitor: Hyprland.monitorFor(modelData)
    // The compositor names the active window a moment after it switches the workspace,
    // so a window on a workspace that is out of sight does not count.
    readonly property var activeWindow: {
        const window = ToplevelManager.activeToplevel;
        const known = Hyprland.toplevels.values.find(toplevel => toplevel.wayland === window);
        const workspace = window && known ? known.workspace : null;
        return workspace && workspace.id > 0 && !workspace.active ? null : window;
    }
    readonly property var battery: UPower.displayDevice
    readonly property bool hasBattery: battery !== null && battery !== undefined && battery.isLaptopBattery === true
    readonly property int batteryPercent: hasBattery ? Math.round(battery.percentage <= 1 ? battery.percentage * 100 : battery.percentage) : 0
    readonly property bool wide: width >= 900

    screen: modelData
    anchors {
        top: true
        left: true
        right: true
    }
    implicitHeight: Theme.barHeight
    exclusiveZone: Theme.barHeight
    WlrLayershell.layer: WlrLayer.Top
    WlrLayershell.namespace: "kazeni-bar"
    color: Theme.base

    SystemClock {
        id: clock
        precision: SystemClock.Minutes
    }

    Rectangle {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        height: 1
        color: Theme.hair
    }

    // Left: launcher, workspaces, focused window
    RowLayout {
        anchors.left: parent.left
        anchors.leftMargin: 8
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        spacing: 0

        BarButton {
            label: "Open launcher"
            Layout.alignment: Qt.AlignVCenter
            onClicked: Kazeni.toggle("launcher", bar.screenName)

            KazeniMark {
                size: 19
                color: Theme.accent
            }
        }

        Workspaces {
            Layout.leftMargin: 6
            Layout.fillHeight: true
            monitor: bar.monitor
        }

        Rectangle {
            visible: bar.wide
            Layout.leftMargin: 10
            Layout.rightMargin: 10
            Layout.alignment: Qt.AlignVCenter
            implicitWidth: 1
            implicitHeight: 15
            color: Theme.divider
        }

        Row {
            visible: bar.wide
            spacing: 8
            Layout.alignment: Qt.AlignVCenter
            Layout.maximumWidth: bar.width * 0.28

            Icon {
                name: bar.activeWindow ? "app" : "desktop"
                size: 15
                color: Theme.muted
                anchors.verticalCenter: parent.verticalCenter
            }
            KText {
                width: Math.min(implicitWidth, bar.width * 0.28 - 24)
                anchors.verticalCenter: parent.verticalCenter
                color: Theme.muted
                font.weight: Font.Medium
                text: bar.activeWindow ? (bar.activeWindow.title || bar.activeWindow.appId || "Window") : "Desktop"
            }
        }
    }

    // Centre: clock
    Row {
        anchors.centerIn: parent
        spacing: 10

        KText {
            visible: bar.width >= 560
            anchors.verticalCenter: parent.verticalCenter
            color: Theme.muted
            text: Qt.formatDateTime(clock.date, "ddd d MMM")
        }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            color: Theme.text
            font.family: Theme.mono
            font.pixelSize: 13
            font.weight: Font.DemiBold
            text: Qt.formatDateTime(clock.date, "HH:mm")
        }
    }

    // Right: Kitsu, system controls
    RowLayout {
        anchors.right: parent.right
        anchors.rightMargin: 8
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        spacing: 4

        // Kitsu stays reachable here even when windows cover the desktop fox.
        BarButton {
            label: Agent.present ? "Kitsu, agent " + Agent.label.toLowerCase() : "Kitsu"
            Layout.alignment: Qt.AlignVCenter
            onClicked: Kazeni.toggle("kitsu", bar.screenName)

            FoxSprite {
                size: 20
                pose: Agent.pose
                opacity: Kazeni.panel === "kitsu" || Agent.present ? 1 : 0.8
                anchors.verticalCenter: parent.verticalCenter
            }
            StatusDot {
                visible: Agent.present
                anchors.verticalCenter: parent.verticalCenter
            }
            KText {
                visible: Agent.present && bar.wide
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                color: Theme.muted
                font.pixelSize: 12
                font.weight: Font.Medium
                text: Agent.label
            }
        }

        Rectangle {
            Layout.alignment: Qt.AlignVCenter
            implicitWidth: 1
            implicitHeight: 15
            color: Theme.divider
        }

        // A quiet mark. Nothing is installed until the user asks for it on the Updates page.
        BarButton {
            visible: Updates.ready
            label: Updates.label
            Layout.alignment: Qt.AlignVCenter
            onClicked: Updates.open()

            Icon {
                name: "update"
                size: 16
                color: Updates.urgent ? Theme.warn : Theme.muted
                anchors.verticalCenter: parent.verticalCenter
            }
            KText {
                visible: Updates.urgent && bar.wide
                anchors.verticalCenter: parent.verticalCenter
                color: Theme.warn
                font.pixelSize: 12
                font.weight: Font.Medium
                text: "Urgent update"
            }
        }

        BarButton {
            label: Notifications.quiet ? "Notifications, do not disturb"
                : Notifications.unread ? "Notifications, " + Notifications.unread + " unread"
                : "Notifications"
            Layout.alignment: Qt.AlignVCenter
            onClicked: Kazeni.toggle("notifications", bar.screenName)

            Icon {
                name: Notifications.quiet ? "bellOff" : "bell"
                color: Kazeni.panel === "notifications" || Notifications.unread > 0
                    ? Theme.accent : Theme.muted
                anchors.verticalCenter: parent.verticalCenter
            }
            KText {
                visible: Notifications.unread > 0
                text: Notifications.unread
                color: Theme.accent
                font.family: Theme.mono
                font.pixelSize: 11
                anchors.verticalCenter: parent.verticalCenter
            }
        }

        BarButton {
            label: "Control centre"
            Layout.alignment: Qt.AlignVCenter
            onClicked: Kazeni.toggle("settings", bar.screenName)
            onScrolled: delta => Volume.step(delta > 0 ? 0.05 : -0.05)

            Icon {
                visible: Volume.ready
                name: Volume.muted ? "mute" : "volume"
                size: 16
                anchors.verticalCenter: parent.verticalCenter
            }
            KText {
                visible: Volume.ready && bar.wide
                anchors.verticalCenter: parent.verticalCenter
                font.family: Theme.mono
                text: Volume.muted ? "muted" : Math.round(Volume.volume * 100) + "%"
            }
            Icon {
                visible: bar.hasBattery
                name: "battery"
                size: 16
                anchors.verticalCenter: parent.verticalCenter
            }
            KText {
                visible: bar.hasBattery
                anchors.verticalCenter: parent.verticalCenter
                font.family: Theme.mono
                text: bar.batteryPercent + "%"
            }
            Icon {
                name: "settings"
                size: 16
                color: Kazeni.panel === "settings" ? Theme.accent : Theme.text
                anchors.verticalCenter: parent.verticalCenter
            }
        }
    }
}
