import QtQuick

// Workspace card for the overview strip: a miniature of the workspace's
// real window arrangement with icons. Windows can be dropped onto it.
Item {
    id: root

    required property var ws
    required property var windows
    required property var overview
    property bool selected: false
    property bool current: false

    signal picked
    signal opened
    signal windowDropped(string address)

    readonly property bool empty: windows.length === 0
    readonly property var rects: overview.layout(windows, ws.box, map.width, map.height, 10, ws.layout === "scrolling")

    implicitWidth: 176
    implicitHeight: 128

    Accessible.role: Accessible.Button
    Accessible.name: "Workspace " + ws.name + (overview.multipleMonitors ? ", " + (ws.monitor || "Unknown display") : "") + ", " + (empty ? "empty" : windows.length + (windows.length === 1 ? " window" : " windows")) + (current ? ", current" : "")
    Accessible.selected: selected
    Accessible.onPressAction: root.opened()

    Rectangle {
        id: frame
        anchors.fill: parent
        radius: Theme.radius + 4
        color: drop.containsDrag ? Theme.accentWash : (root.selected ? Theme.accentTint : (hit.containsMouse ? Theme.hover : Theme.lift))
        border.width: root.selected || drop.containsDrag ? 2 : 1
        border.color: root.selected || drop.containsDrag ? Theme.accent : Theme.edge

        Behavior on color {
            ColorAnimation {
                duration: Theme.anim
            }
        }

        Row {
            id: label
            anchors.top: parent.top
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.margins: 10
            height: 18
            spacing: 6

            KText {
                id: workspaceName
                anchors.verticalCenter: parent.verticalCenter
                width: Math.min(implicitWidth, parent.width - 22)
                text: root.ws.number && root.ws.name !== String(root.ws.number)
                      ? root.ws.number + " · " + root.ws.name : root.ws.name
                textFormat: Text.PlainText
                font.family: Theme.mono
                font.pixelSize: 13
                font.weight: Font.Bold
                color: root.selected || root.current ? Theme.accent : Theme.text
            }
            KText {
                anchors.verticalCenter: parent.verticalCenter
                width: Math.max(0, parent.width - workspaceName.width - 22)
                text: root.empty ? "Empty" : (root.windows.length + (root.windows.length === 1 ? " window" : " windows"))
                textFormat: Text.PlainText
                color: Theme.muted
                font.pixelSize: 11
                font.weight: Font.Medium
            }
        }

        Rectangle {
            visible: root.current
            anchors.top: parent.top
            anchors.right: parent.right
            anchors.margins: 13
            width: 7
            height: 7
            radius: 3.5
            color: Theme.mint
        }

        // Miniature screen.
        Rectangle {
            id: screen
            anchors.top: label.bottom
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            anchors.margins: 10
            anchors.topMargin: 8
            radius: 6
            color: "#26000000"
            border.width: 1
            border.color: Theme.hair
            clip: true

            Item {
                id: map
                anchors.fill: parent
                anchors.margins: 4

                Repeater {
                    model: root.windows.length

                    delegate: Rectangle {
                        required property int index
                        readonly property var win: root.windows[index]
                        readonly property var r: root.rects[index] || { x: 0, y: 0, w: 0, h: 0 }

                        x: r.x
                        y: r.y
                        width: r.w
                        height: r.h
                        z: 500 - Math.min(win.recency, 499)
                        radius: 3
                        color: Theme.surface
                        border.width: 1
                        border.color: win.focused ? Theme.mint : Theme.divider

                        OverviewAppIcon {
                            anchors.centerIn: parent
                            size: Math.max(8, Math.min(20, parent.height * 0.5, parent.width * 0.5))
                            source: parent.win.icon
                            label: parent.win.appId
                        }
                    }
                }
            }

            Icon {
                anchors.centerIn: parent
                visible: root.empty
                name: drop.containsDrag ? "check" : "desktop"
                size: 18
                color: Theme.muted
                opacity: 0.55
            }
        }
    }

    MouseArea {
        id: hit
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onClicked: root.selected ? root.opened() : root.picked()
        onDoubleClicked: root.opened()
    }

    DropArea {
        id: drop
        anchors.fill: parent
        keys: ["kazeni-window"]
        onDropped: dropEvent => {
            if (dropEvent.source && dropEvent.source.address)
                root.windowDropped(dropEvent.source.address);
            dropEvent.accept();
        }
    }
}
