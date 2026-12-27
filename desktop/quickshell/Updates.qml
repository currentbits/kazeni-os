pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Io

// Whether a new release of Kazeni is ready to install. The shell never looks for one itself. It reads what the
// daily check of this user found, so it does nothing in the live image and in agent guests.
Singleton {
    id: root

    property bool ready: false
    property bool urgent: false
    property string version: ""
    // For screen readers, and wherever the mark needs words.
    readonly property string label: (urgent ? "Urgent update ready" : "Update ready") + ", Kazeni " + version

    // Set only on an installed system, after the directory exists, because a watcher needs one.
    property string checkFile: ""

    function open() {
        Kazeni.run(["kazeni-settings", "Updates & recovery"]);
    }

    function read(text) {
        let found = null;
        try {
            const status = JSON.parse(text);
            // The switch in System settings turns the daily check and this mark off together.
            found = status.wanted === false ? null : status.ready;
        } catch (e) {
            // The status is unknown, so say nothing. The Updates page explains it.
        }
        const known = found !== null && typeof found === "object" && /^[0-9.]{1,20}-[0-9]{1,4}$/.test(found.version);
        root.version = known ? found.version.replace(/-.*/, "") : "";
        root.urgent = known && found.urgent === true;
        root.ready = known;
    }

    function refresh() {
        // A second change during a run is read by one more run.
        if (status.running)
            status.again = true;
        else
            status.running = true;
    }

    Process {
        running: true
        command: ["/bin/sh", "-c",
            "[ -f /etc/kazeni-installed ] && [ ! -e /run/archiso ] && [ ! -e /dev/kazeni-task ] && "
            + "[ ! -e /dev/virtio-ports/org.kazeni.agent ] && mkdir -p -- \"$1\"", "sh", Settings.stateDir]
        onExited: exitCode => {
            if (exitCode === 0)
                root.checkFile = Settings.stateDir + "/update-check.json";
        }
    }

    FileView {
        path: root.checkFile
        printErrors: false
        watchChanges: true
        onFileChanged: reload()
        onLoaded: root.refresh()
        onLoadFailed: root.ready = false
    }

    Connections {
        target: UserSettings
        function onChanged() {
            if (root.checkFile)
                root.refresh();
        }
    }

    // The updater writes this after an update, and removes it with the source.
    FileView {
        path: root.checkFile ? "/var/lib/kazeni/release.json" : ""
        printErrors: false
        watchChanges: true
        onFileChanged: root.refresh()
    }

    Process {
        id: status
        property bool again: false
        command: ["/usr/local/bin/kazeni-update", "status", "--json"]
        stdout: StdioCollector {
            onStreamFinished: root.read(text)
        }
        onExited: {
            if (again) {
                again = false;
                running = true;
            }
        }
    }
}
