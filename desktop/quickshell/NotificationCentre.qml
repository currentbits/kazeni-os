import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "notificationRules.js" as Rules

Rectangle {
    id: root

    property bool showingSettings: false
    property string scheduleError: ""
    readonly property bool writable: Host.agentGuest || NotificationState.ready

    implicitWidth: 400
    implicitHeight: Math.min(550, column.implicitHeight + 32)
    radius: Theme.panelRadius
    color: Theme.surface
    border.width: 1
    border.color: Theme.accentWash

    Component.onCompleted: closeButton.forceActiveFocus()

    function showFocus(item) {
        const top = item.mapToItem(cards, 0, 0).y;
        feed.contentY = Math.max(0, Math.min(top, Math.max(feed.contentY, top + item.height - feed.height)));
    }

    function timeText(minutes) {
        return ("0" + Math.floor(minutes / 60)).slice(-2) + ":" + ("0" + minutes % 60).slice(-2);
    }

    MouseArea { anchors.fill: parent }

    ColumnLayout {
        id: column
        anchors.fill: parent
        anchors.margins: 16
        spacing: 10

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
                id: closeButton
                text: "Close"
                onClicked: Kazeni.close()
            }
        }

        RowLayout {
            Layout.fillWidth: true

            KToggle {
                Layout.fillWidth: true
                text: "Do not disturb"
                checked: Notifications.manualQuiet
                enabled: root.writable
                onToggled: Notifications.setQuiet(!Notifications.manualQuiet)
            }
            KButton {
                text: root.showingSettings ? "Inbox" : "Preferences"
                onClicked: root.showingSettings = !root.showingSettings
            }
        }

        KText {
            Layout.fillWidth: true
            visible: Notifications.presenting || NotificationState.scheduledQuiet
                || NotificationState.error !== ""
            text: NotificationState.error || (Notifications.presenting
                ? "Banners are paused during presentations."
                : "Scheduled Do not disturb is active.")
            wrapMode: Text.Wrap
            color: Theme.muted
        }

        RowLayout {
            Layout.fillWidth: true
            visible: !root.showingSettings

            KText {
                Layout.fillWidth: true
                text: Notifications.history.length === 0 ? "No notifications" : ""
                color: Theme.muted
            }
            KButton {
                text: "Clear all"
                enabled: Notifications.history.length > 0
                opacity: enabled ? 1 : 0.45
                onClicked: Notifications.clear()
            }
        }

        Flickable {
            id: feed

            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.preferredHeight: cards.height
            contentHeight: cards.height
            clip: true
            boundsBehavior: Flickable.StopAtBounds

            Column {
                id: cards
                width: feed.width
                spacing: 8

                ColumnLayout {
                    width: cards.width
                    visible: root.showingSettings

                    KToggle {
                        Layout.fillWidth: true
                        text: "Daily Do not disturb"
                        checked: NotificationState.preferences.scheduled
                        enabled: root.writable
                        onToggled: NotificationState.setPreferences({ scheduled: !checked })
                        onActiveFocusChanged: if (activeFocus) root.showFocus(this)
                    }

                    RowLayout {
                        Layout.fillWidth: true

                        TextField {
                            id: startTime
                            Layout.fillWidth: true
                            Accessible.name: "Start time, 24-hour HH:mm"
                            placeholderText: "Start HH:mm"
                            maximumLength: 5
                            text: root.timeText(NotificationState.preferences.start)
                            onActiveFocusChanged: if (activeFocus) root.showFocus(this)
                        }
                        TextField {
                            id: endTime
                            Layout.fillWidth: true
                            Accessible.name: "End time, 24-hour HH:mm"
                            placeholderText: "End HH:mm"
                            maximumLength: 5
                            text: root.timeText(NotificationState.preferences.end)
                            onActiveFocusChanged: if (activeFocus) root.showFocus(this)
                        }
                        KButton {
                            text: "Save hours"
                            enabled: root.writable
                            onActiveFocusChanged: if (activeFocus) root.showFocus(this)
                            onClicked: {
                                const start = Rules.parseTime(startTime.text);
                                const end = Rules.parseTime(endTime.text);
                                if (start < 0 || end < 0 || start === end) {
                                    root.scheduleError = "Enter two different times in HH:mm format.";
                                    return;
                                }
                                root.scheduleError = "";
                                NotificationState.setPreferences({ start: start, end: end });
                            }
                        }
                    }

                    KText {
                        Layout.fillWidth: true
                        visible: root.scheduleError !== ""
                        text: root.scheduleError
                        wrapMode: Text.Wrap
                        color: Theme.warn
                    }

                    KText {
                        text: "App banners"
                        font.bold: true
                    }

                    Repeater {
                        model: Array.from(new Set([
                            ...NotificationState.preferences.muted,
                            ...Notifications.groups.map(group => group.app)
                        ]))

                        RowLayout {
                            id: appRow
                            required property string modelData
                            Layout.fillWidth: true

                            KText {
                                Layout.fillWidth: true
                                text: appRow.modelData
                                textFormat: Text.PlainText
                            }
                            KButton {
                                text: NotificationState.muted(appRow.modelData) ? "Unmute" : "Mute"
                                Accessible.name: text + " banners for " + appRow.modelData
                                enabled: root.writable
                                onClicked: NotificationState.setMuted(appRow.modelData,
                                    !NotificationState.muted(appRow.modelData))
                                onActiveFocusChanged: if (activeFocus) root.showFocus(this)
                            }
                        }
                    }
                }

                Repeater {
                    model: root.showingSettings ? [] : Notifications.groups

                    Column {
                        id: group
                        required property var modelData
                        width: cards.width
                        spacing: 6

                        KText {
                            width: group.width
                            textFormat: Text.PlainText
                            text: group.modelData.app
                            elide: Text.ElideRight
                            font.bold: true
                            Accessible.role: Accessible.Heading
                        }

                        Repeater {
                            model: group.modelData.entries

                            Rectangle {
                                id: card

                                required property var modelData
                                width: group.width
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
                                            text: card.modelData.summary || "Notification"
                                            wrapMode: Text.Wrap
                                            maximumLineCount: 2
                                        }
                                        KText {
                                            text: Qt.formatDateTime(card.modelData.time, "HH:mm")
                                            color: Theme.muted
                                            font.family: Theme.mono
                                        }
                                        KButton {
                                            text: "Dismiss"
                                            Accessible.name: "Dismiss " + card.modelData.summary
                                            onActiveFocusChanged: if (activeFocus) root.showFocus(this)
                                            onClicked: {
                                                // Dismissal can destroy this delegate synchronously.
                                                closeButton.forceActiveFocus();
                                                Notifications.dismiss(card.modelData.id);
                                            }
                                        }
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
                                            model: Notifications.actionsFor(card.modelData).slice(0, 8)
                                                .map(action => ({ entry: card.modelData, action: action, label: action.text }))

                                            KButton {
                                                required property var modelData
                                                text: (modelData.label || "Open").slice(0, 28)
                                                labelWidth: Math.max(0, details.width - 22)
                                                onClicked: {
                                                    if (!root.showingSettings && Kazeni.panel === "notifications")
                                                        Notifications.invoke(modelData.entry, modelData.action, modelData.label);
                                                }
                                                onActiveFocusChanged: if (activeFocus) root.showFocus(this)
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }

            ScrollBar.vertical: ScrollBar {}
        }
    }

    onShowingSettingsChanged: feed.contentY = 0
}
