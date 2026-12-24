import QtQuick
import QtQuick.Layouts

// Kitsu status. During a coding session it shows the guest agent's live
// state, commit, command count and latest message, with Pause and Resume.
// Without a session it says so plainly instead of showing sample tasks.
FocusScope {
    id: root
    property bool ownerDesktop: false

    focus: true
    width: 340
    height: column.implicitHeight + 32
    Rectangle {
        anchors.fill: parent
        radius: Theme.panelRadius
        color: Theme.surface
        border.width: 1
        border.color: Theme.edge
    }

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
                text: "Kitsu"
                font.pixelSize: 14
                font.weight: Font.Bold
            }
            KButton {
                visible: fox.canGreet
                text: "Say hello"
                onClicked: fox.greet()
            }
            KButton {
                focus: true
                text: "Close"
                onClicked: Kazeni.close()
            }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 14

            KitsuCompanion {
                id: fox
                Layout.alignment: Qt.AlignTop
                size: 78
                restingPose: Agent.present ? Agent.pose : 3
                canGreet: !Agent.present
            }

            ColumnLayout {
                Layout.fillWidth: true
                Layout.alignment: Qt.AlignTop
                spacing: 4

                Row {
                    spacing: 8

                    StatusDot {
                        visible: Agent.present
                        anchors.verticalCenter: parent.verticalCenter
                    }
                    KText {
                        anchors.verticalCenter: parent.verticalCenter
                        textFormat: Text.PlainText
                        text: Agent.present ? Agent.label : (fox.greeting ? "Hello!" : "Ready")
                        color: Agent.present ? Agent.tone : Theme.accent
                        font.pixelSize: 15
                        font.weight: Font.Bold
                    }
                }
                Text {
                    Layout.fillWidth: true
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    maximumLineCount: 6
                    elide: Text.ElideRight
                    color: Theme.muted
                    font.family: Theme.font
                    font.pixelSize: 12
                    font.weight: Font.Medium
                    lineHeight: 1.25
                    text: {
                        if (!Agent.present && root.ownerDesktop)
                            return "Choose a project to ask about tasks, approvals and available workers.";
                        if (!Agent.present)
                            return "No coding session is running on this desktop.";
                        if (Agent.pausing)
                            return "Pause requested. The agent stops before its next command.";
                        if (Agent.resuming)
                            return "Resume requested. The agent continues at its next check.";
                        return Agent.message || "No progress message yet.";
                    }
                }
            }
        }

        KButton {
            visible: root.ownerDesktop && !Agent.present
            Layout.fillWidth: true
            text: "Ask Kitsu"
            iconName: "pulse"
            onClicked: Kazeni.run(["/usr/local/bin/kazeni-mission", "--open", "centre"])
        }

        // Session facts: short commit and command count.
        RowLayout {
            visible: Agent.present
            Layout.fillWidth: true
            spacing: 8

            Repeater {
                model: [
                    {
                        key: "Commit",
                        value: Agent.shortCommit || "—"
                    },
                    {
                        key: "Commands",
                        value: String(Agent.commands)
                    }
                ]

                Rectangle {
                    required property var modelData
                    Layout.fillWidth: true
                    implicitHeight: 44
                    radius: 8
                    color: Theme.lift
                    border.width: 1
                    border.color: Theme.hair

                    Accessible.role: Accessible.StaticText
                    Accessible.name: modelData.key + " " + modelData.value

                    Column {
                        anchors.left: parent.left
                        anchors.leftMargin: 10
                        anchors.right: parent.right
                        anchors.rightMargin: 10
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 2

                        KText {
                            width: parent.width
                            textFormat: Text.PlainText
                            text: modelData.key
                            color: Theme.muted
                            font.pixelSize: 11
                            font.weight: Font.Medium
                        }
                        KText {
                            width: parent.width
                            textFormat: Text.PlainText
                            text: modelData.value
                            font.family: Theme.mono
                            font.pixelSize: 13
                        }
                    }
                }
            }
        }

        KButton {
            visible: Agent.canControl
            Layout.fillWidth: true
            readonly property bool held: Agent.pauseRequested || Agent.phase === "paused"
            text: held ? "Resume agent" : "Pause agent"
            iconName: held ? "play" : "pause"
            onClicked: Agent.togglePause()
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 8

            KButton {
                Layout.fillWidth: true
                text: Settings.showKitsu ? "Hide from desktop" : "Show on desktop"
                iconName: Settings.showKitsu ? "eyeOff" : "eye"
                onClicked: Kazeni.setKitsuVisible(!Settings.showKitsu)
            }
            KButton {
                Layout.fillWidth: true
                text: "Control centre"
                iconName: "settings"
                onClicked: Kazeni.reopen("settings")
            }
        }
    }
}
