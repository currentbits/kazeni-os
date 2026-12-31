import QtQuick
import Quickshell.Hyprland
import "workspaceSlots.js" as Slots

// Numbered Hyprland workspaces for one monitor. The active one gets the
// theme accent and an underline. Always shows 1-4, more when they exist.
Item {
    id: root

    property var monitor: null
    property int cellWidth: 30

    readonly property int activeId: monitor && monitor.activeWorkspace ? monitor.activeWorkspace.id : 0
    readonly property var localIds: WorkspaceMap.idsFor(monitor ? monitor.name : "")
    readonly property var occupied: Hyprland.workspaces.values
        .filter(ws => monitor && ws.monitor === monitor && Slots.valid(ws.id)
                && (!ws.toplevels || ws.toplevels.values.length > 0))
        .map(ws => ws.id)
    readonly property var numberedIds: {
        const configured = Object.keys(WorkspacePreferences.record.details).map(Number);
        if (WorkspaceMap.multiple)
            return Slots.visible(localIds, activeId, occupied.concat(configured));
        const ids = [...new Set([...occupied, ...configured, activeId].filter(Slots.valid))];
        const count = Math.min(10, Math.max(4, ...ids));
        return Array.from({ length: count }, (_, i) => i + 1).concat(ids.filter(id => id > 10).sort((a,b) => a-b));
    }

    readonly property var workspaceIds: WorkspaceMap.ordered(numberedIds)

    function choose(id) {
        if (workspaceIds.includes(id))
            WorkspaceMap.activate(monitor, id, false);
    }

    implicitWidth: row.implicitWidth
    implicitHeight: Theme.barHeight

    Flickable {
        id: viewport
        anchors.fill: parent
        contentWidth: row.width
        flickableDirection: Flickable.HorizontalFlick
        boundsBehavior: Flickable.StopAtBounds
        clip: true

        function revealActive() {
            const index = root.workspaceIds.indexOf(root.activeId);
            if (index < 0)
                return;
            row.forceLayout();
            const item = cells.itemAt(index);
            if (!item)
                return;
            const x = item.x;
            contentX = Math.max(0, Math.min(contentWidth - width,
                Math.max(x + item.width - width, Math.min(contentX, x))));
        }

        onWidthChanged: revealActive()
        onContentWidthChanged: revealActive()

        Connections {
            target: root
            function onActiveIdChanged() { viewport.revealActive(); }
            function onWorkspaceIdsChanged() { viewport.revealActive(); }
        }

        Row {
            id: row
            height: viewport.height

            Repeater {
                id: cells
                model: root.workspaceIds

                delegate: Item {
                    id: cell

                    required property int modelData
                    readonly property int wsId: modelData
                    readonly property int number: WorkspaceMap.multiple ? root.localIds.indexOf(wsId) + 1 : wsId
                    readonly property bool active: wsId === root.activeId
                    readonly property bool used: root.occupied.indexOf(wsId) >= 0

                    readonly property string name: WorkspaceMap.nameFor(wsId)

                    width: name ? Math.max(root.cellWidth, Math.min(120, Math.ceil(labelMetrics.advanceWidth) + 14)) : root.cellWidth
                    height: row.height

                    Accessible.role: Accessible.Button
                    Accessible.name: "Workspace " + number + (name ? ", " + name : "") + (active ? ", active" : "")
                    Accessible.onPressAction: root.choose(cell.wsId)

                    Rectangle {
                        anchors.fill: parent
                        color: cell.active ? Theme.accentTint : (hit.containsMouse ? Theme.hover : "transparent")
                        Behavior on color {
                            ColorAnimation {
                                duration: Theme.anim
                            }
                        }
                    }

                    // Measure the full label independently of the elided caption's width.
                    TextMetrics {
                        id: labelMetrics
                        font: caption.font
                        text: caption.text
                    }

                    Text {
                        id: caption
                        anchors.centerIn: parent
                        width: parent.width - 12
                        horizontalAlignment: Text.AlignHCenter
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                        text: cell.name ? cell.number + " " + cell.name : cell.number
                        font.family: Theme.mono
                        font.pixelSize: 13
                        font.weight: Font.DemiBold
                        color: cell.active ? Theme.accent : (cell.used ? Theme.text : Theme.muted)
                        opacity: cell.active || cell.used ? 1 : 0.7
                    }

                    Rectangle {
                        anchors.bottom: parent.bottom
                        anchors.horizontalCenter: parent.horizontalCenter
                        width: cell.active ? parent.width * 0.8 : 0
                        height: 2
                        color: Theme.accent
                        Behavior on width {
                            NumberAnimation {
                                duration: Theme.anim
                                easing.type: Easing.OutCubic
                            }
                        }
                    }

                    MouseArea {
                        id: hit
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: root.choose(cell.wsId)
                    }
                }
            }
        }
    }

    MouseArea {
        anchors.fill: parent
        acceptedButtons: Qt.NoButton
        onWheel: wheel => {
            const ids = root.workspaceIds.filter(id => id === root.activeId || root.occupied.includes(id));
            root.choose(Slots.cycle(ids, root.activeId, wheel.angleDelta.y));
        }
    }
}
