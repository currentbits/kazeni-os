pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Io

// The note and any in-flight save outlive the per-screen popup.
Singleton {
    id: root

    property string note: ""
    property bool ready: false
    property string error: ""
    property string operation: ""
    property int revision: 0
    property int savedRevision: 0
    property int writingRevision: 0
    readonly property bool dirty: revision !== savedRevision

    function load() {
        if (!Host.agentGuest && !ready && operation === "")
            start("read");
    }

    function edit(text) {
        if (Host.agentGuest || !ready || text === note)
            return;
        note = text;
        revision++;
        debounce.restart();
    }

    function flush() {
        debounce.stop();
        if (!Host.agentGuest && ready && dirty && operation === "") {
            start("write");
        }
    }

    function start(mode) {
        error = "";
        operation = mode;
        worker.stdinEnabled = mode === "write";
        worker.running = true;
    }

    function finished(ok, output) {
        const mode = operation;
        operation = "";
        if (mode === "read") {
            if (ok) {
                try {
                    const value = JSON.parse(output);
                    if (typeof value === "string") {
                        note = value;
                        ready = true;
                        return;
                    }
                } catch (_) {
                    // The response can contain note text. Keep it out of diagnostics.
                }
            }
            error = "Could not open the local note.";
        } else if (ok) {
            savedRevision = writingRevision;
            // Another edit may have arrived during the write, or the panel may have closed.
            if (dirty && !debounce.running)
                Qt.callLater(flush);
        } else {
            error = "Could not save. Your edits are still in this session.";
        }
    }

    Connections {
        target: Kazeni
        function onPanelChanged() {
            if (Kazeni.panel !== "scratchpad" && root.error === "")
                root.flush();
        }
    }

    Timer {
        id: debounce
        interval: 350
        onTriggered: root.flush()
    }

    Process {
        id: worker
        // Only the operation appears on the command line.
        command: ["/usr/bin/python3", "-I", "/usr/share/kazeni/quickshell/scratchpad.py", root.operation]
        stdout: StdioCollector { id: response }
        // Consume any diagnostics without putting them in the shell log.
        stderr: StdioCollector {}
        onStarted: {
            if (stdinEnabled) {
                // Capture the revision and text together, since the user can edit while it starts.
                root.writingRevision = root.revision;
                write(root.note);
                stdinEnabled = false;
            }
        }
        onExited: (code, status) => root.finished(code === 0 && status === 0, response.text)
        onRunningChanged: {
            // Failed starts have no exit signal. Normal exits clear the operation first.
            if (!running && root.operation !== "")
                root.finished(false, "");
        }
    }
}
