import QtQuick

// Full-screen workspace and window overview (Super+Tab).
//
// The strip shows every workspace as a miniature of its real layout; the
// stage below composes the selected workspace's windows at their actual
// positions with application icons and titles. Window contents are never
// captured. Data comes live from Hyprland IPC through OverviewModel.
//
// Keyboard: arrows move between windows (Left/Right continue onto the
// neighbouring workspace), Tab/Shift+Tab cycle every window, PgUp/PgDn or
// Ctrl+arrows change workspace, Home/End jump to the first or last window,
// 1–9 and 0 switch straight to a workspace, Enter or Space activates and
// Esc closes. Mouse: click a window to focus it, click a workspace to
// preview it and click again (or double-click) to switch, scroll over the
// stage to change workspace and drag a window onto a workspace to move it.
FocusScope {
    id: root

    focus: true

    readonly property OverviewModel model: OverviewModel {}

    property int selectedWs: 1
    property string selectedAddress: ""

    readonly property var current: {
        const list = model.workspaces;
        for (let i = 0; i < list.length; i++)
            if (list[i].id === selectedWs)
                return list[i];
        return { id: selectedWs, name: String(selectedWs), monitor: "", box: null, count: 0 };
    }
    readonly property var stageWindows: model.windows.filter(w => w.workspace === selectedWs)
    readonly property var stageRects: model.layout(stageWindows, current.box, stageArea.width, stageArea.height, 72)
    readonly property int selectedIndex: {
        for (let i = 0; i < stageWindows.length; i++)
            if (stageWindows[i].address === selectedAddress)
                return i;
        return -1;
    }
    readonly property string wallpaper: Settings.asset(Settings.wallpaper === "Theme" ? Theme.wallpaper : Theme.wallpaperOf(Settings.wallpaper))

    Component.onCompleted: {
        selectedWs = model.focusedWorkspace;
        selectedAddress = model.focusedAddress;
        forceActiveFocus();
    }

    // Keep a valid window selected as windows open and close.
    onStageWindowsChanged: {
        if (selectedIndex < 0 && stageWindows.length > 0)
            selectedAddress = preferredAddress(stageWindows, false);
    }

    function windowsOf(id) {
        return model.windows.filter(w => w.workspace === id);
    }

    function rawRects(wins) {
        return wins.map((w, i) => w.placed ? { x: w.x, y: w.y, w: w.w, h: w.h } : { x: 100000 + i, y: 100000, w: 1, h: 1 });
    }

    function preferredAddress(wins, last) {
        if (wins.length === 0)
            return "";
        for (let i = 0; i < wins.length; i++)
            if (wins[i].focused)
                return wins[i].address;
        const order = model.readingOrder(rawRects(wins));
        return wins[last ? order[order.length - 1] : order[0]].address;
    }

    function selectWorkspace(id, last) {
        selectedWs = id;
        selectedAddress = preferredAddress(windowsOf(id), last);
    }

    function stepWorkspace(step, last) {
        const list = model.workspaces;
        let i = list.findIndex(w => w.id === selectedWs);
        if (i < 0)
            i = 0;
        const next = i + step;
        if (next < 0 || next >= list.length)
            return false;
        selectWorkspace(list[next].id, last);
        return true;
    }

    function moveSelection(direction) {
        if (stageWindows.length === 0 || selectedIndex < 0) {
            if (direction === "left")
                stepWorkspace(-1, true);
            else if (direction === "right")
                stepWorkspace(1, false);
            return;
        }
        const n = model.neighbour(stageRects, selectedIndex, direction);
        if (n >= 0)
            selectedAddress = stageWindows[n].address;
        else if (direction === "left")
            stepWorkspace(-1, true);
        else if (direction === "right")
            stepWorkspace(1, false);
    }

    // Tab order: workspaces by id, windows in reading order within each.
    function cycle(step) {
        const order = [];
        model.workspaces.forEach(ws => {
            const wins = windowsOf(ws.id);
            model.readingOrder(rawRects(wins)).forEach(i => order.push(wins[i]));
        });
        if (order.length === 0)
            return;
        let i = order.findIndex(w => w.address === selectedAddress);
        i = i < 0 ? (step > 0 ? 0 : order.length - 1) : (i + step + order.length) % order.length;
        selectedWs = order[i].workspace;
        selectedAddress = order[i].address;
    }

    function jumpEnd(last) {
        if (stageWindows.length === 0)
            return;
        const order = model.readingOrder(stageRects);
        selectedAddress = stageWindows[last ? order[order.length - 1] : order[0]].address;
    }

    function activate() {
        if (selectedIndex >= 0)
            model.focusWindow(stageWindows[selectedIndex].address);
        else
            model.switchWorkspace(selectedWs);
        Kazeni.close();
    }

    function goToWorkspace(id) {
        model.switchWorkspace(id);
        Kazeni.close();
    }

    Keys.onPressed: event => {
        const ctrl = event.modifiers & Qt.ControlModifier;
        const k = event.key;
        if (k === Qt.Key_Escape) {
            if (ghost.dragging)
                ghost.cancel();
            else
                Kazeni.close();
        } else if (k === Qt.Key_Left) {
            ctrl ? stepWorkspace(-1, false) : moveSelection("left");
        } else if (k === Qt.Key_Right) {
            ctrl ? stepWorkspace(1, false) : moveSelection("right");
        } else if (k === Qt.Key_Up) {
            moveSelection("up");
        } else if (k === Qt.Key_Down) {
            moveSelection("down");
        } else if (k === Qt.Key_PageUp) {
            stepWorkspace(-1, false);
        } else if (k === Qt.Key_PageDown) {
            stepWorkspace(1, false);
        } else if (k === Qt.Key_Tab) {
            cycle(1);
        } else if (k === Qt.Key_Backtab) {
            cycle(-1);
        } else if (k === Qt.Key_Home) {
            jumpEnd(false);
        } else if (k === Qt.Key_End) {
            jumpEnd(true);
        } else if (k === Qt.Key_Return || k === Qt.Key_Enter || k === Qt.Key_Space) {
            activate();
        } else if (k >= Qt.Key_1 && k <= Qt.Key_9) {
            goToWorkspace(k - Qt.Key_0);
        } else if (k === Qt.Key_0) {
            goToWorkspace(10);
        } else {
            return;
        }
        event.accepted = true;
    }

    // Backdrop: deepen the popup dim and close on a click outside content.
    Rectangle {
        anchors.fill: parent
        gradient: Gradient {
            GradientStop {
                position: 0
                color: Theme.base
            }
            GradientStop {
                position: 1
                color: Qt.rgba(Theme.base.r * 0.6, Theme.base.g * 0.6, Theme.base.b * 0.6, 1)
            }
        }
    }

    MouseArea {
        anchors.fill: parent
        onClicked: Kazeni.close()
    }

    // Fallback outside Hyprland: say so instead of showing an empty board.
    Rectangle {
        visible: !root.model.available
        anchors.centerIn: parent
        width: Math.min(440, parent.width - 32)
        height: fallback.implicitHeight + 40
        radius: Theme.panelRadius
        color: Theme.surface
        border.width: 1
        border.color: Theme.edge

        MouseArea {
            anchors.fill: parent
        }

        Column {
            id: fallback
            anchors.centerIn: parent
            width: parent.width - 40
            spacing: 10

            Icon {
                anchors.horizontalCenter: parent.horizontalCenter
                name: "desktop"
                size: 28
                color: Theme.accent
            }
            KText {
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                text: "Overview needs a Hyprland session"
                font.pixelSize: 16
                font.weight: Font.Bold
            }
            KText {
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.WordWrap
                elide: Text.ElideNone
                text: "Window and workspace information comes from Hyprland. Press Esc to close."
                color: Theme.muted
                font.weight: Font.Medium
            }
        }
    }

    Column {
        id: content
        visible: root.model.available
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        anchors.topMargin: Math.max(16, parent.height * 0.04)
        anchors.bottomMargin: Math.max(16, parent.height * 0.04)
        width: Math.min(parent.width - 32, 1360)
        spacing: 16

        // Header.
        Item {
            width: parent.width
            height: 36

            MouseArea {
                anchors.fill: parent
            }

            Row {
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                spacing: 10

                Icon {
                    anchors.verticalCenter: parent.verticalCenter
                    name: "app"
                    size: 18
                    color: Theme.accent
                }
                KText {
                    anchors.verticalCenter: parent.verticalCenter
                    text: "Overview"
                    font.pixelSize: 20
                    font.weight: Font.Bold
                }
                KText {
                    anchors.verticalCenter: parent.verticalCenter
                    text: {
                        const n = root.model.windows.length;
                        const used = root.model.workspaces.filter(w => w.count > 0).length;
                        return n === 0 ? "No open windows" : n + (n === 1 ? " window" : " windows") + " on " + used + (used === 1 ? " workspace" : " workspaces");
                    }
                    textFormat: Text.PlainText
                    color: Theme.muted
                    font.weight: Font.Medium
                }
            }

            KText {
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                visible: root.width > 900
                text: "←↑↓→ move · Tab cycle · PgUp/PgDn workspace · 1–9 jump · Enter open · drag to move · Esc close"
                color: Theme.muted
                font.pixelSize: 11
                font.weight: Font.Medium
                opacity: 0.8
            }
        }

        // Workspace strip.
        Flickable {
            id: strip
            width: parent.width
            height: 128
            contentWidth: cards.width
            contentHeight: height
            flickableDirection: Flickable.HorizontalFlick
            boundsBehavior: Flickable.StopAtBounds
            clip: true

            Row {
                id: cards
                x: Math.max(0, (strip.width - width) / 2)
                spacing: 12

                Repeater {
                    model: root.model.workspaces

                    delegate: OverviewWorkspace {
                        required property var modelData
                        ws: modelData
                        windows: root.model.windows.filter(w => w.workspace === modelData.id)
                        overview: root.model
                        selected: modelData.id === root.selectedWs
                        current: modelData.id === root.model.focusedWorkspace
                        onPicked: root.selectWorkspace(modelData.id, false)
                        onOpened: root.goToWorkspace(modelData.id)
                        onWindowDropped: address => {
                            root.model.moveWindow(address, modelData.id);
                            root.selectedWs = modelData.id;
                            root.selectedAddress = address;
                        }
                        onSelectedChanged: if (selected)
                            strip.contentX = Math.max(0, Math.min(strip.contentWidth - strip.width, x - (strip.width - width) / 2))
                    }
                }
            }
        }

        // Stage.
        Rectangle {
            id: stage
            width: parent.width
            // Header, strip and the two column gaps sit above the stage.
            height: Math.max(160, parent.height - 36 - strip.height - 2 * parent.spacing)
            radius: Theme.panelRadius
            color: Theme.surface
            border.width: 1
            border.color: Theme.edge
            clip: true

            MouseArea {
                anchors.fill: parent
                onWheel: wheel => root.stepWorkspace(wheel.angleDelta.y > 0 ? -1 : 1, false)
            }

            Image {
                anchors.fill: parent
                source: root.wallpaper
                sourceSize.width: Math.ceil(Screen.width * Screen.devicePixelRatio)
                fillMode: Image.PreserveAspectCrop
                asynchronous: true
                opacity: status === Image.Ready ? 0.32 : 0
                Behavior on opacity {
                    NumberAnimation {
                        duration: Theme.anim * 2
                    }
                }
            }

            Rectangle {
                anchors.fill: parent
                radius: parent.radius
                gradient: Gradient {
                    GradientStop {
                        position: 0
                        color: Qt.rgba(Theme.base.r, Theme.base.g, Theme.base.b, 0.35)
                    }
                    GradientStop {
                        position: 1
                        color: Qt.rgba(Theme.base.r, Theme.base.g, Theme.base.b, 0.75)
                    }
                }
            }

            Item {
                id: stageHeader
                anchors.top: parent.top
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.margins: 16
                height: 32

                Row {
                    anchors.left: parent.left
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 10

                    KText {
                        anchors.verticalCenter: parent.verticalCenter
                        text: "Workspace " + root.current.name
                        textFormat: Text.PlainText
                        font.pixelSize: 15
                        font.weight: Font.Bold
                    }
                    KText {
                        anchors.verticalCenter: parent.verticalCenter
                        visible: text !== ""
                        text: [root.current.monitor, root.current.id === root.model.focusedWorkspace ? "current" : ""].filter(s => s !== "").join(" · ")
                        textFormat: Text.PlainText
                        color: Theme.muted
                        font.family: Theme.mono
                        font.pixelSize: 11
                    }
                }

                KButton {
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    text: root.current.id === root.model.focusedWorkspace ? "Stay here" : "Go to workspace " + root.current.name
                    iconName: "desktop"
                    activeFocusOnTab: false
                    onClicked: root.goToWorkspace(root.selectedWs)
                }
            }

            Item {
                id: stageArea
                anchors.top: stageHeader.bottom
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                anchors.margins: 24
                anchors.topMargin: 12

                Repeater {
                    model: root.stageWindows

                    delegate: OverviewWindow {
                        required property var modelData
                        required property int index
                        readonly property var r: root.stageRects[index] || { x: 0, y: 0, w: 0, h: 0 }

                        win: modelData
                        appName: root.model.appName(modelData.appId)
                        selected: index === root.selectedIndex
                        x: r.x
                        y: r.y
                        width: r.w
                        height: r.h

                        Behavior on x {
                            NumberAnimation {
                                duration: Theme.anim
                                easing.type: Easing.OutCubic
                            }
                        }
                        Behavior on y {
                            NumberAnimation {
                                duration: Theme.anim
                                easing.type: Easing.OutCubic
                            }
                        }

                        onHovered: if (!ghost.dragging)
                            root.selectedAddress = modelData.address
                        onActivated: {
                            root.selectedAddress = modelData.address;
                            root.activate();
                        }
                        onDragStarted: (px, py) => ghost.begin(modelData, px, py)
                        onDragMoved: (px, py) => ghost.follow(px, py)
                        onDragFinished: dropped => dropped ? ghost.finish() : ghost.cancel()
                    }
                }

                Column {
                    anchors.centerIn: parent
                    visible: root.stageWindows.length === 0
                    spacing: 10

                    Icon {
                        anchors.horizontalCenter: parent.horizontalCenter
                        name: "desktop"
                        size: 34
                        color: Theme.muted
                        opacity: 0.7
                    }
                    KText {
                        anchors.horizontalCenter: parent.horizontalCenter
                        text: "No windows on workspace " + root.current.name
                        textFormat: Text.PlainText
                        font.pixelSize: 15
                    }
                    KText {
                        anchors.horizontalCenter: parent.horizontalCenter
                        text: "Press Enter to switch here, or drag a window onto a workspace above."
                        color: Theme.muted
                        font.weight: Font.Medium
                    }
                }
            }
        }
    }

    // Drag proxy carried between the stage and the workspace strip.
    Rectangle {
        id: ghost

        property bool dragging: false
        property string address: ""
        property var win: null

        function begin(w, px, py) {
            win = w;
            address = w.address;
            dragging = true;
            follow(px, py);
        }
        function follow(px, py) {
            const p = root.mapFromItem(null, px, py);
            x = p.x - width / 2;
            y = p.y - height / 2;
        }
        function finish() {
            if (dragging && Drag.target)
                Drag.drop();
            cancel();
        }
        function cancel() {
            dragging = false;
            win = null;
        }

        visible: dragging
        z: 10000
        width: 200
        height: 52
        radius: Theme.radius + 2
        color: Theme.surface
        border.width: 2
        border.color: Theme.accent
        Drag.active: dragging
        Drag.keys: ["kazeni-window"]
        Drag.hotSpot.x: width / 2
        Drag.hotSpot.y: height / 2

        Row {
            anchors.fill: parent
            anchors.margins: 10
            spacing: 10

            OverviewAppIcon {
                anchors.verticalCenter: parent.verticalCenter
                size: 28
                source: ghost.win ? ghost.win.icon : ""
                label: ghost.win ? ghost.win.appId : ""
            }
            KText {
                anchors.verticalCenter: parent.verticalCenter
                width: parent.width - 38
                text: ghost.win ? (ghost.win.title || ghost.win.appId) : ""
                textFormat: Text.PlainText
                font.pixelSize: 12
            }
        }
    }
}
