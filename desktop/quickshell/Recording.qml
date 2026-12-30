pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Io

Singleton {
    id: root

    property bool available: false
    property real started: 0
    property real seconds: 0
    readonly property bool active: started > 0
    readonly property string elapsed: Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0")

    function record(mode, audio) {
        Kazeni.run(["kazeni-record", mode, "--audio", audio]);
    }

    function stop() {
        Kazeni.run(["kazeni-record", "stop"]);
    }

    Process {
        running: !Host.agentGuest
        command: ["/bin/sh", "-c",
            "[ -f /etc/kazeni-installed ] && [ ! -e /run/archiso ] && command -v kazeni-record >/dev/null"]
        onExited: code => root.available = code === 0
    }

    Process {
        id: state
        command: ["kazeni-record", "status"]
        stdout: StdioCollector {
            onStreamFinished: {
                root.started = Number(text.trim()) || 0;
                root.seconds = root.active ? Math.max(0, Math.floor(Date.now() / 1000 - root.started)) : 0;
            }
        }
    }

    FileView {
        id: recordFile
        property string lastState: ""
        path: root.available ? Quickshell.env("XDG_RUNTIME_DIR") + "/kazeni-record.json" : ""
        preload: root.available
        printErrors: false
        watchChanges: true
        onFileChanged: reload()
        onLoaded: {
            const contents = text();
            if (lastState !== contents) {
                lastState = contents;
                state.running = true;
            }
        }
        onLoadFailed: {
            lastState = "";
            root.started = 0;
        }
    }

    Timer {
        interval: 1000
        repeat: true
        running: root.available
        onTriggered: {
            // Recover from a missed runtime-file event without launching a process when idle.
            recordFile.reload();
            if (root.active) {
                root.seconds = Math.max(0, Math.floor(Date.now() / 1000 - root.started));
                if (root.seconds % 10 === 0)
                    state.running = true;
            }
        }
    }
}
