import QtQuick
import Quickshell
import Quickshell.Hyprland

// Numbered Hyprland workspaces for one monitor. The active one gets the
// theme accent and an underline. Always shows 1-4, more when they exist.
Item {
    id: root

    property var monitor: null
    property int cellWidth: 30

    readonly property int activeId: (monitor && monitor.activeWorkspace) ? monitor.activeWorkspace.id : (Hyprland.focusedWorkspace ? Hyprland.focusedWorkspace.id : 1)
    readonly property var occupied: {
        const ids = [];
        const all = Hyprland.workspaces.values;
        for (let i = 0; i < all.length; i++) {
            const ws = all[i];
            if (ws.id <= 0)
                continue;
            const windows = ws.toplevels ? ws.toplevels.values.length : 1;
            if (windows > 0)
                ids.push(ws.id);
        }
        return ids;
    }
    readonly property int count: Math.min(10, Math.max(4, activeId, ...occupied))
    readonly property var workspaceIds: {
        const ids = Array.from({ length: count }, (_, index) => index + 1);
        for (const id of [...occupied, activeId]) {
            if (id > 10 && !ids.includes(id))
                ids.push(id);
        }
        return ids.sort((a, b) => a - b);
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
            const x = index * root.cellWidth;
            contentX = Math.max(0, Math.min(contentWidth - width,
                Math.max(x + root.cellWidth - width, Math.min(contentX, x))));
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
                model: root.workspaceIds

                delegate: Item {
                    id: cell

                    required property int modelData
                    readonly property int wsId: modelData
                    readonly property bool active: wsId === root.activeId
                    readonly property bool used: root.occupied.indexOf(wsId) >= 0

                    width: root.cellWidth
                    height: row.height

                    Accessible.role: Accessible.Button
                    Accessible.name: "Workspace " + wsId + (active ? ", active" : "")
                    Accessible.onPressAction: Hyprland.dispatch(`hl.dsp.focus({ workspace = ${cell.wsId} })`)

                    Rectangle {
                        anchors.fill: parent
                        color: cell.active ? Theme.accentTint : (hit.containsMouse ? Theme.hover : "transparent")
                        Behavior on color {
                            ColorAnimation {
                                duration: Theme.anim
                            }
                        }
                    }

                    Text {
                        anchors.centerIn: parent
                        text: cell.wsId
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
                        onClicked: Hyprland.dispatch(`hl.dsp.focus({ workspace = ${cell.wsId} })`)
                    }
                }
            }
        }
    }

    MouseArea {
        anchors.fill: parent
        acceptedButtons: Qt.NoButton
        onWheel: wheel => Hyprland.dispatch(wheel.angleDelta.y > 0
            ? 'hl.dsp.focus({ workspace = "e-1" })' : 'hl.dsp.focus({ workspace = "e+1" })')
    }
}
