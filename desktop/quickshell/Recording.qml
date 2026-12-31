pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Io

Singleton {
    id: root

    property bool available: false
    property real started: 0
    property real seconds: 0
    property bool cameraActive: false
    readonly property bool active: started > 0
    readonly property string elapsed: Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0")

    property var playbackStreams: []
    property string playbackError: ""
    readonly property bool loadingPlaybackStreams: playback.running
    property var cameras: []
    property string cameraError: ""
    readonly property bool loadingCameras: discovery.running
    property string previewFrame: ""
    property string previewError: ""
    readonly property bool previewing: preview.running
    property string requestedCamera: ""
    property var pendingRecording: null

    function refreshPlaybackStreams() {
        playbackStreams = [];
        playbackError = "";
        playback.running = true;
    }

    function record(mode, audio, stream, camera, placement) {
        if (audio === "application" && (mode !== "window" || !stream))
            return;
        if (camera && (mode !== "window" || !previewFrame))
            return;
        const command = ["kazeni-record", mode, "--audio", audio];
        if (audio === "application")
            command.push("--audio-stream", stream);
        if (camera)
            command.push("--camera", camera, "--camera-overlay", placement.join(","));
        if (preview.running) {
            pendingRecording = command;
            previewCamera("");
        } else {
            Kazeni.run(command);
        }
    }

    function refreshCameras() {
        cameras = [];
        cameraError = "";
        discovery.running = true;
    }

    function startPreview() {
        preview.device = requestedCamera;
        preview.stopping = false;
        preview.running = true;
    }

    function previewCamera(device) {
        requestedCamera = device;
        previewFrame = "";
        previewError = "";
        if (preview.running) {
            preview.stopping = true;
            preview.running = false;
        } else if (device) {
            startPreview();
        }
    }

    Connections {
        target: Kazeni
        function onPanelChanged() {
            if (Kazeni.panel !== "record") {
                root.pendingRecording = null;
                root.previewCamera("");
            }
        }
    }

    Process {
        id: discovery
        command: ["kazeni-record", "cameras"]
        stdout: StdioCollector { id: cameraList }
        onExited: code => {
            if (code === 0) {
                try {
                    root.cameras = JSON.parse(cameraList.text);
                    return;
                } catch (error) {}
            }
            root.cameraError = "Cameras are unavailable in this session.";
        }
    }

    Process {
        id: preview
        property string device: ""
        property bool stopping: false
        command: ["kazeni-record", "camera-preview", "--camera", device]
        stdout: SplitParser {
            onRead: line => {
                if (!preview.stopping && preview.device === root.requestedCamera && line)
                    root.previewFrame = "data:image/jpeg;base64," + line;
            }
        }
        stderr: StdioCollector { id: previewOutput }
        onExited: code => {
            root.previewFrame = "";
            if (!preview.stopping && root.requestedCamera) {
                root.requestedCamera = "";
                root.previewError = code === 0 ? "Camera preview stopped."
                    : previewOutput.text.trim() || "Could not open the selected camera.";
            }
            if (root.pendingRecording) {
                const command = root.pendingRecording;
                root.pendingRecording = null;
                if (Kazeni.panel === "record")
                    Kazeni.run(command);
            } else if (root.requestedCamera && Kazeni.panel === "record") {
                root.startPreview();
            }
        }
    }

    Process {
        id: playback
        command: ["kazeni-record", "audio-streams"]
        stdout: StdioCollector {
            id: playbackOutput
        }
        onExited: code => {
            if (code === 0) {
                try {
                    root.playbackStreams = JSON.parse(playbackOutput.text);
                    return;
                } catch (error) {}
            }
            root.playbackError = "Application sound is unavailable in this session.";
        }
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
        command: ["kazeni-record", "status", "--json"]
        stdout: StdioCollector {
            onStreamFinished: {
                let info = {};
                try {
                    info = JSON.parse(text);
                } catch (error) {}
                root.started = Number(info.started) || 0;
                root.cameraActive = root.active && info.camera === true;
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
            root.cameraActive = false;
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
