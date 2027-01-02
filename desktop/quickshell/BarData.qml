pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Io

// One sampler for every monitor. Only the installed helper can grant the queue feed.
Singleton {
    id: root

    readonly property bool privateView: !Kazeni.presenting && !Clipboard.locked && !Sharing.active && !Recording.active
    readonly property bool loadAllowed: Host.ownerDesktop && privateView && Theme.barItems.includes("load")
    readonly property bool queueAllowed: Quickshell.env("KAZENI_NO_EXTENSIONS") !== "1"
        && Host.ownerDesktop && privateView && Theme.barItems.includes("queue")
    readonly property string stateHome: Quickshell.env("XDG_STATE_HOME") || ""
    readonly property string extensionDir: (stateHome.startsWith("/")
        ? stateHome : Quickshell.env("HOME") + "/.local/state") + "/kazeni/extensions"
    property string load: ""
    property var queue: null
    property bool queueEnabled: false
    property bool directoryReady: false
    property int queueGeneration: 0

    function pollQueue() {
        if (queueAllowed && directoryReady && !feed.running) {
            feed.generation = queueGeneration;
            feed.timedOut = false;
            feed.running = true;
        }
    }

    function acceptQueue(code, status, output) {
        let data = null;
        if (queueAllowed && code === 0 && status === 0 && output.length <= 160) {
            try {
                data = JSON.parse(output);
            } catch (_) {}
        }
        const valid = data && typeof data.enabled === "boolean" && Object.keys(data).length === 3
            && Number.isSafeInteger(data.running) && data.running >= 0
            && Number.isSafeInteger(data.queued) && data.queued >= 0;
        if (valid)
            queueEnabled = data.enabled;
        queue = valid && data.enabled ? {running: data.running, queued: data.queued} : null;
        if (queue)
            queueExpiry.restart();
    }

    function refreshQueue() {
        queueGeneration++;
        queueEnabled = false;
        queue = null;
        queueExpiry.stop();
        if (feed.running)
            feed.running = false;
        if (queueAllowed) {
            if (directoryReady)
                pollQueue();
            else
                prepareWatcher.running = true;
        }
    }

    function pollLoad() {
        if (loadAllowed)
            loadReader.running = true;
    }

    onQueueAllowedChanged: refreshQueue()

    onLoadAllowedChanged: {
        if (loadAllowed)
            pollLoad();
        else {
            load = "";
            loadReader.running = false;
        }
    }

    Component.onCompleted: {
        refreshQueue();
        pollLoad();
    }

    // FileView needs an existing parent directory to notice a first installation.
    // Watch only for changes. The helper owns and validates the actual consent record.
    Process {
        id: prepareWatcher
        command: ["/usr/bin/mkdir", "-p", "-m", "700", "--", root.extensionDir]
        onExited: (code, status) => {
            root.directoryReady = code === 0 && status === 0;
            root.pollQueue();
        }
    }

    FileView {
        path: root.queueAllowed && root.directoryReady ? root.extensionDir + "/state.json" : ""
        watchChanges: true
        preload: false
        printErrors: false
        onFileChanged: root.refreshQueue()
    }

    Process {
        id: feed
        property int generation: -1
        property bool timedOut: false
        command: ["/usr/bin/python", "-I", "/usr/share/kazeni/extension_feed.py"]
        stdout: StdioCollector { id: queueOutput }
        onExited: (code, status) => {
            if (generation !== root.queueGeneration)
                root.pollQueue();
            else if (!timedOut)
                root.acceptQueue(code, status, queueOutput.text);
        }
    }

    Timer {
        interval: 4000
        repeat: true
        running: root.queueAllowed && root.queueEnabled
        onTriggered: root.pollQueue()
    }

    Timer {
        interval: 3000
        running: feed.running
        onTriggered: {
            feed.timedOut = true;
            root.queue = null;
            feed.running = false;
        }
    }

    Timer {
        id: queueExpiry
        interval: 8000
        onTriggered: root.queue = null
    }

    Process {
        id: loadReader
        command: ["/usr/bin/cat", "/proc/loadavg"]
        stdout: StdioCollector { id: loadOutput }
        onExited: (code, status) => {
            const match = /^(\d+\.\d+)\s/.exec(loadOutput.text);
            root.load = root.loadAllowed && code === 0 && status === 0 && match
                ? (Number(match[1]) >= 100 ? "99+" : match[1]) : "";
        }
    }

    Timer {
        interval: 5000
        repeat: true
        running: root.loadAllowed
        onTriggered: root.pollLoad()
    }
}
