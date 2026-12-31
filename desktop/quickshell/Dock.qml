import QtQuick
import Quickshell
import Quickshell.Wayland

PanelWindow {
    id: root

    required property var modelData

    readonly property string position: DockSettings.position
    readonly property bool vertical: position !== "Bottom"
    readonly property bool atLeft: position === "Left"
    readonly property var apps: DockModel.entries(modelData.name)
    readonly property int tile: DockSettings.size
    readonly property int spacing: 4
    readonly property int inset: 6
    readonly property int pitch: tile + spacing
    readonly property int thickness: tile + 2 * inset
    readonly property int availableLength: Math.max(thickness, vertical ? modelData.height - Theme.barHeight - 22 : modelData.width - 20)
    readonly property int dockLength: Math.min(availableLength, thickness + apps.length * pitch)
    readonly property bool expanded: !DockSettings.autoHide || heldOpen || reveal
    readonly property bool heldOpen: dockHover.hovered || showPreferences || dragId !== ""
    readonly property int visibleThickness: expanded ? thickness : 5

    property bool reveal: false
    property bool showPreferences: false
    property var selectedApp: null
    property string dragId: ""
    property int dropIndex: -1

    screen: modelData
    visible: DockSettings.enabled
    anchors.bottom: !vertical
    anchors.left: atLeft
    anchors.right: position === "Right"
    implicitWidth: vertical ? visibleThickness + (showPreferences ? preferences.width : 0)
                            : Math.max(dockLength, showPreferences ? preferences.width : 0)
    implicitHeight: vertical ? Math.max(dockLength, showPreferences ? preferences.height : 0)
                             : visibleThickness + (showPreferences ? preferences.height : 0)
    exclusiveZone: DockSettings.autoHide ? 0 : thickness
    WlrLayershell.layer: WlrLayer.Top
    WlrLayershell.namespace: "kazeni-dock"
    WlrLayershell.keyboardFocus: showPreferences ? WlrKeyboardFocus.OnDemand : WlrKeyboardFocus.None
    color: "transparent"

    mask: Region {
        Region { item: panel }
        Region { item: root.showPreferences ? preferences : null }
    }

    onHeldOpenChanged: {
        if (heldOpen) {
            hideDelay.stop();
            reveal = true;
        } else {
            hideDelay.restart();
        }
    }

    onVisibleChanged: {
        if (!visible) {
            showPreferences = false;
            reveal = false;
            cancelDrag();
        }
    }

    function openPreferences(app) {
        if (showPreferences && !selectedApp && !app) {
            showPreferences = false;
            return;
        }
        selectedApp = app;
        showPreferences = true;
    }

    function cancelDrag() {
        dragId = "";
        dropIndex = -1;
    }

    function updateDrop(source, x, y) {
        const point = source.mapToItem(scroller, x, y);
        const along = vertical ? point.y : point.x;
        const across = vertical ? point.x : point.y;
        const viewLength = vertical ? scroller.height : scroller.width;
        const offset = vertical ? scroller.contentY : scroller.contentX;
        const index = Math.floor((along + offset + spacing / 2) / pitch);
        dropIndex = along >= 0 && along < viewLength && across >= 0 && across < tile
            && index >= 0 && index < DockSettings.pinned.length ? index : -1;
    }

    Timer {
        id: hideDelay
        interval: 380
        onTriggered: root.reveal = false
    }

    Rectangle {
        id: panel

        x: root.vertical ? (root.atLeft ? 0 : root.width - width) : Math.round((root.width - width) / 2)
        y: root.vertical ? Math.round((root.height - height) / 2) : root.height - height
        width: root.vertical ? root.visibleThickness : root.dockLength
        height: root.vertical ? root.dockLength : root.visibleThickness
        radius: root.expanded ? Theme.panelRadius : 3
        color: root.expanded ? Theme.surface : Theme.accent
        border.color: Theme.edge
        border.width: root.expanded ? 1 : 0
        clip: true

        HoverHandler { id: dockHover }

        Item {
            id: contents

            anchors.fill: parent
            anchors.margins: root.inset
            visible: opacity > 0
            enabled: root.expanded
            opacity: root.expanded ? 1 : 0

            Behavior on opacity {
                NumberAnimation { duration: Theme.anim }
            }

            Flickable {
                id: scroller

                width: root.vertical ? root.tile : Math.max(0, contents.width - root.pitch)
                height: root.vertical ? Math.max(0, contents.height - root.pitch) : root.tile
                contentWidth: root.vertical ? width : strip.width
                contentHeight: root.vertical ? strip.height : height
                flickableDirection: root.vertical ? Flickable.VerticalFlick : Flickable.HorizontalFlick
                boundsBehavior: Flickable.StopAtBounds
                clip: true

                WheelHandler {
                    onWheel: event => {
                        const delta = event.angleDelta.y || event.angleDelta.x;
                        if (root.vertical)
                            scroller.contentY = Math.max(0, Math.min(scroller.contentHeight - scroller.height, scroller.contentY - delta / 2));
                        else
                            scroller.contentX = Math.max(0, Math.min(scroller.contentWidth - scroller.width, scroller.contentX - delta / 2));
                    }
                }

                Grid {
                    id: strip
                    columns: root.vertical ? 1 : Math.max(1, buttons.count)
                    spacing: root.spacing

                    Repeater {
                        id: buttons
                        model: root.apps.length

                        Rectangle {
                            id: button

                            required property int index
                            readonly property var app: root.apps[index]
                            readonly property bool dragging: root.dragId !== "" && root.dragId === app?.id
                            readonly property bool destination: root.dropIndex === index
                            property point pressedAt
                            property string pressedKey: ""
                            property bool dragged: false

                            width: root.tile
                            height: root.tile
                            radius: Theme.radius
                            color: pointer.pressed || dragging ? Theme.accentWash
                                : pointer.containsMouse ? Theme.hover : app?.focused ? Theme.accentTint : "transparent"
                            border.width: destination || app?.focused ? 1 : 0
                            border.color: destination ? Theme.accent : Theme.edge

                            Accessible.role: Accessible.Button
                            Accessible.name: app ? app.label : ""
                            Accessible.description: app?.pinned ? "Pinned application" : "Running application"
                            Accessible.onPressAction: if (app) DockModel.activate(app)

                            OverviewAppIcon {
                                anchors.centerIn: parent
                                size: root.tile - 15
                                source: button.app?.icon || ""
                                label: button.app?.label || ""
                                opacity: button.dragging ? 0.6 : 1
                            }

                            Rectangle {
                                anchors.horizontalCenter: parent.horizontalCenter
                                anchors.bottom: parent.bottom
                                anchors.bottomMargin: 2
                                width: button.app?.focused ? 16 : 5
                                height: 3
                                radius: 2
                                visible: (button.app?.local.length || 0) > 0
                                color: button.app?.focused ? Theme.accent : Theme.muted
                            }

                            MouseArea {
                                id: pointer

                                anchors.fill: parent
                                acceptedButtons: Qt.LeftButton | Qt.RightButton
                                hoverEnabled: true
                                cursorShape: button.dragging ? Qt.ClosedHandCursor : Qt.PointingHandCursor
                                preventStealing: button.app?.pinned || false
                                onPressed: mouse => {
                                    button.dragged = false;
                                    button.pressedAt = Qt.point(mouse.x, mouse.y);
                                    button.pressedKey = button.app?.key || "";
                                }
                                onPositionChanged: mouse => {
                                    if (!(mouse.buttons & Qt.LeftButton) || !button.app?.pinned
                                        || button.app.key !== button.pressedKey)
                                        return;
                                    if (!button.dragged && Math.hypot(mouse.x - button.pressedAt.x, mouse.y - button.pressedAt.y) >= 8) {
                                        button.dragged = true;
                                        root.dragId = button.app.id;
                                    }
                                    if (button.dragged)
                                        root.updateDrop(pointer, mouse.x, mouse.y);
                                }
                                onReleased: mouse => {
                                    if (button.dragged) {
                                        root.updateDrop(pointer, mouse.x, mouse.y);
                                        const sourceId = root.dragId;
                                        const targetId = DockSettings.pinned[root.dropIndex];
                                        root.cancelDrag();
                                        DockSettings.reorder(sourceId, targetId);
                                    }
                                }
                                onCanceled: if (button.dragged) root.cancelDrag()
                                onClicked: mouse => {
                                    if (!button.app || button.app.key !== button.pressedKey || button.dragged)
                                        return;
                                    if (mouse.button === Qt.RightButton)
                                        root.openPreferences(button.app);
                                    else
                                        DockModel.activate(button.app);
                                }
                            }
                        }
                    }
                }
            }

            Rectangle {
                id: options
                x: root.vertical ? 0 : contents.width - width
                y: root.vertical ? contents.height - height : 0
                width: root.tile
                height: root.tile
                radius: Theme.radius
                color: optionsPointer.containsMouse || root.showPreferences ? Theme.hover : Theme.lift

                Accessible.role: Accessible.Button
                Accessible.name: "Dock settings"
                Accessible.onPressAction: root.openPreferences(null)

                Icon {
                    anchors.centerIn: parent
                    name: "settings"
                    size: 19
                    color: Theme.accent
                }
                MouseArea {
                    id: optionsPointer
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: root.openPreferences(null)
                }
            }
        }
    }

    DockPreferences {
        id: preferences

        visible: root.showPreferences
        app: root.selectedApp
        width: Math.min(implicitWidth, Math.max(0, root.modelData.width - root.thickness))
        height: implicitHeight
        x: root.vertical ? (root.atLeft ? panel.width : 0) : Math.round((root.width - width) / 2)
        y: root.vertical ? Math.round((root.height - height) / 2) : 0

        onCloseRequested: root.showPreferences = false
    }
}
