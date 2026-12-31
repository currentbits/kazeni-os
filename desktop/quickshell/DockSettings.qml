pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Io
import "DockLogic.js" as Logic

Singleton {
    id: root

    readonly property bool enabled: Host.ownerDesktop && adapter.enabled
    readonly property string position: ["Left", "Bottom", "Right"].includes(adapter.position) ? adapter.position : "Bottom"
    readonly property int size: [36, 44, 54].includes(adapter.size) ? adapter.size : 44
    readonly property bool autoHide: adapter.autoHide
    readonly property var pinned: Logic.pins(adapter.pinned)

    function setEnabled(value) {
        if (Host.ownerDesktop)
            adapter.enabled = value;
    }

    function setPosition(value) {
        if (enabled && ["Left", "Bottom", "Right"].includes(value))
            adapter.position = value;
    }

    function setSize(value) {
        if (enabled && [36, 44, 54].includes(value))
            adapter.size = value;
    }

    function setAutoHide(value) {
        if (enabled)
            adapter.autoHide = value;
    }

    function togglePin(id) {
        if (!enabled || !id)
            return;
        adapter.pinned = pinned.includes(id) ? pinned.filter(value => value !== id) : Logic.pins([...pinned, id]);
    }

    function reorder(source, target) {
        if (!enabled)
            return;
        const updated = Logic.reorder(pinned, source, target);
        if (updated !== pinned)
            adapter.pinned = updated;
    }

    FileView {
        path: Host.ownerDesktop ? Settings.stateDir + "/dock.json" : ""
        blockLoading: true
        blockWrites: true
        printErrors: false
        onLoadFailed: code => {
            if (code !== FileViewError.FileNotFound)
                console.warn("Could not read dock preferences", code);
        }
        onSaveFailed: code => console.warn("Could not save dock preferences", code)
        watchChanges: true
        onFileChanged: reload()
        onAdapterUpdated: {
            if (Host.ownerDesktop)
                writeAdapter();
        }

        JsonAdapter {
            id: adapter
            property bool enabled: false
            property string position: "Bottom"
            property int size: 44
            property bool autoHide: false
            property var pinned: ["foot", "thunar"]
        }
    }
}
