import QtQuick

Column {
    id: root

    required property int workspaceId
    required property string layout
    property bool canReorderEarlier: false
    property bool canReorderLater: false
    property int editingId: 0

    signal cycleLayout()
    signal reorder(int step)
    signal editingDone()

    visible: WorkspacePreferences.writable || WorkspacePreferences.error !== ""
    height: visible ? implicitHeight : 0
    spacing: 6

    onWorkspaceIdChanged: if (editingId)
        endRename();

    function beginRename() {
        if (!WorkspacePreferences.writable)
            return;
        editingId = workspaceId;
        nameInput.text = WorkspaceMap.nameFor(workspaceId);
        nameInput.forceActiveFocus();
        nameInput.selectAll();
    }

    function endRename() {
        // The overview is a FocusScope. Hiding a focused TextInput still
        // lets it consume editing shortcuts such as Ctrl+Shift+Left.
        nameInput.focus = false;
        editingId = 0;
        editingDone();
    }

    Flow {
        width: parent.width
        visible: WorkspacePreferences.writable && root.editingId === 0
        spacing: 6

        KButton {
            text: "Layout · " + (root.layout === "scrolling" ? "Scrolling" : root.layout === "floating" ? "Floating" : "Dwindle")
            activeFocusOnTab: false
            onClicked: root.cycleLayout()
        }
        KButton {
            text: "Rename"
            activeFocusOnTab: false
            onClicked: root.beginRename()
        }
        KButton {
            text: "Move workspace left"
            enabled: root.canReorderEarlier
            opacity: enabled ? 1 : 0.45
            activeFocusOnTab: false
            onClicked: root.reorder(-1)
        }
        KButton {
            text: "Move workspace right"
            enabled: root.canReorderLater
            opacity: enabled ? 1 : 0.45
            activeFocusOnTab: false
            onClicked: root.reorder(1)
        }
    }

    function saveName() {
        if (WorkspacePreferences.rename(editingId, nameInput.text))
            endRename();
    }

    Row {
        width: parent.width
        height: 32
        spacing: 6
        visible: root.editingId !== 0

        Rectangle {
            width: Math.min(290, parent.width - saveButton.implicitWidth - cancelButton.implicitWidth - 12)
            height: parent.height
            radius: Theme.radius
            color: Theme.lift
            border.color: Theme.accent

            TextInput {
                id: nameInput
                anchors.fill: parent
                anchors.leftMargin: 9
                anchors.rightMargin: 9
                verticalAlignment: TextInput.AlignVCenter
                color: Theme.text
                selectionColor: Theme.accentWash
                font.family: Theme.font
                font.pixelSize: 13
                clip: true
                maximumLength: 64
                selectByMouse: true
                Accessible.name: "Workspace name"
                // Consume Enter here so the overview does not also activate the window.
                Keys.onReturnPressed: root.saveName()
                Keys.onEnterPressed: root.saveName()
                Keys.onEscapePressed: root.endRename()
            }
        }

        KButton {
            id: saveButton
            text: "Save"
            activeFocusOnTab: false
            onClicked: root.saveName()
        }
        KButton {
            id: cancelButton
            text: "Cancel"
            activeFocusOnTab: false
            onClicked: root.endRename()
        }
    }

    KText {
        width: parent.width
        text: WorkspacePreferences.error
        visible: text !== ""
        textFormat: Text.PlainText
    }
}
