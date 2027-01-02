pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Io
import "desktopProfile.js" as Profile

// Persistent user choices. Stored as JSON in $XDG_STATE_HOME/kazeni/shell.json
// (default ~/.local/state/kazeni/shell.json). Missing file means defaults.
Singleton {
    id: root

    // Asset directory. Override with KAZENI_ASSETS for development runs.
    readonly property string assets: Quickshell.env("KAZENI_ASSETS") || "/usr/share/kazeni/assets"
    readonly property string stateDir: (Quickshell.env("XDG_STATE_HOME") || (Quickshell.env("HOME") + "/.local/state")) + "/kazeni"
    readonly property string file: stateDir + "/shell.json"

    property alias wallpaper: adapter.wallpaper
    property alias theme: adapter.theme
    property alias showKitsu: adapter.showKitsu
    property alias reduceMotion: adapter.reduceMotion
    readonly property var palette: adapter.palette
    readonly property var bar: adapter.bar
    readonly property var profileUndo: adapter.profileUndo
    // The preview belongs to this shell instance and never enters the adapter.
    property var appearancePreview: null
    property alias nightLight: adapter.nightLight
    property alias nightSchedule: adapter.nightSchedule
    property alias clipboardImages: adapter.clipboardImages
    property alias clearOnLock: adapter.clearOnLock
    // The day or night that the schedule has already applied.
    property alias nightPeriod: adapter.nightPeriod

    property bool batchingAppearance: false
    property bool appearanceWriteFailed: false
    property bool profileFileReadable: false

    function asset(name) {
        return "file://" + assets + "/" + name;
    }

    function checkProfileFile(text, missing) {
        let record = null;
        try {
            record = JSON.parse(text);
        } catch (_) {}
        const valid = record !== null && typeof record === "object" && !Array.isArray(record);
        profileFileReadable = missing || valid;

        // JsonAdapter leaves an existing property alone when its key disappears.
        const wasBatching = batchingAppearance;
        batchingAppearance = true;
        if (!valid || !Object.prototype.hasOwnProperty.call(record, "palette"))
            adapter.palette = null;
        // JsonAdapter can restore nested bar arrays as Qt sequences. Use the
        // parsed JSON so undo validation sees the same arrays as at import.
        adapter.profileUndo = valid && Object.prototype.hasOwnProperty.call(record, "profileUndo")
            ? record.profileUndo : null;
        const bar = valid && Profile.validBar(record.bar) ? record.bar : Profile.defaultBar();
        if (!Profile.sameBar(adapter.bar, bar))
            adapter.bar = bar;
        batchingAppearance = wasBatching;
    }

    function reloadPreferences() {
        store.reload();
        store.waitForJob();
        return profileFileReadable;
    }

    function saveAppearance(changes) {
        const keys = Object.keys(changes);
        if (keys.every(key => adapter[key] === changes[key]))
            return true;

        const previous = {};
        batchingAppearance = true;
        try {
            for (const key of keys) {
                previous[key] = adapter[key];
                adapter[key] = changes[key];
            }
            appearanceWriteFailed = false;
            store.writeAdapter();
            // FileView 0.3.2 can signal success when an atomic commit fails.
            if (!appearanceWriteFailed) {
                readback.reload();
                if (readback.text() === store.text())
                    return true;
            }
            for (const key of keys)
                adapter[key] = previous[key];
            reloadPreferences();
            return false;
        } finally {
            batchingAppearance = false;
        }
    }

    // FileView writes atomically but does not promise to create parent directories.
    Component.onCompleted: Quickshell.execDetached(["mkdir", "-p", root.stateDir])

    FileView {
        id: store
        path: root.file
        blockLoading: true
        // Commit the small preference record before a caller can sign out.
        blockWrites: true
        watchChanges: true
        onFileChanged: reload()
        onLoaded: root.checkProfileFile(text(), false)
        onLoadFailed: code => root.checkProfileFile("", code === FileViewError.FileNotFound)
        onAdapterUpdated: {
            if (!root.batchingAppearance)
                writeAdapter();
        }
        onSaveFailed: root.appearanceWriteFailed = true

        JsonAdapter {
            id: adapter
            property string wallpaper: "Theme"
            property string theme: "Wind"
            property bool showKitsu: true
            property bool reduceMotion: false
            property var palette: null
            property var bar: Profile.defaultBar()
            property var profileUndo: null
            property bool nightLight: false
            property bool nightSchedule: false
            property bool clipboardImages: false
            property bool clearOnLock: true
            property string nightPeriod: ""
        }
    }

    FileView {
        id: readback
        path: root.file
        preload: false
        blockAllReads: true
        printErrors: false
    }
}
