pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Io

Singleton {
    id: root

    property bool available: false
    property bool active: false
    property var request: null

    function ask(raw) {
        if (!available || request)
            return "busy";
        try {
            const item = JSON.parse(raw);
            if (!/^[0-9a-f]{32}$/.test(item.id) || !Array.isArray(item.outputs) || !Array.isArray(item.windows))
                return "invalid";
            request = item;
            expiry.restart();
            Kazeni.open("share", "");
            return "shown";
        } catch (e) {
            return "invalid";
        }
    }

    function finish(choice) {
        if (!request)
            return;
        const id = request.id;
        request = null;
        expiry.stop();
        Quickshell.execDetached(["kazeni-share-picker", "--answer", id, choice]);
        if (Kazeni.panel === "share")
            Kazeni.close();
    }

    Connections {
        target: Kazeni
        function onPanelChanged() {
            if (Kazeni.panel !== "share")
                root.finish("cancel");
        }
    }

    Timer {
        id: expiry
        interval: 599000
        onTriggered: root.finish("cancel")
    }

    Process {
        running: !Host.agentGuest
        command: ["/bin/sh", "-c",
            "[ -f /etc/kazeni-installed ] && [ ! -e /run/archiso ] && command -v kazeni-share-picker >/dev/null"]
        onExited: code => root.available = code === 0
    }

    // One monitor follows PipeWire node creation and removal, including concurrent shares.
    Process {
        id: monitor
        running: root.available
        command: ["kazeni-share-picker", "--watch"]
        stdout: SplitParser {
            onRead: line => root.active = line === "active"
        }
        onExited: {
            root.active = false;
            restart.start();
        }
    }

    Timer {
        id: restart
        interval: 5000
        onTriggered: monitor.running = root.available
    }
}
