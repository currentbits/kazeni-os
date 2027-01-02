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

    readonly property OverviewModel model: OverviewModel {
        onWorkspacesChanged: {
            if (!workspaces.some(ws => ws.id === root.selectedWs))
                root.selectFocusedWorkspace();
        }
    }

    property int selectedWs: 1
    property string selectedAddress: ""
    property string arrivingAddress: ""

    readonly property var current: {
        const list = model.workspaces;
        for (let i = 0; i < list.length; i++)
            if (list[i].id === selectedWs)
                return list[i];
        return { id: selectedWs, name: String(selectedWs), monitor: "", box: null, count: 0, layout: "dwindle" };
    }
    readonly property var stageWindows: model.windows.filter(w => w.workspace === selectedWs)
    readonly property var stageRects: model.layout(stageWindows, current.box, stageArea.width,
        stageArea.height, 72, current.layout === "scrolling")
    readonly property string stageAddresses: stageWindows.map(w => w.address).join(",")
    readonly property var workspaceGroup: model.workspaces.filter(ws => ws.monitor === current.monitor).map(ws => ws.id)
    readonly property int workspaceIndex: workspaceGroup.indexOf(selectedWs)
    readonly property var layouts: ["dwindle", "scrolling", "floating"]
    readonly property int selectedIndex: {
        for (let i = 0; i < stageWindows.length; i++)
            if (stageWindows[i].address === selectedAddress)
                return i;
        return -1;
    }
    readonly property string wallpaper: Settings.asset(Theme.wallpaperChoice === "Theme" ? Theme.wallpaper : Theme.wallpaperOf(Theme.wallpaperChoice))

    Component.onCompleted: {
        selectFocusedWorkspace();
        forceActiveFocus();
    }

    // Keep a valid window selected as windows open and close.
    onStageWindowsChanged: {
        if (arrivingAddress && stageWindows.some(w => w.address === arrivingAddress)) {
            selectedAddress = arrivingAddress;
            arrivingAddress = "";
        } else if (selectedIndex < 0) {
            selectedAddress = preferredAddress(stageWindows, false);
        }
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
        arrivingAddress = "";
        selectedWs = id;
        selectedAddress = preferredAddress(windowsOf(id), last);
    }

    function selectFocusedWorkspace() {
        const ws = model.workspaces.find(ws => ws.id === model.focusedWorkspace);
        selectWorkspace(ws ? ws.id : 1, false);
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

    function moveTo(address, id) {
        if (id === selectedWs || !model.moveWindow(address, id))
            return;
        arrivingAddress = address;
        selectedWs = id;
    }

    function moveToNeighbour(step) {
        const index = model.workspaces.findIndex(ws => ws.id === selectedWs);
        const ws = model.workspaces[index + step];
        if (ws && index >= 0 && selectedIndex >= 0)
            moveTo(selectedAddress, ws.id);
    }

    function reorderWorkspace(step) {
        if (current.monitor !== "")
            WorkspacePreferences.reorder(workspaceGroup, selectedWs, step);
    }

    function cycleLayout() {
        WorkspacePreferences.setLayout(selectedWs, layouts[(layouts.indexOf(current.layout) + 1) % layouts.length]);
    }

    function swapSelection(direction) {
        if (selectedIndex < 0)
            return;
        const source = stageWindows[selectedIndex];
        const indices = stageWindows.map((_, i) => i)
            .filter(i => i === selectedIndex || model.canSwap(source, stageWindows[i]));
        const target = model.neighbour(indices.map(i => stageRects[i]), indices.indexOf(selectedIndex), direction);
        if (target >= 0)
            model.swapWindows(source.address, stageWindows[indices[target]].address);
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

    // Tab follows the strip, with windows in reading order within each workspace.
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
        arrivingAddress = "";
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
        const shift = event.modifiers & Qt.ShiftModifier;
        const k = event.key;
        if (k === Qt.Key_Escape) {
            if (ghost.dragging)
                ghost.cancel();
            else
                Kazeni.close();
        } else if (k === Qt.Key_F2 && WorkspacePreferences.writable) {
            workspaceTools.beginRename();
        } else if (k === Qt.Key_F3 && WorkspacePreferences.writable && !event.isAutoRepeat) {
            cycleLayout();
        } else if (k === Qt.Key_Delete && !event.isAutoRepeat) {
            model.closeWindow(selectedAddress);
        } else if (ctrl && shift && (k === Qt.Key_Left || k === Qt.Key_Right)) {
            reorderWorkspace(k === Qt.Key_Left ? -1 : 1);
        } else if (shift && (k === Qt.Key_PageUp || k === Qt.Key_PageDown)) {
            moveToNeighbour(k === Qt.Key_PageUp ? -1 : 1);
        } else if (shift && k >= Qt.Key_Left && k <= Qt.Key_Down) {
            swapSelection(["left", "up", "right", "down"][k - Qt.Key_Left]);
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
            goToWorkspace(WorkspaceMap.target(k - Qt.Key_0));
        } else if (k === Qt.Key_0) {
            goToWorkspace(WorkspaceMap.target(10));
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
                text: "Arrows select · Shift+arrows swap · Shift+PgUp/PgDn move · Del close window · Esc exit"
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
            height: 128 + (root.model.multipleMonitors ? 22 : 0)
            contentWidth: cards.width
            contentHeight: height
            flickableDirection: Flickable.HorizontalFlick
            boundsBehavior: Flickable.StopAtBounds
            clip: true

            readonly property string cardOrder: JSON.stringify(root.model.workspaces.map(ws => [ws.id, ws.monitor]))

            onCardOrderChanged: Qt.callLater(revealSelection)
            onWidthChanged: Qt.callLater(revealSelection)
            Component.onCompleted: Qt.callLater(revealSelection)

            function revealSelection() {
                const index = root.model.workspaces.findIndex(ws => ws.id === root.selectedWs);
                const item = workspaceCards.itemAt(index);
                if (!item)
                    return;
                cards.forceLayout();
                contentX = Math.max(0, Math.min(contentWidth - width, cards.x + item.x + (item.width - width) / 2));
            }

            Connections {
                target: root
                function onSelectedWsChanged() {
                    Qt.callLater(strip.revealSelection);
                }
            }

            Row {
                id: cards
                x: Math.max(0, (strip.width - width) / 2)
                spacing: 12

                Repeater {
                    id: workspaceCards
                    model: root.model.workspaces

                    delegate: Item {
                        id: slot
                        required property int index
                        required property var modelData
                        readonly property bool groupStart: root.model.multipleMonitors
                            && (index === 0 || root.model.workspaces[index - 1]?.monitor !== modelData.monitor)
                        readonly property int groupGap: groupStart && index > 0 ? 16 : 0

                        width: workspace.implicitWidth + groupGap
                        height: strip.height

                        KText {
                            x: slot.groupGap
                            width: workspace.width
                            visible: slot.groupStart
                            text: slot.modelData.monitor || "Unknown display"
                            textFormat: Text.PlainText
                            color: Theme.muted
                            font.pixelSize: 11
                            font.weight: Font.Medium
                        }

                        OverviewWorkspace {
                            id: workspace
                            anchors.bottom: parent.bottom
                            x: slot.groupGap
                            ws: slot.modelData
                            windows: root.windowsOf(ws.id)
                            overview: root.model
                            selected: ws.id === root.selectedWs
                            current: root.model.multipleMonitors ? ws.active : ws.id === root.model.focusedWorkspace
                            onPicked: root.selectWorkspace(ws.id, false)
                            onOpened: root.goToWorkspace(ws.id)
                            onWindowDropped: address => root.moveTo(address, ws.id)
                        }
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

            Column {
                id: stageHeader
                anchors.top: parent.top
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.margins: 16
                spacing: 6

                Item {
                    width: parent.width
                    height: 32

                    KText {
                        anchors.left: parent.left
                        anchors.right: goButton.left
                        anchors.rightMargin: 8
                        anchors.verticalCenter: parent.verticalCenter
                        text: "Workspace " + root.current.name +
                              (root.model.multipleMonitors ? " · " + (root.current.monitor || "Unknown display") : "")
                        textFormat: Text.PlainText
                        font.pixelSize: 15
                        font.weight: Font.Bold
                    }

                    KButton {
                        id: goButton
                        anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter
                        text: root.current.id === root.model.focusedWorkspace ? "Stay here" : "Go to workspace"
                        iconName: "desktop"
                        activeFocusOnTab: false
                        onClicked: root.goToWorkspace(root.selectedWs)
                    }
                }

                OverviewWorkspaceTools {
                    id: workspaceTools
                    width: parent.width
                    workspaceId: root.selectedWs
                    layout: root.current.layout
                    canReorderEarlier: root.current.monitor !== "" && root.workspaceIndex > 0
                    canReorderLater: root.current.monitor !== "" && root.workspaceIndex >= 0
                                     && root.workspaceIndex + 1 < root.workspaceGroup.length
                    onCycleLayout: root.cycleLayout()
                    onReorder: step => root.reorderWorkspace(step)
                    onEditingDone: root.forceActiveFocus()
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
                    model: root.stageAddresses ? root.stageAddresses.split(",") : []

                    delegate: OverviewWindow {
                        required property string modelData
                        required property int index
                        readonly property var entry: root.stageWindows[index] || {}
                        readonly property var r: root.stageRects[index] || { x: 0, y: 0, w: 0, h: 0 }

                        win: entry
                        appName: root.model.appName(entry.appId || "")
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
                            root.selectedAddress = modelData
                        onActivated: {
                            root.selectedAddress = modelData;
                            root.activate();
                        }
                        onCloseRequested: root.model.closeWindow(modelData)
                        onSwapRequested: address => root.model.swapWindows(address, modelData)
                        canSwap: ghost.dragging && root.model.canSwap(ghost.win, entry)
                        onDragStarted: (px, py) => ghost.begin(entry, px, py)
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
