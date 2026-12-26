pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Io

// Recently copied text. The history exists only in the memory of this process: it never
// goes to a log or a command line, and it ends with the session. When an entry is copied
// again, wl-copy keeps that one text in a deleted file in /tmp, which is in memory too.
Singleton {
    id: root

    readonly property int maximum: 50
    // Newest first: [{ text, time }]
    property var history: []

    function add(text) {
        if (typeof text !== "string" || text.trim() === "")
            return;
        history = [{ text: text, time: new Date() }, ...history.filter(entry => entry.text !== text)].slice(0, maximum);
    }

    function copy(text) {
        writer.running = false;
        writer.text = text;
        writer.stdinEnabled = true;
        writer.command = ["wl-copy", "--type", "text/plain;charset=utf-8"];
        writer.running = true;
    }

    function clear() {
        history = [];
        Quickshell.execDetached(["wl-copy", "--clear"]);
    }

    // wl-paste reports "sensitive" when the source sets x-kde-passwordManagerHint,
    // as password managers do. Only plain data gets further, and at most 64 KiB of it.
    // A program that hangs while it hands over its text is dropped after two seconds: the
    // zeros make the entry too long.
    Process {
        id: watcher
        running: !Host.agentGuest
        property real started: 0
        onStarted: started = Date.now()
        onExited: {
            if (Date.now() - started > 60000)
                restart.interval = 1000;
            restart.start();
        }
        command: ["setpriv", "--pdeathsig", "TERM", "wl-paste", "--type", "text", "--watch", "/bin/sh", "-c",
            '[ "$CLIPBOARD_STATE" = data ] || exit 0; '
            + '{ timeout 2 head -c 65537 || head -c 65537 /dev/zero; } | jq -Rsc "if utf8bytelength > 65536 then empty else . end"']
        stdout: SplitParser {
            onRead: line => {
                try {
                    root.add(JSON.parse(line));
                } catch (e) {
                    // Never log what was copied.
                }
            }
        }
    }

    // Waits twice as long each time, up to a minute, until the watcher runs for a minute.
    Timer {
        id: restart
        interval: 1000
        onTriggered: {
            interval = Math.min(interval * 2, 60000);
            watcher.running = !Host.agentGuest;
        }
    }

    Process {
        id: writer
        property string text: ""
        onStarted: {
            write(text);
            text = "";
            stdinEnabled = false;
        }
    }
}
