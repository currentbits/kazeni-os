import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "notificationRules.js" as Rules

Rectangle {
    id: root

    readonly property var locale: Qt.locale()
    readonly property date now: NotificationState.now
    readonly property bool ownerDesktop: Host.ownerDesktop
    property date selectedDay: new Date()
    property bool clockOpen: false
    property string inputError: ""
    readonly property date month: new Date(selectedDay.getFullYear(), selectedDay.getMonth(), 1, 12)

    implicitWidth: 340
    implicitHeight: body.implicitHeight + 32
    radius: Theme.panelRadius
    color: Theme.surface
    border.width: 1
    border.color: Theme.edge

    Component.onCompleted: today.forceActiveFocus()

    function sameDay(first, second) {
        return first.getFullYear() === second.getFullYear() && first.getMonth() === second.getMonth()
            && first.getDate() === second.getDate();
    }

    function moveDay(day, offset) {
        selectedDay = new Date(day.getFullYear(), day.getMonth(), day.getDate() + offset, 12);
        Qt.callLater(() => {
            const index = days.model.findIndex(date => root.sameDay(date, root.selectedDay));
            const button = days.itemAt(index);
            if (button && !root.clockOpen)
                button.forceActiveFocus();
        });
    }

    function addReminder() {
        const due = Rules.reminderTime(selectedDay, reminderTime.text);
        if (!reminderTitle.text.trim() || !Number.isFinite(due) || due <= Date.now()) {
            inputError = "Enter a reminder and a future time in HH:mm format.";
            return;
        }
        if (!NotificationState.addEvent("reminder", reminderTitle.text, due)) {
            inputError = "Cancel an event before adding another. The limit is 20.";
            return;
        }
        reminderTitle.clear();
        inputError = "";
    }

    function startTimer() {
        const minutes = Number(duration.text);
        if (!/^\d+$/.test(duration.text) || minutes < 1 || minutes > 1440) {
            inputError = "Enter a duration from 1 to 1440 minutes.";
            return;
        }
        if (!NotificationState.addEvent("timer", timerTitle.text, Date.now() + minutes * 60000)) {
            inputError = "Cancel an event before adding another. The limit is 20.";
            return;
        }
        timerTitle.clear();
        inputError = "";
    }

    function remaining(due) {
        const seconds = Math.max(0, Math.ceil((due - now.getTime()) / 1000));
        const minutes = Math.floor(seconds / 60);
        return minutes + ":" + ("0" + seconds % 60).slice(-2) + " left";
    }

    MouseArea { anchors.fill: parent }

    ColumnLayout {
        id: body
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.margins: 16
        spacing: 8

        RowLayout {
            Layout.fillWidth: true

            KButton {
                text: "‹"
                visible: !root.clockOpen
                Accessible.name: "Previous month"
                onClicked: root.selectedDay = new Date(root.month.getFullYear(), root.month.getMonth() - 1, 1, 12)
            }
            KText {
                Layout.fillWidth: true
                horizontalAlignment: Text.AlignHCenter
                text: root.clockOpen ? "Clock" : root.month.toLocaleDateString(root.locale, "MMMM yyyy")
                font.bold: true
            }
            KButton {
                text: "›"
                visible: !root.clockOpen
                Accessible.name: "Next month"
                onClicked: root.selectedDay = new Date(root.month.getFullYear(), root.month.getMonth() + 1, 1, 12)
            }
        }

        DayOfWeekRow {
            Layout.fillWidth: true
            visible: !root.clockOpen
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

        GridLayout {
            Layout.fillWidth: true
            columns: 7
            rowSpacing: 2
            columnSpacing: 2
            visible: !root.clockOpen

            Repeater {
                id: days
                model: Rules.calendarDays(root.month, root.locale.firstDayOfWeek)

                delegate: Rectangle {
                    id: dayButton
                    required property date modelData
                    readonly property bool selected: root.sameDay(modelData, root.selectedDay)
                    readonly property bool isToday: root.sameDay(modelData, root.now)
                    readonly property bool hasReminder: root.ownerDesktop && NotificationState.events.some(event =>
                        event.kind === "reminder" && root.sameDay(modelData, new Date(event.due)))
                    Layout.fillWidth: true
                    Layout.preferredWidth: 32
                    implicitHeight: 26
                    radius: 5
                    color: selected || isToday ? Theme.accentTint : "transparent"
                    border.color: Theme.accent
                    border.width: activeFocus ? 1 : 0
                    activeFocusOnTab: selected

                    Accessible.role: Accessible.Button
                    Accessible.name: modelData.toLocaleDateString(root.locale, "dddd d MMMM yyyy")
                        + (isToday ? ", today" : "") + (hasReminder ? ", reminder" : "")
                    Accessible.onPressAction: choose()
                    Keys.onReturnPressed: choose()
                    Keys.onEnterPressed: choose()
                    Keys.onSpacePressed: choose()
                    Keys.onLeftPressed: root.moveDay(modelData, -1)
                    Keys.onRightPressed: root.moveDay(modelData, 1)
                    Keys.onUpPressed: root.moveDay(modelData, -7)
                    Keys.onDownPressed: root.moveDay(modelData, 7)

                    function choose() {
                        root.moveDay(modelData, 0);
                    }

                    KText {
                        anchors.fill: parent
                        horizontalAlignment: Text.AlignHCenter
                        text: dayButton.modelData.getDate() + (dayButton.hasReminder ? " •" : "")
                        color: dayButton.selected || dayButton.isToday ? Theme.accent
                            : dayButton.modelData.getMonth() === root.month.getMonth() ? Theme.text : Theme.muted
                        font.bold: dayButton.isToday
                    }

                    MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        onClicked: dayButton.choose()
                    }
                }
            }
        }

        ColumnLayout {
            Layout.fillWidth: true
            visible: root.ownerDesktop && !root.clockOpen && NotificationState.ready

            KText {
                Layout.fillWidth: true
                text: "Reminder for " + root.selectedDay.toLocaleDateString(root.locale, "d MMMM")
            }
            TextField {
                id: reminderTitle
                Layout.fillWidth: true
                placeholderText: "Reminder"
                maximumLength: 120
                Accessible.name: "Reminder"
            }
            RowLayout {
                Layout.fillWidth: true

                TextField {
                    id: reminderTime
                    Layout.fillWidth: true
                    placeholderText: "HH:mm"
                    maximumLength: 5
                    Accessible.name: "Reminder time, 24-hour HH:mm"
                    onAccepted: root.addReminder()
                }
                KButton {
                    text: "Add reminder"
                    onClicked: root.addReminder()
                }
            }
        }

        ColumnLayout {
            Layout.fillWidth: true
            visible: root.ownerDesktop && root.clockOpen && NotificationState.ready

            TextField {
                id: timerTitle
                Layout.fillWidth: true
                placeholderText: "Timer name (optional)"
                maximumLength: 120
                Accessible.name: "Timer name"
            }
            RowLayout {
                Layout.fillWidth: true

                TextField {
                    id: duration
                    Layout.fillWidth: true
                    placeholderText: "Minutes"
                    maximumLength: 4
                    inputMethodHints: Qt.ImhDigitsOnly
                    Accessible.name: "Timer duration in minutes"
                    onAccepted: root.startTimer()
                }
                KButton {
                    text: "Start timer"
                    onClicked: root.startTimer()
                }
            }

            ScrollView {
                id: eventList
                Layout.fillWidth: true
                Layout.preferredHeight: Math.min(events.implicitHeight, 180)
                contentWidth: availableWidth
                clip: true

                ColumnLayout {
                    id: events
                    width: eventList.availableWidth

                    Repeater {
                        model: root.ownerDesktop && root.clockOpen ? NotificationState.events : []

                        RowLayout {
                            id: eventRow
                            required property var modelData
                            Layout.fillWidth: true

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 0

                                KText {
                                    Layout.fillWidth: true
                                    textFormat: Text.PlainText
                                    text: eventRow.modelData.title || "Timer"
                                }
                                KText {
                                    Layout.fillWidth: true
                                    text: eventRow.modelData.kind === "timer"
                                        ? root.remaining(eventRow.modelData.due)
                                        : Qt.formatDateTime(new Date(eventRow.modelData.due), "d MMM HH:mm")
                                    color: Theme.muted
                                }
                            }
                            KButton {
                                text: "Cancel"
                                Accessible.name: "Cancel " + (eventRow.modelData.title || "timer")
                                onClicked: {
                                    NotificationState.cancel(eventRow.modelData.id);
                                    closeButton.forceActiveFocus();
                                }
                                onActiveFocusChanged: if (activeFocus) {
                                    const view = eventList.contentItem;
                                    const y = eventRow.mapToItem(events, 0, 0).y;
                                    view.contentY = Math.max(0, Math.min(y,
                                        Math.max(view.contentY, y + eventRow.height - view.height)));
                                }
                            }
                        }
                    }
                }
            }
        }

        KText {
            Layout.fillWidth: true
            visible: root.ownerDesktop && (root.inputError !== "" || NotificationState.error !== "")
            text: root.inputError || NotificationState.error
            wrapMode: Text.Wrap
            color: Theme.warn
        }

        RowLayout {
            Layout.fillWidth: true

            KButton {
                id: today
                text: "Today"
                visible: !root.clockOpen
                onClicked: root.selectedDay = new Date()
            }
            KButton {
                text: root.clockOpen ? "Calendar" : "Clock"
                visible: root.ownerDesktop
                onClicked: {
                    root.clockOpen = !root.clockOpen;
                    root.inputError = "";
                }
            }

            Item { Layout.fillWidth: true }

            KButton {
                id: closeButton
                text: "Close"
                onClicked: Kazeni.close()
            }
        }
    }
}
