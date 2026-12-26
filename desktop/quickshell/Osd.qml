pragma Singleton

import QtQuick
import Quickshell

// State of the small indicator for the volume, brightness and media keys.
Singleton {
    id: root

    property bool shown: false
    property string icon: ""
    property string text: ""
    // 0..1 draws a bar. A negative value shows only the text.
    property real value: -1

    function show(icon, text, value) {
        root.icon = icon;
        root.text = text;
        root.value = value === undefined ? -1 : value;
        root.shown = true;
        timer.restart();
    }

    Timer {
        id: timer
        interval: 1400
        onTriggered: root.shown = false
    }
}
