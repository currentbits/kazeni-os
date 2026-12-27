pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Io

// Hyprland reads the choices of System settings from ~/.config/kazeni/settings.json, but it
// does not watch that file. A change, also one made by hand in a text editor, applies at once
// because this reloads Hyprland. Agent guests do not use the file.
Singleton {
    id: root

    readonly property string base: Quickshell.env("XDG_CONFIG_HOME") || ""
    // As in the base directory specification, a relative value does not count.
    readonly property string folder: (base.startsWith("/") ? base : Quickshell.env("HOME") + "/.config") + "/kazeni"
    readonly property string file: folder + "/settings.json"
    property string watched: ""
    signal changed

    // FileView notices a new file only in a folder that existed when the watch began. Before the
    // first change the folder may be missing, so make it first and watch afterwards.
    Process {
        running: !Host.agentGuest
        command: ["mkdir", "-p", "-m", "700", "--", root.folder]
        onExited: resolve.running = true
    }

    // A settings file that is a link is watched where it really is, in the folder where System
    // settings replaces it. A link that points elsewhere later is found again within 5 seconds.
    Process {
        id: resolve
        command: ["realpath", "-m", "--", root.file]
        stdout: StdioCollector {
            onStreamFinished: {
                const found = text.trim() || root.file;
                if (root.watched !== "" && found !== root.watched)
                    reload.restart();
                root.watched = found;
            }
        }
        onExited: (code, status) => {
            if (code !== 0)
                root.watched = root.file;
        }
    }

    FileView {
        path: root.watched
        watchChanges: true
        printErrors: false
        onFileChanged: reload.restart()
    }

    Timer {
        interval: 5000
        repeat: true
        running: root.watched !== ""
        onTriggered: resolve.running = true
    }

    // An editor may write a file in several steps. Reload once, when it is quiet.
    Timer {
        id: reload
        interval: 400
        onTriggered: {
            Quickshell.execDetached(["hyprctl", "reload"]);
            root.changed();
        }
    }
}
