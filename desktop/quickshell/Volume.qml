pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Services.Pipewire

// Default PipeWire output and microphone. Everything degrades to "not ready"
// when no PipeWire session is running or a device is missing.
Singleton {
    id: root

    readonly property var sink: Pipewire.defaultAudioSink
    readonly property bool ready: sink !== null && sink !== undefined && sink.audio !== null && sink.audio !== undefined
    readonly property real volume: ready ? sink.audio.volume : 0
    readonly property bool muted: ready ? sink.audio.muted : false

    readonly property var source: Pipewire.defaultAudioSource
    readonly property bool microphoneReady: source !== null && source !== undefined && source.audio !== null && source.audio !== undefined
    readonly property bool microphoneMuted: microphoneReady ? source.audio.muted : false

    function set(value) {
        if (!ready)
            return;
        sink.audio.volume = Math.max(0, Math.min(1, value));
        if (sink.audio.muted && value > 0)
            sink.audio.muted = false;
    }

    function step(delta) {
        set(volume + delta);
    }

    function toggleMute() {
        if (ready)
            sink.audio.muted = !sink.audio.muted;
    }

    function toggleMicrophone() {
        if (microphoneReady)
            source.audio.muted = !source.audio.muted;
    }

    // The keys also show the result on the screen.
    function announce() {
        if (ready)
            Osd.show(muted ? "mute" : "volume", muted ? "Muted" : Math.round(volume * 100) + "%", muted ? 0 : volume);
        else
            Osd.show("mute", "No audio output");
    }

    function keyStep(delta) {
        step(delta);
        Qt.callLater(announce);
    }

    function keyMute() {
        toggleMute();
        Qt.callLater(announce);
    }

    function keyMicrophone() {
        toggleMicrophone();
        Qt.callLater(() => Osd.show(root.microphoneReady && !root.microphoneMuted ? "microphone" : "microphoneOff",
            !root.microphoneReady ? "No microphone" : root.microphoneMuted ? "Microphone muted" : "Microphone on"));
    }

    // Binds the nodes so their audio properties become live.
    PwObjectTracker {
        objects: [root.sink, root.source].filter(node => node)
    }
}
