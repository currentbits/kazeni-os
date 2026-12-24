import QtQuick
import QtQuick.Layouts
import Quickshell
import Quickshell.Io

// Quick settings: theme and wallpaper, volume, Kitsu and motion, and
// shortcuts to the terminal and file manager.
Rectangle {
    id: root

    width: 360
    height: column.implicitHeight + 32
    radius: Theme.panelRadius
    color: Theme.surface
    border.width: 1
    border.color: Theme.edge

    property bool systemSettingsAvailable: false
    Process {
        running: true
        command: ["/bin/sh", "-c",
            "command -v kazeni-settings >/dev/null && [ -f /etc/kazeni-installed ] && "
            + "[ ! -e /run/archiso ] && [ ! -e /dev/kazeni-task ] && "
            + "[ ! -e /dev/virtio-ports/org.kazeni.agent ]"]
        onExited: exitCode => root.systemSettingsAvailable = exitCode === 0
    }

    Component.onCompleted: forceActiveFocus()

    MouseArea {
        anchors.fill: parent
    }

    ColumnLayout {
        id: column
        x: 16
        y: 16
        width: parent.width - 32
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
            spacing: 10

            BarButton {
                label: Volume.muted ? "Unmute" : "Mute"
                enabled: Volume.ready
                onClicked: Volume.toggleMute()

                Icon {
                    name: Volume.muted ? "mute" : "volume"
                    size: 16
                    color: Volume.ready ? Theme.text : Theme.muted
                }
            }
            KSlider {
                Layout.fillWidth: true
                visible: Volume.ready
                label: "Volume"
                value: Volume.volume
                onMoved: v => Volume.set(v)
            }
            KText {
                visible: Volume.ready
                Layout.preferredWidth: 40
                horizontalAlignment: Text.AlignRight
                font.family: Theme.mono
                text: Math.round(Volume.volume * 100) + "%"
            }
            KText {
                visible: !Volume.ready
                Layout.fillWidth: true
                color: Theme.muted
                text: "No audio output"
            }
        }

        KToggle {
            Layout.fillWidth: true
            text: "Show Kitsu on the desktop"
            checked: Settings.showKitsu
            onToggled: Settings.showKitsu = !Settings.showKitsu
        }

        KToggle {
            Layout.fillWidth: true
            text: "Reduce motion"
            checked: Settings.reduceMotion
            onToggled: Settings.reduceMotion = !Settings.reduceMotion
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
