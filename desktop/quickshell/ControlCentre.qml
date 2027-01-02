import QtQuick
import QtQuick.Layouts
import QtQuick.Controls
import Quickshell
import Quickshell.Io

// Quick settings: theme and wallpaper, volume, brightness, media, night light,
// Kitsu and motion, and shortcuts to the terminal and file manager.
Rectangle {
    id: root

    implicitWidth: 360
    implicitHeight: column.implicitHeight + 32
    radius: Theme.panelRadius
    color: Theme.surface
    border.width: 1
    border.color: Theme.edge

    property bool systemSettingsAvailable: false
    Process {
        running: !Host.agentGuest
        command: ["/bin/sh", "-c",
            "command -v kazeni-settings >/dev/null && [ -f /etc/kazeni-installed ] && [ ! -e /run/archiso ]"]
        onExited: exitCode => root.systemSettingsAvailable = exitCode === 0
    }

    Component.onCompleted: forceActiveFocus()

    MouseArea {
        anchors.fill: parent
    }

    ScrollView {
        id: scroll
        anchors.fill: parent
        anchors.margins: 16
        clip: true
        contentItem: Flickable {
            id: viewport
            contentWidth: width
            contentHeight: column.implicitHeight
            boundsBehavior: Flickable.StopAtBounds
        }
    }

    // On a small display Tab can move to a button below the visible controls.
    Connections {
        target: root.Window.window
        function onActiveFocusItemChanged() {
            const item = target.activeFocusItem;
            if (!item)
                return;
            let ancestor = item.parent;
            while (ancestor && ancestor !== column)
                ancestor = ancestor.parent;
            if (!ancestor)
                return;
            const y = item.mapToItem(column, 0, 0).y;
            if (y < viewport.contentY)
                viewport.contentY = y;
            else if (y + item.height > viewport.contentY + viewport.height)
                viewport.contentY = y + item.height - viewport.height;
        }
    }

    ColumnLayout {
        id: column
        parent: viewport.contentItem
        width: viewport.width
        spacing: 14

        RowLayout {
            Layout.fillWidth: true

            KText {
                Layout.fillWidth: true
                text: "Control centre"
                font.pixelSize: 14
                font.weight: Font.Bold
            }
            KButton {
                text: "Close"
                onClicked: Kazeni.close()
            }
        }

        KToggle {
            Layout.fillWidth: true
            visible: !Host.agentGuest
            text: "Presentation mode"
            checked: Kazeni.presenting
            onToggled: Kazeni.presenting = !Kazeni.presenting
        }

        KText {
            Layout.fillWidth: true
            visible: Kazeni.presenting
            text: "Keep awake and hide banners, window titles and task counts. You can still lock with Super+L."
            wrapMode: Text.WordWrap
            color: Theme.muted
            font.pixelSize: 12
        }

        KToggle {
            Layout.fillWidth: true
            visible: Host.ownerDesktop
            text: "Show dock"
            checked: DockSettings.enabled
            onToggled: DockSettings.setEnabled(!DockSettings.enabled)
        }

        KText {
            text: "Theme"
            color: Theme.muted
            font.pixelSize: 12
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 8

            Repeater {
                model: Theme.names

                delegate: Item {
                    id: tile

                    required property string modelData
                    readonly property bool selected: Theme.name === modelData

                    Layout.fillWidth: true
                    implicitHeight: thumb.height + 24
                    activeFocusOnTab: true

                    Accessible.role: Accessible.RadioButton
                    Accessible.name: modelData + " theme"
                    Accessible.checked: selected
                    Accessible.onPressAction: Kazeni.setTheme(tile.modelData)

                    Keys.onReturnPressed: Kazeni.setTheme(modelData)
                    Keys.onEnterPressed: Kazeni.setTheme(modelData)
                    Keys.onSpacePressed: Kazeni.setTheme(modelData)

                    Rectangle {
                        id: thumb
                        width: parent.width
                        height: Math.round(width / 1.65)
                        radius: 5
                        color: Theme.lift
                        border.width: tile.selected || tile.activeFocus ? 2 : 1
                        border.color: tile.selected || tile.activeFocus ? Theme.accent : Theme.hair
                        clip: true

                        Image {
                            anchors.fill: parent
                            anchors.margins: 2
                            source: Settings.asset(Theme.wallpaperOf(tile.modelData))
                            sourceSize.width: 240
                            fillMode: Image.PreserveAspectCrop
                            asynchronous: true
                            smooth: true
                        }
                    }

                    KText {
                        anchors.top: thumb.bottom
                        anchors.topMargin: 6
                        width: parent.width
                        text: tile.modelData
                        font.pixelSize: 12
                        color: tile.selected ? Theme.accent : Theme.text
                    }

                    MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        onClicked: Kazeni.setTheme(tile.modelData)
                    }
                }
            }
        }

        Rectangle {
            Layout.fillWidth: true
            implicitHeight: 1
            color: Theme.hair
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 8

            KButton {
                Layout.fillWidth: true
                text: "Network"
                iconName: "wifi"
                onClicked: Kazeni.reopen("network")
            }
            KButton {
                Layout.fillWidth: true
                text: "Bluetooth"
                iconName: "bluetooth"
                onClicked: Kazeni.reopen("bluetooth")
            }
        }

        AudioControls {
            Layout.fillWidth: true
        }

        RowLayout {
            Layout.fillWidth: true
            visible: Brightness.ready
            spacing: 10

            Icon {
                Layout.leftMargin: 7
                Layout.rightMargin: 7
                name: "brightness"
                size: 16
            }
            KSlider {
                Layout.fillWidth: true
                label: "Brightness"
                value: Brightness.level
                onMoved: v => Brightness.set(v)
            }
            KText {
                Layout.preferredWidth: 40
                horizontalAlignment: Text.AlignRight
                font.family: Theme.mono
                text: Math.round(Brightness.level * 100) + "%"
            }
        }

        RowLayout {
            Layout.fillWidth: true
            visible: Media.player !== null
            spacing: 6

            KText {
                Layout.fillWidth: true
                textFormat: Text.PlainText
                text: Media.title
            }
            Repeater {
                model: [
                    { icon: "previous", label: "Previous track", action: "previous", works: Media.player?.canGoPrevious },
                    { icon: Media.playing ? "pause" : "play", label: Media.playing ? "Pause" : "Play", action: "toggle", works: true },
                    { icon: "next", label: "Next track", action: "next", works: Media.player?.canGoNext }
                ]

                BarButton {
                    id: mediaButton
                    required property var modelData
                    label: modelData.label
                    onClicked: Media[modelData.action]()

                    Icon {
                        name: mediaButton.modelData.icon
                        color: mediaButton.modelData.works ? Theme.text : Theme.muted
                        size: 16
                    }
                }
            }
        }

        KButton {
            visible: !Host.agentGuest
            Layout.fillWidth: true
            iconName: "image"
            text: "Review before sharing"
            onClicked: Kazeni.reopen("review")
        }

        KButton {
            visible: Recording.available
            Layout.fillWidth: true
            text: Recording.active ? "Stop recording" : "Record screen"
            onClicked: {
                if (Recording.active)
                    Recording.stop();
                else
                    Kazeni.reopen("record");
            }
        }

        RowLayout {
            visible: Recording.available
            Layout.fillWidth: true
            KButton {
                Layout.fillWidth: true
                iconName: "microphone"
                text: "Dictate text"
                onClicked: Kazeni.run(["kazeni-dictate"])
            }
            KButton {
                Layout.fillWidth: true
                text: "Edit recording"
                onClicked: Kazeni.run(["kazeni-video"])
            }
        }

        // USB drives stay here for as long as they are plugged in, also after their message is gone.
        Rectangle {
            Layout.fillWidth: true
            visible: Drives.list.length > 0
            implicitHeight: 1
            color: Theme.hair
        }

        ListView {
            id: driveList

            Layout.fillWidth: true
            Layout.preferredHeight: Math.min(contentHeight, 144)
            visible: count > 0
            clip: true
            spacing: 8
            model: Drives.list
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: ScrollBar {}

            delegate: FocusScope {
                id: driveRow

                required property var modelData
                required property int index

                width: driveList.width - 8
                height: row.implicitHeight
                onActiveFocusChanged: {
                    if (activeFocus)
                        driveList.positionViewAtIndex(index, ListView.Contain);
                }

                RowLayout {
                    id: row
                    width: parent.width
                    spacing: 8

                    Icon {
                        Layout.leftMargin: 7
                        Layout.rightMargin: 3
                        name: "drive"
                        size: 16
                        color: driveRow.modelData.mounted ? Theme.accent : Theme.text
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 0

                        KText {
                            Layout.fillWidth: true
                            textFormat: Text.PlainText
                            text: driveRow.modelData.name
                        }
                        KText {
                            Layout.fillWidth: true
                            textFormat: Text.PlainText
                            color: Theme.muted
                            font.pixelSize: 11
                            font.weight: Font.Medium
                            text: driveRow.modelData.sizeText + (driveRow.modelData.readonly ? ", read-only" : "")
                                + (driveRow.modelData.mounted ? ", open" : "")
                        }
                    }
                    KButton {
                        text: driveRow.modelData.mounted ? "Show" : "Open"
                        Accessible.name: text + " " + driveRow.modelData.name
                        onClicked: Drives.open(driveRow.modelData.id)
                    }
                    KButton {
                        text: "Remove"
                        Accessible.name: "Remove " + driveRow.modelData.name + " safely"
                        onClicked: Drives.remove(driveRow.modelData.id)
                    }
                }
            }
        }

        KToggle {
            Layout.fillWidth: true
            visible: !Host.agentGuest
            text: "Night light"
            checked: Settings.nightLight
            onToggled: Settings.nightLight = !Settings.nightLight
        }

        KToggle {
            Layout.fillWidth: true
            visible: !Host.agentGuest
            text: `Automatic, ${NightLight.from}:00 to 0${NightLight.until}:00`
            checked: Settings.nightSchedule
            onToggled: NightLight.setSchedule(!Settings.nightSchedule)
        }

        KToggle {
            Layout.fillWidth: true
            text: "Show Kitsu on the desktop"
            checked: Settings.showKitsu
            onToggled: Kazeni.setKitsuVisible(!Settings.showKitsu)
        }

        KToggle {
            Layout.fillWidth: true
            text: "Reduce motion"
            checked: Settings.reduceMotion
            onToggled: Kazeni.setReducedMotion(!Settings.reduceMotion)
        }

        Rectangle {
            Layout.fillWidth: true
            implicitHeight: 1
            color: Theme.hair
        }

        KButton {
            Layout.fillWidth: true
            visible: root.systemSettingsAvailable
            text: "System settings"
            iconName: "settings"
            onClicked: Kazeni.run(["kazeni-settings"])
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 8

            KButton {
                Layout.fillWidth: true
                text: "Terminal"
                iconName: "terminal"
                onClicked: Kazeni.terminal()
            }
            KButton {
                Layout.fillWidth: true
                text: "Files"
                iconName: "files"
                onClicked: Kazeni.files()
            }
        }
    }
}
