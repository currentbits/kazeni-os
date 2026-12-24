pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Services.Pipewire

// Default PipeWire output. Everything degrades to "not ready" when no
// PipeWire session is running.
Singleton {
    id: root

    readonly property var sink: Pipewire.defaultAudioSink
    readonly property bool ready: sink !== null && sink !== undefined && sink.audio !== null && sink.audio !== undefined
    readonly property real volume: ready ? sink.audio.volume : 0
    readonly property bool muted: ready ? sink.audio.muted : false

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

    // Binds the node so its audio properties become live.
    PwObjectTracker {
        objects: root.sink ? [root.sink] : []
    }
}
