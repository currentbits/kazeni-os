import QtQuick
import QtQuick.Layouts

Rectangle {
    id: root

    property var app: null
    signal closeRequested()

    implicitWidth: 268
    implicitHeight: content.implicitHeight + 24
    color: Theme.surface
    radius: Theme.panelRadius
    border.color: Theme.edge

    ColumnLayout {
        id: content
        anchors.fill: parent
        anchors.margins: 12
        spacing: 8

        RowLayout {
            KText {
                Layout.fillWidth: true
                text: root.app ? root.app.label : "Dock settings"
                textFormat: Text.PlainText
                font.pixelSize: 15
            }
            KButton {
                text: "Done"
                onClicked: root.closeRequested()
            }
        }

        KButton {
            visible: !!root.app
            enabled: !!root.app && !!root.app.id
            Layout.fillWidth: true
            text: !enabled ? "No application launcher" : root.app.pinned ? "Unpin from dock" : "Pin to dock"
            onClicked: {
                DockSettings.togglePin(root.app.id);
                root.closeRequested();
            }
        }

        KText {
            visible: !root.app
            text: "Position"
            color: Theme.muted
        }
        RowLayout {
            visible: !root.app

            Repeater {
                model: ["Left", "Bottom", "Right"]
                KButton {
                    required property string modelData
                    Layout.fillWidth: true
                    text: modelData
                    iconName: DockSettings.position === modelData ? "check" : ""
                    onClicked: DockSettings.setPosition(modelData)
                }
            }
        }

        KText {
            visible: !root.app
            text: "Icon size"
            color: Theme.muted
        }
        RowLayout {
            visible: !root.app

            Repeater {
                model: ["Small", "Medium", "Large"]
                KButton {
                    required property string modelData
                    required property int index
                    readonly property int option: [36, 44, 54][index]
                    Layout.fillWidth: true
                    text: modelData
                    iconName: DockSettings.size === option ? "check" : ""
                    onClicked: DockSettings.setSize(option)
                }
            }
        }

        KToggle {
            visible: !root.app
            Layout.fillWidth: true
            text: "Auto-hide"
            checked: DockSettings.autoHide
            onToggled: DockSettings.setAutoHide(!checked)
        }
    }

    Keys.onEscapePressed: root.closeRequested()
}
