pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Io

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
    property alias nightLight: adapter.nightLight
    property alias nightSchedule: adapter.nightSchedule
    property alias clipboardImages: adapter.clipboardImages
    property alias clearOnLock: adapter.clearOnLock
    // The day or night that the schedule has already applied.
    property alias nightPeriod: adapter.nightPeriod

    function asset(name) {
        return "file://" + assets + "/" + name;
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
        onAdapterUpdated: writeAdapter()

        JsonAdapter {
            id: adapter
            property string wallpaper: "Theme"
            property string theme: "Wind"
            property bool showKitsu: true
            property bool reduceMotion: false
            property bool nightLight: false
            property bool nightSchedule: false
            property bool clipboardImages: false
            property bool clearOnLock: true
            property string nightPeriod: ""
        }
    }
}
