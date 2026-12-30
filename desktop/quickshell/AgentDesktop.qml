pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Io

Singleton {
    id: root

    readonly property string launcher: "/usr/local/bin/kazeni-mission"
    readonly property var indicators: [
        {key: "running", icon: "play", label: "Running tasks", color: Theme.mint},
        {key: "queued", icon: "clock", label: "Queued tasks", color: Theme.muted},
        {key: "approvals", icon: "bell", label: "Pending approvals and questions", color: Theme.warn},
        {key: "failed", icon: "alert", label: "Failed work", color: Theme.danger},
        {key: "slots", icon: "fleet", label: "Available local VM slots", color: Theme.mint}
    ]

    property var sample: null
    readonly property bool ready: Host.ownerDesktop && sample !== null && sample.state === "ready"
    readonly property bool unavailable: sample === null || sample.state === "unavailable"

    function acceptSample(code, status, output) {
        let data;
        try {
            data = JSON.parse(output);
        } catch (_) {
            data = null;
        }
        if (!Host.ownerDesktop || code !== 0 || status !== 0 || !data) {
            sample = null;
            return;
        }
        if (data.state === "no-project" || data.state === "unavailable") {
            sample = {state: data.state};
            return;
        }
        if (data.state !== "ready" || typeof data.token !== "string" || !/^[0-9a-f]{32}$/.test(data.token)
                || indicators.some(item => !Number.isSafeInteger(data[item.key]) || data[item.key] < 0)) {
            sample = null;
            return;
        }
        sample = data;
        expiry.restart();
    }

    function open(view) {
        if (!Host.ownerDesktop)
            return;
        if (ready && (view === "agents" || indicators.some(item => item.key === view)))
            Kazeni.run([launcher, "--desktop-agent", view, sample.token]);
        else if (view === "agents")
            Kazeni.run([launcher, "--desktop-agent", "agents"]);
    }

    Process {
        id: reader
        command: [root.launcher, "--desktop-agent", "status"]
        stdout: StdioCollector { id: collector }
        onExited: (code, status) => root.acceptSample(code, status, collector.text)
    }

    onSampleChanged: {
        if (!ready)
            expiry.stop();
    }

    Connections {
        target: Host
        function onOwnerDesktopChanged() {
            if (Host.ownerDesktop)
                reader.running = true;
            else {
                reader.running = false;
                root.sample = null;
            }
        }
    }

    Component.onCompleted: {
        if (Host.ownerDesktop)
            reader.running = true;
    }

    Timer {
        interval: 3000
        repeat: true
        running: Host.ownerDesktop
        onTriggered: reader.running = true
    }

    Timer {
        id: expiry
        interval: 8000
        onTriggered: {
            root.sample = null;
            if (reader.running)
                reader.running = false;
        }
    }

    Timer {
        interval: 6000
        running: reader.running
        onTriggered: {
            root.sample = null;
            reader.running = false;
        }
    }
}
