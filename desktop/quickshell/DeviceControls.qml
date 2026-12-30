import QtQuick
import QtQuick.Layouts

Rectangle {
    id: root

    required property string page
    implicitWidth: 360
    implicitHeight: body.implicitHeight + 32
    radius: Theme.panelRadius
    color: Theme.surface
    border.width: 1
    border.color: Theme.edge

    Component.onCompleted: back.forceActiveFocus()

    MouseArea { anchors.fill: parent }

    ColumnLayout {
        id: body
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.margins: 16
        spacing: 12

        RowLayout {
            Layout.fillWidth: true

            KText {
                Layout.fillWidth: true
                text: root.page === "network" ? "Network" : root.page === "audio" ? "Audio" : "Bluetooth"
                font.pixelSize: 14
                font.bold: true
            }

            KButton {
                id: back
                text: "Control centre"
                onClicked: Kazeni.reopen("settings")
            }

            KButton {
                text: "Close"
                onClicked: Kazeni.close()
            }
        }

        Loader {
            Layout.fillWidth: true
            sourceComponent: root.page === "audio" ? audio : radio
        }
    }

    Component {
        id: audio
        AudioControls {}
    }

    Component {
        id: radio
        RadioControls { bluetooth: root.page === "bluetooth" }
    }
}
