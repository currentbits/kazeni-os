pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Io
import "notificationRules.js" as Rules

Singleton {
    id: root

    property bool ready: false
    property string error: ""
    property var preferences: ({ quiet: false, scheduled: false, start: 1320, end: 420, muted: [] })
    property var events: []
    readonly property date now: clock.date
    readonly property bool scheduledQuiet: preferences.scheduled
        && Rules.inSchedule(now, preferences.start, preferences.end)
    property string operation: ""
    property int revision: 0
    property int saved: 0
    property int writing: 0
    signal eventDue(var event)

    function setPreferences(changes) {
        if (!Host.agentGuest && !ready)
            return;
        preferences = Object.assign({}, preferences, changes);
        if (!Host.agentGuest)
            changed();
    }

    function muted(app) {
        return preferences.muted.includes(app);
    }

    function setMuted(app, mute) {
        const apps = preferences.muted.filter(name => name !== app);
        if (mute && apps.length < 100)
            apps.push(app);
        setPreferences({ muted: apps });
    }

    function changed() {
        revision++;
        save();
    }

    function save() {
        if (!Host.agentGuest && ready && revision !== saved && operation === "")
            start("write");
    }

    function start(mode) {
        operation = mode;
        worker.stdinEnabled = mode === "write";
        worker.running = true;
    }

    function finished(ok, output) {
        const mode = operation;
        operation = "";
        if (mode === "read" && ok) {
            try {
                const state = JSON.parse(output);
                const stored = state.preferences || {};
                const minute = value => Number.isInteger(value) && value >= 0 && value < 1440;
                preferences = {
                    quiet: stored.quiet === true,
                    scheduled: stored.scheduled === true,
                    start: minute(stored.start) ? stored.start : 1320,
                    end: minute(stored.end) ? stored.end : 420,
                    muted: Array.isArray(stored.muted) ? stored.muted.filter(app =>
                        typeof app === "string" && app.length <= 100).slice(0, 100) : []
                };
                events = Array.isArray(state.events) ? state.events.filter(event => event
                    && typeof event.id === "string" && typeof event.title === "string"
                    && event.title.length <= 120 && Number.isSafeInteger(event.due)
                    && (event.kind === "timer" || event.kind === "reminder"))
                    .sort((a, b) => a.due - b.due).slice(0, 20) : [];
                error = "";
                ready = true;
                return;
            } catch (_) {
                ok = false;
            }
        }
        if (!ok) {
            error = mode === "read" ? "Could not load notification settings and clock events."
                : "Could not save notification settings and clock events.";
            retry.restart();
            return;
        }
        saved = writing;
        error = "";
        Qt.callLater(save);
    }

    function addEvent(kind, title, due) {
        if (!Host.ownerDesktop || !ready || (kind !== "timer" && kind !== "reminder")
                || !Number.isSafeInteger(due)
                || due <= Date.now() || events.length >= 20)
            return false;
        events = [...events, {
            id: String(due) + "-" + Math.random().toString(36).slice(2),
            title: title.trim().slice(0, 120),
            kind: kind,
            due: due
        }].sort((a, b) => a.due - b.due);
        changed();
        return true;
    }

    function cancel(id) {
        if (!Host.ownerDesktop || !ready)
            return;
        const pending = events.filter(event => event.id !== id);
        if (pending.length !== events.length) {
            events = pending;
            changed();
        }
    }

    function deliverDue(now) {
        if (!Host.ownerDesktop || !ready)
            return;
        const due = events.filter(event => event.due <= now);
        if (due.length === 0)
            return;
        events = events.filter(event => event.due > now);
        changed();
        for (const event of due)
            eventDue(event);
    }

    SystemClock {
        id: clock
        precision: SystemClock.Seconds
    }

    Timer {
        interval: 1000
        repeat: true
        running: Host.ownerDesktop && root.ready && root.events.length > 0
        onTriggered: root.deliverDue(Date.now())
    }

    Timer {
        id: retry
        interval: 5000
        onTriggered: {
            if (Host.agentGuest || root.operation !== "")
                return;
            if (root.ready)
                root.save();
            else
                root.start("read");
        }
    }

    Connections {
        target: Host
        function onAgentGuestChanged() {
            if (!Host.agentGuest && !root.ready && root.operation === "")
                root.start("read");
        }
    }

    Component.onCompleted: {
        if (!Host.agentGuest && !ready && operation === "")
            start("read");
    }

    Process {
        id: worker
        command: ["/usr/bin/python3", "-I", "/usr/share/kazeni/quickshell/notification_state.py",
            root.operation]
        stdout: StdioCollector { id: response }
        stderr: StdioCollector {}

        onStarted: {
            if (stdinEnabled) {
                root.writing = root.revision;
                write(JSON.stringify({ preferences: root.preferences, events: root.events }));
                stdinEnabled = false;
            }
        }
        onExited: (code, status) => root.finished(code === 0 && status === 0, response.text)
        onRunningChanged: {
            if (!running && root.operation !== "")
                root.finished(false, "");
        }
    }
}
