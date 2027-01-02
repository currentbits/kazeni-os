import QtQuick
import QtQuick.Layouts
import Quickshell
import Quickshell.Wayland
import Quickshell.Hyprland
import Quickshell.Services.UPower

// Keep the launcher, workspaces and system controls outside the optional group.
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
    readonly property bool detailed: width >= 1150
    readonly property bool directControls: width >= 760
    readonly property bool compact: width < 700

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

    IdleInhibitor {
        window: bar
        enabled: Kazeni.presenting
    }

    SystemClock {
        id: clock
        enabled: widgets.shown.includes("clock")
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
        id: leftSide
        anchors.left: parent.left
        anchors.leftMargin: 8
        anchors.right: widgets.shown.length ? widgets.left : rightSide.left
        anchors.rightMargin: 4
        clip: true
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        spacing: 0

        BarButton {
            id: launcher
            label: "Open launcher"
            Layout.alignment: Qt.AlignVCenter
            onClicked: Kazeni.toggle("launcher", bar.screenName)

            KazeniMark {
                size: 19
                color: Theme.accent
            }
        }

        Workspaces {
            id: workspaces
            Layout.leftMargin: 6
            Layout.fillHeight: true
            Layout.maximumWidth: Math.max(0, leftSide.width - launcher.width - 6)
            cellWidth: bar.detailed ? 30 : 24
            monitor: bar.monitor
        }

        KText {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Layout.leftMargin: 8
            visible: bar.width >= 760
            clip: true
            color: Theme.muted
            font.weight: Font.Medium
            textFormat: Text.PlainText
            text: Kazeni.presenting ? "Presenting"
                : bar.activeWindow ? (bar.activeWindow.title || bar.activeWindow.appId || "Window") : "Desktop"
        }

        Item {
            visible: bar.width < 760
            Layout.fillWidth: true
        }
    }

    Row {
        id: widgets

        // Reserve room for the launcher and workspace strip before fitting widgets.
        readonly property real start: leftSide.anchors.leftMargin + launcher.implicitWidth + 14
            + Math.min(workspaces.implicitWidth, workspaces.cellWidth * 2)
        readonly property real end: rightSide.x - 4
        readonly property var shown: {
            let available = end - start;
            const items = [];
            for (const key of Theme.barItems) {
                if ((key === "load" && !BarData.loadAllowed)
                    || (key === "queue" && (!BarData.queueAllowed || !BarData.queue)))
                    continue;
                const needed = slotWidth(key) + (items.length ? spacing : 0);
                if (needed > available)
                    break;
                items.push(key);
                available -= needed;
            }
            return items;
        }

        function slotWidth(key) {
            if (key === "clock")
                return bar.compact ? 56 : 146;
            return key === "load" ? 84 : 106;
        }

        function displayCount(value) {
            return value > 99 ? "99+" : String(value);
        }

        x: Math.max(start, Math.min(Math.round((parent.width - width) / 2), end - width))
        anchors.verticalCenter: parent.verticalCenter
        height: Theme.barHeight - 8
        spacing: 4

        Repeater {
            model: widgets.shown

            Loader {
                required property string modelData
                objectName: "bar-" + modelData
                width: widgets.slotWidth(modelData)
                height: widgets.height
                sourceComponent: modelData === "clock" ? clockWidget : modelData === "load" ? loadWidget : queueWidget
            }
        }
    }

    Component {
        id: clockWidget

        BarButton {
            label: "Calendar, " + Qt.formatDateTime(clock.date, "dddd d MMMM, HH:mm")
            onClicked: Kazeni.toggle("calendar", bar.screenName)

            KText {
                visible: !bar.compact
                width: Math.min(implicitWidth, 85)
                elide: Text.ElideRight
                anchors.verticalCenter: parent.verticalCenter
                color: Theme.muted
                text: Qt.formatDateTime(clock.date, "ddd d MMM")
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                color: Kazeni.panel === "calendar" ? Theme.accent : Theme.text
                font.family: Theme.mono
                font.pixelSize: 13
                font.weight: Font.DemiBold
                text: Qt.formatDateTime(clock.date, "HH:mm")
            }
        }
    }

    Component {
        id: loadWidget

        KText {
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            font.family: Theme.mono
            font.pixelSize: 12
            color: Theme.muted
            text: "Load " + (BarData.load || "—")
            Accessible.name: BarData.load ? "One-minute system load, " + BarData.load : "System load unavailable"
        }
    }

    Component {
        id: queueWidget

        Item {
            Accessible.role: Accessible.StaticText
            Accessible.name: BarData.queue
                ? "Local jobs: " + BarData.queue.running + " running, " + BarData.queue.queued + " queued" : ""

            Row {
                anchors.centerIn: parent
                spacing: 6

                Icon { name: "play"; size: 14; color: Theme.mint; anchors.verticalCenter: parent.verticalCenter }
                KText { text: widgets.displayCount(BarData.queue?.running ?? 0); font.pixelSize: 12 }
                Icon { name: "clock"; size: 14; anchors.verticalCenter: parent.verticalCenter }
                KText { text: widgets.displayCount(BarData.queue?.queued ?? 0); font.pixelSize: 12 }
            }
        }
    }

    // Right: Kitsu, system controls
    RowLayout {
        id: rightSide
        anchors.right: parent.right
        anchors.rightMargin: 8
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        spacing: bar.compact ? 1 : 4
        readonly property int buttonPadding: bar.width < 400 ? 4 : 7

        BarButton {
            visible: Host.ownerDesktop
            padding: rightSide.buttonPadding
            label: AgentDesktop.unavailable ? "Open Agents · status unavailable" : "Open Agents"
            Layout.alignment: Qt.AlignVCenter
            onClicked: AgentDesktop.open("agents")

            Icon {
                name: "fleet"
                color: AgentDesktop.unavailable ? Theme.muted : Theme.mint
                anchors.verticalCenter: parent.verticalCenter
            }
            KText {
                visible: bar.detailed && !AgentDesktop.ready
                text: AgentDesktop.unavailable ? "Agents · —" : "Agents"
                font.pixelSize: 12
                anchors.verticalCenter: parent.verticalCenter
            }
        }

        Repeater {
            model: !AgentDesktop.ready || Kazeni.presenting ? []
                : AgentDesktop.indicators.filter(item => item.key === "approvals"
                    ? bar.width >= 620 || AgentDesktop.sample.approvals > 0
                    : bar.width >= 620 && ["failed", "slots"].includes(item.key))
            BarButton {
                required property var modelData
                readonly property int count: Math.min(AgentDesktop.sample?.[modelData.key] ?? 0, 2147483647)
                label: modelData.label + ": " + count
                padding: 4
                Layout.alignment: Qt.AlignVCenter
                onClicked: AgentDesktop.open(modelData.key)

                Icon {
                    name: modelData.icon
                    size: 14
                    color: count > 0 ? modelData.color : Theme.muted
                    anchors.verticalCenter: parent.verticalCenter
                }
                KText {
                    visible: bar.width >= 400
                    text: count > 99 ? "99+" : String(count)
                    color: count > 0 ? Theme.text : Theme.muted
                    font.pixelSize: 12
                    anchors.verticalCenter: parent.verticalCenter
                }
            }
        }

        // Kitsu stays reachable here even when windows cover the desktop fox.
        BarButton {
            padding: rightSide.buttonPadding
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
                visible: Agent.present && bar.detailed
                width: Math.min(implicitWidth, 96)
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                color: Theme.muted
                font.pixelSize: 12
                font.weight: Font.Medium
                text: Agent.label
            }
        }

        Rectangle {
            visible: !bar.compact
            Layout.alignment: Qt.AlignVCenter
            implicitWidth: 1
            implicitHeight: 15
            color: Theme.divider
        }

        KText {
            visible: Sharing.active
            text: !bar.compact ? "Screen shared" : "Sharing"
            Accessible.name: "Screen shared"
            color: Theme.accent
            font.bold: true
            font.pixelSize: !bar.compact ? 13 : 11
            Layout.alignment: Qt.AlignVCenter
        }

        KText {
            visible: Recording.cameraActive || Recording.previewing
            text: bar.compact ? "CAM" : Recording.cameraActive ? "Camera on" : "Camera preview"
            Accessible.name: Recording.cameraActive ? "Camera on" : "Camera preview on"
            color: Theme.accent
            font.bold: true
            font.pixelSize: bar.compact ? 11 : 13
            Layout.alignment: Qt.AlignVCenter
        }

        BarButton {
            padding: rightSide.buttonPadding
            visible: Recording.active
            label: "Stop recording, " + Recording.elapsed
            onClicked: Recording.stop()

            KText {
                text: !bar.compact ? "● " + Recording.elapsed : "● REC"
                font.pixelSize: !bar.compact ? 13 : 11
                color: Theme.accent
                font.bold: true
            }
        }

        // A quiet mark. Nothing is installed until the user asks for it on the Updates page.
        BarButton {
            padding: rightSide.buttonPadding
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
                visible: Updates.urgent && bar.detailed
                anchors.verticalCenter: parent.verticalCenter
                color: Theme.warn
                font.pixelSize: 12
                font.weight: Font.Medium
                text: "Urgent update"
            }
        }

        BarButton {
            padding: rightSide.buttonPadding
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
                visible: Notifications.unread > 0 && !bar.compact
                text: Notifications.unread > 99 ? "99+" : Notifications.unread
                color: Theme.accent
                font.family: Theme.mono
                font.pixelSize: 11
                anchors.verticalCenter: parent.verticalCenter
            }
        }

        Repeater {
            model: bar.directControls ? [
                { panel: "network", label: "Network", icon: "wifi" },
                { panel: "audio", label: "Audio", icon: Volume.ready && Volume.muted ? "mute" : "volume" },
                { panel: "bluetooth", label: "Bluetooth", icon: "bluetooth" }
            ] : []

            BarButton {
                id: control
                padding: rightSide.buttonPadding
                required property var modelData
                label: modelData.label
                onClicked: Kazeni.toggle(modelData.panel, bar.screenName)
                scrollEnabled: modelData.panel === "audio"
                onScrolled: delta => {
                    if (delta)
                        Volume.step(delta > 0 ? 0.05 : -0.05);
                }

                KText {
                    visible: control.modelData.panel === "audio" && Volume.ready && bar.detailed
                    anchors.verticalCenter: parent.verticalCenter
                    font.family: Theme.mono
                    text: Volume.muted ? "muted" : Math.round(Volume.volume * 100) + "%"
                }

                Icon {
                    name: control.modelData.icon
                    anchors.verticalCenter: parent.verticalCenter
                    color: Kazeni.panel === control.modelData.panel ? Theme.accent : Theme.muted
                }
            }
        }

        BarButton {
            padding: rightSide.buttonPadding
            label: bar.hasBattery ? "Control centre, battery " + bar.batteryPercent + "%" : "Control centre"
            Layout.alignment: Qt.AlignVCenter
            onClicked: Kazeni.toggle("settings", bar.screenName)
            scrollEnabled: true
            onScrolled: delta => {
                if (delta)
                    Volume.step(delta > 0 ? 0.05 : -0.05);
            }

            Icon {
                visible: Volume.ready && !bar.directControls && !bar.compact
                name: Volume.muted ? "mute" : "volume"
                size: 16
                anchors.verticalCenter: parent.verticalCenter
            }
            Icon {
                visible: bar.hasBattery && bar.width >= 400
                name: "battery"
                size: 16
                anchors.verticalCenter: parent.verticalCenter
            }
            KText {
                visible: bar.hasBattery && bar.width >= 560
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
