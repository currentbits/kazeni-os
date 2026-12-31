pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Io
import "clipboardHistory.js" as History

Singleton {
    id: root

    property bool imagesEnabled: false
    property bool clearOnLock: true
    property bool paused: false
    property bool locked: false
    readonly property bool available: !Host.agentGuest && !locked
    readonly property bool collecting: available && !paused
    readonly property var history: available ? entries : []

    property var entries: []
    property int nextId: 0
    property double collectAfter: Date.now()
    readonly property string imageHelper: decodeURIComponent(Qt.resolvedUrl("clipboardImage.py").toString().replace(/^file:\/\//, ""))
    readonly property string textMime: "text/plain;charset=utf-8"

    onCollectingChanged: collectAfter = Date.now()
    onImagesEnabledChanged: {
        collectAfter = Date.now();
        if (!imagesEnabled)
            entries = entries.filter(entry => entry.mime === textMime);
    }
    onAvailableChanged: {
        if (Host.agentGuest || (locked && clearOnLock))
            clear();
        if (!available) {
            writer.text = "";
            writer.running = false;
        }
    }

    function add(mime, time, bytes, data) {
        if (!collecting || time <= collectAfter || (mime !== textMime && !imagesEnabled))
            return;
        entries = History.add(entries, {
            id: ++nextId, mime: mime, data: data, bytes: bytes, time: new Date(time), pinned: false
        });
    }

    function copy(id) {
        const entry = history.find(item => item.id === id);
        if (!entry || writer.running)
            return;
        writer.text = entry.data;
        writer.stdinEnabled = true;
        writer.command = entry.mime === textMime
            ? ["env", "TMPDIR=/dev/shm", "wl-copy", "--type", textMime]
            : ["/usr/bin/python3", "-I", imageHelper, "restore", entry.mime];
        writer.running = true;
    }

    function togglePin(id) {
        if (available)
            entries = entries.map(entry => entry.id === id ? Object.assign({}, entry, { pinned: !entry.pinned }) : entry);
    }

    function remove(id) {
        if (available)
            entries = entries.filter(entry => entry.id !== id);
    }

    function clear() {
        entries = [];
        collectAfter = Date.now();
    }

    function clearAll() {
        if (!available)
            return;
        writer.text = "";
        writer.running = false;
        clear();
        Quickshell.execDetached(["wl-copy", "--clear"]);
    }

    // Keep the subscriptions across pause and lock so resuming does not re-read the
    // current selection. The capture timestamp also excludes transfers already in flight.
    Process {
        running: !Host.agentGuest && !textRestart.running
        command: ["setpriv", "--pdeathsig", "TERM", "wl-paste", "--type", "text", "--watch", "/bin/sh", "-c",
            '[ "$CLIPBOARD_STATE" = data ] || exit 0; '
            + 'export KAZENI_CLIPBOARD_TIME=${1:+$(date +%s%3N)}; '
            + '{ timeout 2 head -c 65537 || head -c 65537 /dev/zero; } | jq -Rsc '
            + '"if utf8bytelength > 65536 then empty elif (env.KAZENI_CLIPBOARD_TIME | length) == 0 then . else [(env.KAZENI_CLIPBOARD_TIME | tonumber), utf8bytelength, .] end"', "clipboard", "timestamp"]
        stdout: SplitParser {
            onRead: line => {
                if (!root.collecting)
                    return;
                try {
                    const [time, bytes, text] = JSON.parse(line);
                    if (text.trim() !== "")
                        root.add(root.textMime, time, bytes, text);
                } catch (e) {
                    // Clipboard content must never reach shell logs.
                }
            }
        }
        onExited: textRestart.start()
        onRunningChanged: if (!running && !Host.agentGuest && !textRestart.running) textRestart.start()
    }

    Timer {
        id: textRestart
        interval: 3000
    }

    component ImageWatcher: Process {
        id: watcher
        required property string mime

        running: root.imagesEnabled && !Host.agentGuest && !restart.running
        command: ["setpriv", "--pdeathsig", "TERM", "wl-paste", "--type", mime, "--watch",
            "/usr/bin/python3", "-I", root.imageHelper, "capture", mime]
        stdout: SplitParser {
            onRead: line => {
                if (!root.collecting)
                    return;
                try {
                    const [time, bytes, image] = JSON.parse(line);
                    root.add(watcher.mime, time, bytes, image);
                } catch (e) {
                    // Clipboard content must never reach shell logs.
                }
            }
        }
        onExited: restart.start()
        onRunningChanged: {
            if (!running && root.imagesEnabled && !Host.agentGuest && !restart.running)
                restart.start();
        }

        property Timer restartTimer: Timer {
            id: restart
            interval: 3000
        }
    }

    ImageWatcher { mime: "image/png" }
    ImageWatcher { mime: "image/jpeg" }

    Process {
        id: writer
        property string text: ""
        onStarted: {
            if (root.available)
                write(text);
            text = "";
            stdinEnabled = false;
        }
        onRunningChanged: if (!running) text = ""
    }
}
