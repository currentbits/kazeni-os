import QtQuick
import QtQuick.Layouts

Rectangle {
    id: root

    implicitWidth: 400
    implicitHeight: Math.min(550, column.implicitHeight + 32)
    radius: Theme.panelRadius
    color: Theme.surface
    border.width: 1
    border.color: Theme.accentWash

    Component.onCompleted: forceActiveFocus()

    MouseArea { anchors.fill: parent }

    ColumnLayout {
        id: column
        anchors.fill: parent
        anchors.margins: 16
        spacing: 12

        RowLayout {
            Layout.fillWidth: true

            Icon {
                name: "bell"
                color: Theme.accent
            }
            KText {
                Layout.fillWidth: true
                text: "Notifications"
                font.pixelSize: 16
                font.weight: Font.Bold
            }
            KButton {
                text: "Close"
                onClicked: Kazeni.close()
            }
        }

        RowLayout {
            Layout.fillWidth: true

            KToggle {
                Layout.fillWidth: true
                text: "Do not disturb"
                checked: Notifications.quiet
                onToggled: Notifications.quiet = !Notifications.quiet
            }
            KButton {
                Layout.leftMargin: 8
                text: "Clear all"
                enabled: Notifications.history.length > 0
                opacity: enabled ? 1 : 0.45
                onClicked: Notifications.clear()
            }
        }

        Rectangle {
            Layout.fillWidth: true
            implicitHeight: 1
            color: Theme.hair
        }

        KText {
            Layout.fillWidth: true
            Layout.preferredHeight: 88
            visible: Notifications.history.length === 0
            text: "No notifications"
            horizontalAlignment: Text.AlignHCenter
            color: Theme.muted
        }

        Flickable {
            id: feed

            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.preferredHeight: cards.height
            visible: Notifications.history.length > 0
            contentHeight: cards.height
            clip: true
            boundsBehavior: Flickable.StopAtBounds

            Column {
                id: cards
                width: feed.width
                spacing: 8

                Repeater {
                    model: Notifications.history

                    Rectangle {
                        id: card

                        required property var modelData
                        readonly property var notification: Notifications.find(modelData.id)

                        width: cards.width
                        height: details.implicitHeight + 20
                        radius: Theme.radius
                        color: Theme.lift
                        border.color: Theme.hair

                        ColumnLayout {
                            id: details
                            x: 10
                            y: 10
                            width: card.width - 20
                            spacing: 6

                            RowLayout {
                                Layout.fillWidth: true

                                KText {
                                    Layout.fillWidth: true
                                    textFormat: Text.PlainText
                                    text: card.modelData.app || "Application"
                                    color: Theme.muted
                                }
                                KText {
                                    text: Qt.formatDateTime(card.modelData.time, "HH:mm")
                                    color: Theme.muted
                                    font.family: Theme.mono
                                }
                                KButton {
                                    text: "Dismiss"
                                    onClicked: Notifications.dismiss(card.modelData.id)
                                }
                            }
                            KText {
                                Layout.fillWidth: true
                                textFormat: Text.PlainText
                                text: card.modelData.summary || "Notification"
                                wrapMode: Text.Wrap
                                maximumLineCount: 2
                            }
                            KText {
                                Layout.fillWidth: true
                                visible: text.length > 0
                                textFormat: Text.PlainText
                                text: card.modelData.body
                                color: Theme.muted
                                font.weight: Font.Normal
                                wrapMode: Text.Wrap
                                maximumLineCount: 6
                            }

                            Flow {
                                Layout.fillWidth: true
                                spacing: 6
                                visible: actions.count > 0

                                Repeater {
                                    id: actions
                                    model: card.notification ? Array.from(card.notification.actions).slice(0, 8) : []

                                    KButton {
                                        required property var modelData
                                        text: (modelData.text || "Open").slice(0, 28)
                                        labelWidth: Math.max(0, details.width - 22)
                                        onClicked: modelData.invoke()

                                        onActiveFocusChanged: if (activeFocus) {
                                            const position = mapToItem(cards, 0, 0).y;
                                            feed.contentY = Math.max(position + height - feed.height,
                                                Math.min(position, feed.contentY, Math.max(0, feed.contentHeight - feed.height)));
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
