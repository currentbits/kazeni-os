import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Rectangle {
    id: root

    radius: Theme.panelRadius
    color: Theme.surface
    border.width: 1
    border.color: Theme.edge

    Component.onCompleted: {
        editor.text = ScratchpadStore.note;
        editor.forceActiveFocus();
        if (ScratchpadStore.error === "")
            ScratchpadStore.load();
    }

    Connections {
        target: ScratchpadStore
        function onReadyChanged() {
            editor.text = ScratchpadStore.note;
            editor.forceActiveFocus();
        }
    }

    MouseArea { anchors.fill: parent }

    Keys.onPressed: event => {
        if (event.key === Qt.Key_S && event.modifiers === Qt.ControlModifier) {
            root.saveOrRetry();
            event.accepted = true;
        }
    }

    function saveOrRetry() {
        if (ScratchpadStore.ready)
            ScratchpadStore.flush();
        else
            ScratchpadStore.load();
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 16
        spacing: 12

        RowLayout {
            Layout.fillWidth: true
            spacing: 10

            Rectangle {
                implicitWidth: 3
                implicitHeight: 20
                radius: 2
                color: Theme.accent
            }

            KText {
                Layout.fillWidth: true
                text: "Scratchpad"
                font.pixelSize: 20
                font.bold: true
                Accessible.role: Accessible.Heading
            }

            KButton {
                id: closeButton

                text: "Close"
                KeyNavigation.tab: editor
                KeyNavigation.backtab: retryButton.visible ? retryButton : editor
                Accessible.description: "Escape"
                onClicked: Kazeni.close()
            }
        }

        ScrollView {
            Layout.fillWidth: true
            Layout.fillHeight: true
            contentWidth: availableWidth
            clip: true
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff

            TextArea {
                id: editor

                activeFocusOnTab: true
                KeyNavigation.priority: KeyNavigation.BeforeItem
                KeyNavigation.tab: retryButton.visible ? retryButton : closeButton
                KeyNavigation.backtab: closeButton
                readOnly: !ScratchpadStore.ready
                textFormat: TextEdit.PlainText
                wrapMode: TextEdit.Wrap
                placeholderText: ScratchpadStore.ready ? "Write a quick note…" : ""
                placeholderTextColor: Theme.muted
                Accessible.name: "Scratchpad note"
                font.family: Theme.font
                font.pixelSize: 15
                color: Theme.text
                selectionColor: Theme.accent
                selectedTextColor: Theme.base
                padding: 14

                background: Rectangle {
                    radius: Theme.radius
                    color: Theme.lift
                    border.width: 1
                    border.color: editor.activeFocus ? Theme.accent : Theme.hair
                }

                onTextChanged: ScratchpadStore.edit(text)
            }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 8

            KText {
                Layout.fillWidth: true
                text: ScratchpadStore.error || (!ScratchpadStore.ready ? "Opening note…"
                    : ScratchpadStore.operation === "write" ? "Saving…"
                    : ScratchpadStore.dirty ? "Waiting to save…" : "Saved locally")
                wrapMode: Text.WordWrap
                elide: Text.ElideNone
                color: ScratchpadStore.error ? Theme.danger : Theme.muted
                font.pixelSize: 12
            }

            KButton {
                id: retryButton

                text: "Retry"
                KeyNavigation.tab: closeButton
                KeyNavigation.backtab: editor
                visible: ScratchpadStore.error !== ""
                onClicked: {
                    editor.forceActiveFocus();
                    root.saveOrRetry();
                }
            }

            KText {
                visible: root.width >= 410 && ScratchpadStore.error === ""
                text: "Ctrl+S to save"
                color: Theme.muted
                font.pixelSize: 12
            }
        }
    }
}
