import QtQuick
import QtQuick.Layouts

Rectangle {
    implicitHeight: choices.implicitHeight + 32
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
            text: "Review before sharing"
            font.bold: true
            font.pixelSize: 16
        }
        KText {
            Layout.fillWidth: true
            wrapMode: Text.WordWrap
            text: "Edit a screenshot in memory. Nothing is saved or copied until you choose Save or Copy."
        }
        KButton {
            Layout.fillWidth: true
            focus: true
            text: "Draw an area"
            onClicked: Kazeni.reviewScreenshot("area")
        }
        KButton {
            Layout.fillWidth: true
            text: "Only the active window"
            onClicked: Kazeni.reviewScreenshot("window")
        }
        KButton {
            Layout.fillWidth: true
            text: "Whole monitor"
            onClicked: Kazeni.reviewScreenshot("screen")
        }
        KButton {
            Layout.fillWidth: true
            text: "Scrolling area"
            onClicked: Kazeni.reviewScreenshot("scroll")
        }
        KText {
            Layout.fillWidth: true
            wrapMode: Text.WordWrap
            color: Theme.muted
            text: "Area and monitor captures include everything visible there. For a scrolling area, keep scrollbars and moving content outside the selection."
        }
        KButton {
            text: "Cancel"
            onClicked: Kazeni.close()
        }
    }
}
