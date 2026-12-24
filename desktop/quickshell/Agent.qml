pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Io

// Live status of the coding agent running in this guest desktop.
//
// The guest agent atomically replaces $XDG_RUNTIME_DIR/kazeni-agent.json:
//   {"state": "running"|"paused"|"finished"|"failed",
//    "message": "...", "commit": "<hex>", "commands": N}
// No file means there is no coding session (an ordinary or report desktop).
//
// Pause is requested by creating $XDG_RUNTIME_DIR/kazeni-pause and released by
// removing it. The agent checks it before its next command and reports the
// result through the state file.
Singleton {
    id: root

    readonly property string runtimeDir: Quickshell.env("XDG_RUNTIME_DIR") || ""
    readonly property bool available: runtimeDir !== ""
    readonly property string statusPath: available ? runtimeDir + "/kazeni-agent.json" : ""
    readonly property string pausePath: available ? runtimeDir + "/kazeni-pause" : ""

    // True while a readable state file exists.
    property bool present: false
    // "running" | "paused" | "finished" | "failed" | "" (unknown or no session)
    property string phase: ""
    property string message: ""
    property string commit: ""
    property int commands: 0
    // Whether the pause file exists.
    property bool pauseRequested: false

    readonly property string shortCommit: commit.substring(0, 7)
    readonly property bool live: present && (phase === "running" || phase === "paused")
    readonly property bool canControl: live
    // Waiting for the agent to acknowledge a pause or resume request.
    readonly property bool pausing: phase === "running" && pauseRequested
    readonly property bool resuming: phase === "paused" && !pauseRequested

    readonly property string label: {
        if (!present)
            return "No session";
        if (pausing)
            return "Pausing";
        if (resuming)
            return "Resuming";
        switch (phase) {
        case "running":
            return "Working";
        case "paused":
            return "Paused";
        case "finished":
            return "Finished";
        case "failed":
            return "Failed";
        }
        return "Unknown state";
    }

    readonly property color tone: {
        if (!present)
            return Theme.muted;
        if (pausing || resuming || phase === "paused")
            return Theme.warn;
        switch (phase) {
        case "running":
            return Theme.accent;
        case "finished":
            return Theme.mint;
        case "failed":
            return Theme.danger;
        }
        return Theme.muted;
    }

    // Sprite pose: 0 alert, 1 asleep, 2 happy, 3 curious.
    readonly property int pose: {
        if (!present)
            return 1;
        switch (phase) {
        case "running":
            return 3;
        case "paused":
            return 1;
        case "finished":
            return 2;
        case "failed":
            return 0;
        }
        return 3;
    }

    function pause() {
        if (!available || !canControl)
            return;
        root.pauseRequested = true;
        Quickshell.execDetached(["touch", "--", root.pausePath]);
        settle.restart();
    }

    function resume() {
        if (!available)
            return;
        root.pauseRequested = false;
        Quickshell.execDetached(["rm", "-f", "--", root.pausePath]);
        settle.restart();
    }

    function togglePause() {
        if (pauseRequested || phase === "paused")
            resume();
        else
            pause();
    }

    // Plain, single-line, bounded text. Rendering also uses Text.PlainText.
    function clean(value, limit) {
        let s = (typeof value === "string") ? value : "";
        s = s.replace(/[\u0000-\u001f\u007f-\u009f\u2028\u2029]+/g, " ").replace(/\s+/g, " ").trim();
        if (s.length > limit)
            s = s.substring(0, limit - 1) + "…";
        return s;
    }

    function clear() {
        root.present = false;
        root.phase = "";
        root.message = "";
        root.commit = "";
        root.commands = 0;
    }

    function apply(text) {
        let data = null;
        try {
            data = JSON.parse(text);
        } catch (e) {
            // A partial or malformed file: keep the last good state until the
            // next poll rather than flickering to "no session".
            return;
        }
        if (data === null || typeof data !== "object" || Array.isArray(data)) {
            return;
        }
        const wasLive = root.live;
        const states = ["running", "paused", "finished", "failed"];
        const st = typeof data.state === "string" ? data.state : "";
        const hex = typeof data.commit === "string" ? data.commit.trim() : "";
        const n = Number(data.commands);
        root.phase = states.indexOf(st) >= 0 ? st : "unknown";
        root.message = clean(data.message, 280);
        root.commit = /^[0-9a-fA-F]{4,64}$/.test(hex) ? hex.toLowerCase() : "";
        root.commands = (typeof data.commands === "number" && isFinite(n) && n >= 0) ? Math.min(Math.floor(n), 999999) : 0;
        root.present = true;
        if (root.live && !wasLive)
            pauseFlag.reload();
    }

    FileView {
        id: status
        path: root.statusPath
        preload: root.available
        blockLoading: false
        printErrors: false
        watchChanges: true
        onFileChanged: reload()
        onLoaded: root.apply(text())
        onLoadFailed: root.clear()
    }

    FileView {
        id: pauseFlag
        path: root.pausePath
        preload: root.available
        blockLoading: false
        printErrors: false
        watchChanges: true
        onFileChanged: reload()
        onLoaded: root.pauseRequested = true
        onLoadFailed: root.pauseRequested = false
    }

    // Keep discovering late sessions and atomic status replacements even if
    // the file watcher misses them. The pause flag only affects live agents.
    Timer {
        running: root.available
        repeat: true
        interval: 1000
        onTriggered: {
            status.reload();
            if (root.live)
                pauseFlag.reload();
        }
    }

    // Re-read the pause flag shortly after touch or rm has run.
    Timer {
        id: settle
        interval: 250
        onTriggered: pauseFlag.reload()
    }
}
