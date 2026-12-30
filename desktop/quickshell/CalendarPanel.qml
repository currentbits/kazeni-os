import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import Quickshell

Rectangle {
    id: root

    readonly property var locale: Qt.locale()
    property int monthOffset: 0
    readonly property date month: new Date(clock.date.getFullYear(),
        clock.date.getMonth() + monthOffset, 1, 12)

    implicitWidth: 340
    implicitHeight: body.implicitHeight + 32
    radius: Theme.panelRadius
    color: Theme.surface
    border.width: 1
    border.color: Theme.edge

    Component.onCompleted: today.forceActiveFocus()

    SystemClock {
        id: clock
        precision: SystemClock.Minutes
    }

    MouseArea { anchors.fill: parent }

    ColumnLayout {
        id: body
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.margins: 16
        spacing: 10

        RowLayout {
            Layout.fillWidth: true

            KButton {
                text: "‹"
                Accessible.name: "Previous month"
                onClicked: root.monthOffset--
            }

            KText {
                Layout.fillWidth: true
                horizontalAlignment: Text.AlignHCenter
                text: root.month.toLocaleDateString(root.locale, "MMMM yyyy")
                font.bold: true
            }

            KButton {
                text: "›"
                Accessible.name: "Next month"
                onClicked: root.monthOffset++
            }
        }

        DayOfWeekRow {
            Layout.fillWidth: true
            locale: root.locale

            delegate: KText {
                required property string shortName
                required property string longName
                text: shortName
                Accessible.name: longName
                horizontalAlignment: Text.AlignHCenter
                color: Theme.muted
                font.pixelSize: 11
            }
        }

        MonthGrid {
            Layout.fillWidth: true
            Layout.preferredHeight: 178
            locale: root.locale
            month: root.month.getMonth()
            year: root.month.getFullYear()

            delegate: Rectangle {
                required property var model
                radius: 5
                color: model.today ? Theme.accentTint : "transparent"
                Accessible.role: Accessible.StaticText
                Accessible.name: model.date.toLocaleDateString(root.locale, "dddd d MMMM yyyy")
                    + (model.today ? ", today" : "")

                KText {
                    anchors.fill: parent
                    horizontalAlignment: Text.AlignHCenter
                    text: parent.model.day
                    color: parent.model.today ? Theme.accent
                        : parent.model.month === root.month.getMonth() ? Theme.text : Theme.muted
                    font.bold: parent.model.today
                }
            }
        }

        RowLayout {
            Layout.fillWidth: true

            KButton {
                id: today
                text: "Today"
                onClicked: root.monthOffset = 0
            }

            Item { Layout.fillWidth: true }

            KButton {
                text: "Close"
                onClicked: Kazeni.close()
            }
        }
    }
}
