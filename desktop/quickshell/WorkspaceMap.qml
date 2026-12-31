pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Hyprland
import "workspaceSlots.js" as Slots

Singleton {
    id: root

    // Reconcile from a single snapshot. Omit special workspaces, including
    // the drop-down terminal and agent console. Never put titles in the map.
    readonly property var outputs: Hyprland.monitors.values.map(m => m.name)
    readonly property bool multiple: outputs.length > 1
    readonly property var live: Hyprland.workspaces.values.map(ws => ({
        id: ws.id, monitor: ws.monitor ? ws.monitor.name : ""
    })).filter(ws => Slots.valid(ws.id))
    property var rows: []
    onOutputsChanged: Qt.callLater(update)
    onLiveChanged: Qt.callLater(update)
    Component.onCompleted: update()

    function update() {
        // With one output real IDs remain the user's shortcut numbers.
        const initial = outputs.length ? [{name: outputs[0], ids: Array.from({length: 10}, (_, i) => i + 1)}] : [];
        rows = multiple ? Slots.assign(rows.length ? rows : initial, outputs, live) : initial;
    }

    function idsFor(name) {
        const row = rows.find(r => r.name === name);
        return row ? row.ids : [];
    }

    function ordered(ids) {
        return Slots.ordered(ids, WorkspacePreferences.record.order);
    }

    function nameFor(id) {
        return WorkspacePreferences.record.details[id]?.name || "";
    }

    function target(number) {
        const monitor = Hyprland.focusedMonitor;
        if (!multiple)
            return number;
        return monitor ? idsFor(monitor.name)[number - 1] : 0;
    }

    function activate(monitor, id, move) {
        if (!monitor || !Slots.valid(id) || !Number.isInteger(monitor.id) || monitor.id < 0)
            return;
        // The compositor checks ownership again at dispatch time.
        Hyprland.dispatch(`kazeni_workspace(${monitor.id}, ${id}, ${move ? "true" : "false"})`);
    }

    function stepBy(step) {
        const monitor = Hyprland.focusedMonitor;
        if (!multiple || !monitor || !monitor.activeWorkspace)
            return;
        const ids = ordered(idsFor(monitor.name));
        const here = ids.indexOf(monitor.activeWorkspace.id);
        if (here >= 0)
            activate(monitor, ids[here + step], false);
    }

    function byNumber(number, move) {
        activate(Hyprland.focusedMonitor, target(number), move);
    }
}
