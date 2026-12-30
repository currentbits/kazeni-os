import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Rectangle {
    id: root

    readonly property var request: Sharing.request
    readonly property var outputs: request ? request.outputs : []
    readonly property var windows: request ? request.windows : []
    width: 420
    height: choices.implicitHeight + 32
    radius: Theme.panelRadius
    color: Theme.surface
    border.color: Theme.edge

    MouseArea { anchors.fill: parent }

    ColumnLayout {
        id: choices
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.margins: 16
        spacing: 8

        KText {
            text: "Share your screen"
            font.bold: true
            font.pixelSize: 16
        }

        KText {
            text: "Choose what the app may see."
            color: Theme.muted
        }

        ScrollView {
            Layout.fillWidth: true
            Layout.preferredHeight: Math.min(options.implicitHeight, 360)
            clip: true
            contentWidth: availableWidth

            ColumnLayout {
                id: options
                width: parent.width

                Repeater {
                    model: root.outputs
                    KButton {
                        required property var modelData
                        Layout.fillWidth: true
                        text: "Monitor " + modelData.name + " (" + modelData.width + " × " + modelData.height + ")"
                        onClicked: Sharing.finish("screen " + modelData.name)
                    }
                }

                KButton {
                    Layout.fillWidth: true
                    visible: root.outputs.length > 0
                    text: "Draw an area"
                    onClicked: Sharing.finish("area " + root.outputs[0].name)
                }

                Repeater {
                    model: root.windows
                    KButton {
                        required property var modelData
                        Layout.fillWidth: true
                        text: "Window"
                            + (modelData.appId ? " · " + modelData.appId : "")
                            + (modelData.title ? " · " + modelData.title : "")
                        labelWidth: root.width - 64
                        onClicked: Sharing.finish("window " + modelData.handle)
                    }
                }
            }
        }

        KButton {
            id: cancel
            text: "Cancel"
            onClicked: Sharing.finish("cancel")
            Component.onCompleted: forceActiveFocus()
        }
    }
}
