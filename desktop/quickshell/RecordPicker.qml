import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Rectangle {
    id: root

    width: 390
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
        spacing: 10

        KText {
            text: "Screen recording"
            font.bold: true
            font.pixelSize: 16
        }

        RowLayout {
            KText { text: "Sound" }

            ComboBox {
                id: sound
                Accessible.name: "Recording sound"
                model: ["Off", "System sound", "Microphone"]
            }
        }

        Repeater {
            model: [
                { label: "Draw an area", mode: "area" },
                { label: "Record only the active window", mode: "window" },
                { label: "Record the whole monitor", mode: "screen" }
            ]
            KButton {
                required property var modelData
                text: modelData.label
                Layout.fillWidth: true
                onClicked: Recording.record(modelData.mode, ["none", "system", "microphone"][sound.currentIndex])
            }
        }

        KText {
            Layout.fillWidth: true
            wrapMode: Text.WordWrap
            text: sound.currentIndex === 1
                ? "System sound can include other apps, even when you record one window."
                : "Window recording follows the window and stops when you close it."
        }

        KButton {
            text: "Cancel"
            onClicked: Kazeni.close()
        }
    }
}
