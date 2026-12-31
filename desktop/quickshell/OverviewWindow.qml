import QtQuick

// One window in the overview stage: a composed card with the application
// icon, title and class. It never shows the window's pixels.
Item {
    id: root

    required property var win
    property bool selected: false
    property bool canSwap: false
    property string appName: win.appId
    readonly property bool roomy: width >= 150 && height >= 96

    signal closeRequested
    signal swapRequested(string address)
    signal activated
    signal hovered
    signal dragStarted(real x, real y)
    signal dragMoved(real x, real y)
    signal dragFinished(bool dropped)

    z: selected ? 1000 : 500 - Math.min(win.recency, 499)

    Accessible.role: Accessible.Button
    Accessible.name: (win.title || appName || "Window") + (win.focused ? ", focused" : "")
    Accessible.selected: selected
    Accessible.onPressAction: root.activated()

    Rectangle {
        id: card
        anchors.fill: parent
        anchors.margins: 3
        radius: Theme.radius + 2
        color: Theme.surface
        border.width: root.selected || drop.containsDrag ? 2 : 1
        border.color: root.selected || drop.containsDrag ? Theme.accent : (root.win.focused ? Theme.mint : Theme.edge)
        scale: root.selected && !mouse.dragging ? 1.025 : 1
        opacity: mouse.dragging ? 0.45 : 1
        clip: true

        Behavior on scale {
            NumberAnimation {
                duration: Theme.anim
                easing.type: Easing.OutCubic
            }
        }
        Behavior on border.color {
            ColorAnimation {
                duration: Theme.anim
            }
        }

        // Soft accent wash on the selected card.
        Rectangle {
            anchors.fill: parent
            radius: parent.radius
            color: Theme.accentTint
            visible: root.selected
        }

        // Title strip, like a window header.
        Rectangle {
            id: strip
            anchors.top: parent.top
            anchors.left: parent.left
            anchors.right: parent.right
            height: root.roomy ? 30 : 0
            visible: root.roomy
            color: Theme.lift

            Row {
                anchors.fill: parent
                anchors.leftMargin: 10
                anchors.rightMargin: 10
                spacing: 8

                OverviewAppIcon {
                    anchors.verticalCenter: parent.verticalCenter
                    size: 16
                    source: root.win.icon
                    label: root.appName
                }
                KText {
                    anchors.verticalCenter: parent.verticalCenter
                    width: Math.max(0, parent.width - 48 - (badges.visible ? badges.width + 8 : 0))
                    text: root.win.title || root.appName || "Untitled window"
                    textFormat: Text.PlainText
                    font.pixelSize: 12
                }
                Row {
                    id: badges
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 4
                    visible: root.win.floating || root.win.fullscreen

                    KText {
                        text: root.win.fullscreen ? "full" : "float"
                        font.pixelSize: 10
                        font.family: Theme.mono
                        color: Theme.muted
                    }
                }
            }

            Rectangle {
                anchors.bottom: parent.bottom
                width: parent.width
                height: 1
                color: Theme.hair
            }
        }

        Column {
            anchors.centerIn: parent
            anchors.verticalCenterOffset: strip.height / 2
            width: parent.width - 16
            spacing: 6

            OverviewAppIcon {
                anchors.horizontalCenter: parent.horizontalCenter
                size: Math.max(18, Math.min(64, card.height * 0.34, card.width * 0.3))
                source: root.win.icon
                label: root.appName
            }
            KText {
                width: parent.width
                visible: root.roomy
                horizontalAlignment: Text.AlignHCenter
                text: root.appName
                textFormat: Text.PlainText
                color: Theme.muted
                font.pixelSize: 11
                font.weight: Font.Medium
            }
            KText {
                width: parent.width
                visible: !root.roomy && card.height >= 60
                horizontalAlignment: Text.AlignHCenter
                text: root.win.title || root.appName
                textFormat: Text.PlainText
                font.pixelSize: 10
            }
        }

        Rectangle {
            // Focus marker for the window Hyprland currently focuses.
            visible: root.win.focused
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            anchors.margins: 8
            width: 8
            height: 8
            radius: 4
            color: Theme.mint
        }
    }

    MouseArea {
        id: mouse

        property bool dragging: false
        property bool moved: false
        property real pressX: 0
        property real pressY: 0

        anchors.fill: parent
        hoverEnabled: true
        cursorShape: dragging ? Qt.ClosedHandCursor : Qt.PointingHandCursor
        preventStealing: true

        onEntered: root.hovered()
        onPressed: mouseEvent => {
            moved = false;
            pressX = mouseEvent.x;
            pressY = mouseEvent.y;
        }
        onPositionChanged: mouseEvent => {
            if (!pressed)
                return;
            const p = mapToItem(null, mouseEvent.x, mouseEvent.y);
            if (!dragging && Math.abs(mouseEvent.x - pressX) + Math.abs(mouseEvent.y - pressY) > 10) {
                dragging = true;
                moved = true;
                root.dragStarted(p.x, p.y);
            } else if (dragging) {
                root.dragMoved(p.x, p.y);
            }
        }
        onReleased: {
            if (dragging) {
                dragging = false;
                root.dragFinished(true);
            }
        }
        onCanceled: {
            if (dragging) {
                dragging = false;
                root.dragFinished(false);
            }
        }
        onClicked: {
            if (!moved)
                root.activated();
        }
    }
    DropArea {
        id: drop
        anchors.fill: parent
        enabled: root.canSwap
        keys: ["kazeni-window"]
        onDropped: event => {
            if (root.canSwap && event.source && event.source.address) {
                root.swapRequested(event.source.address);
                event.accept();
            }
        }
    }

    KButton {
        anchors.top: parent.top
        anchors.right: parent.right
        anchors.margins: 4
        width: 25
        height: 24
        text: "×"
        visible: root.selected && !mouse.dragging
        activeFocusOnTab: false
        Accessible.name: "Close " + (root.win.title || root.appName || "window")
        onClicked: root.closeRequested()
    }

}
