pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Hyprland
import Quickshell.Io
import "workspaceSlots.js" as Slots

Singleton {
    id: root

    readonly property string base: Quickshell.env("XDG_STATE_HOME") || ""
    readonly property string home: Quickshell.env("HOME") || ""
    readonly property string directory: base.startsWith("/") ? base : home + "/.local/state"
    readonly property bool writable: !Host.agentGuest && ready
    property bool ready: false
    property string error: ""
    property var record: ({ details: {}, order: [] })
    property var pending: null
    property int pendingId: 0

    function edit(id, field, value) {
        if (!writable || !Slots.valid(id))
            return false;
        error = "";
        const previous = record.details[id] || {};
        if (previous[field] === value || (!previous[field] && value === ""))
            return true;
        const details = Object.assign({}, record.details);
        details[id] = Object.assign({}, previous);
        if (value === "")
            delete details[id][field];
        else
            details[id][field] = value;
        if (!Object.keys(details[id]).length)
            delete details[id];
        if (Object.keys(details).length > 256) {
            error = "Workspace preferences are full.";
            return false;
        }
        return save({ details: details, order: record.order }, id);
    }

    function rename(id, name) {
        const cleaned = Slots.workspaceName(name.trim());
        if (cleaned === null) {
            error = "Enter a workspace name without control characters.";
            return false;
        }
        return edit(id, "name", cleaned);
    }

    function setLayout(id, layout) {
        if (Slots.validLayout(layout))
            edit(id, "layout", layout);
    }

    function reorder(ids, id, step) {
        if (!writable)
            return;
        const order = Slots.reorder(record.order, ids, id, step);
        if (order)
            save({ details: record.details, order: order }, 0);
    }

    function save(value, id) {
        error = "";
        pending = value;
        pendingId = id;
        store.setText(JSON.stringify(value) + "\n");
        if (pending) {
            // FileView may skip a write when its cached text already matches.
            pending = null;
            error = "Could not save workspace preferences.";
        }
        return error === "";
    }

    FileView {
        id: store
        path: Host.agentGuest || !root.home ? "" : root.directory + "/kazeni/workspaces.json"
        preload: path !== ""
        blockWrites: true
        blockAllReads: true
        printErrors: false
        onLoaded: {
            if (root.ready || path === "")
                return;
            try {
                root.record = Slots.workspacePreferences(JSON.parse(text()));
                root.ready = true;
            } catch (_) {
                root.error = "Could not read workspace preferences.";
            }
        }
        onLoadFailed: code => {
            if (path === "")
                return;
            if (code === FileViewError.FileNotFound)
                root.ready = true;
            else
                root.error = "Could not read workspace preferences.";
        }
        onSaved: {
            if (!root.pending)
                return;
            root.record = root.pending;
            root.pending = null;
            // Only a validated number crosses IPC. Hyprland reads the saved record.
            if (Slots.valid(root.pendingId))
                Hyprland.dispatch(`kazeni_workspace_preferences(${root.pendingId})`);
        }
        onSaveFailed: {
            root.pending = null;
            // A failed write may leave attempted text in FileView's cache.
            reload();
            text();
            root.error = "Could not save workspace preferences.";
        }
    }
}
