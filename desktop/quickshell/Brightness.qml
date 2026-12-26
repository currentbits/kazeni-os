pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Io
import "rules.js" as Rules

// Built-in display backlight through brightnessctl. A computer without one,
// such as a desktop or a virtual machine, has no slider and the keys do nothing.
Singleton {
    id: root

    property bool ready: false
    property int raw: 0
    property int maximum: 1
    readonly property real level: ready ? Rules.brightnessLevel(raw, maximum) : 0

    // Changes that wait for the running command: key presses, and a raw value from the slider.
    property int presses: 0
    property int target: -1
    property bool announce: false

    function start(command) {
        process.command = ["brightnessctl", "--class=backlight", "--machine-readable", ...command];
        process.running = true;
    }

    function set(value) {
        target = raw = Rules.brightnessRaw(value, maximum);
        if (!process.running)
            next();
    }

    function keyStep(up) {
        if (!ready)
            return;
        presses += up ? 1 : -1;
        // Another program may have changed the brightness, so read it first.
        if (!process.running)
            start(["info"]);
    }

    function next() {
        announce = presses !== 0;
        if (announce)
            target = Rules.brightnessStep(target < 0 ? raw : target, maximum, presses);
        presses = 0;
        if (target < 0)
            return;
        const value = target;
        target = -1;
        start(["set", String(value)]);
    }

    // "intel_backlight,backlight,512,50%,1023"
    function read(line) {
        const match = /,backlight,(\d+),\d+%,(\d+)$/.exec(line.trim());
        if (!match || Number(match[2]) < 1)
            return;
        maximum = Number(match[2]);
        if (target < 0)
            raw = Number(match[1]);
        ready = true;
        if (announce)
            Osd.show("brightness", Math.round(level * 100) + "%", level);
        announce = false;
    }

    Process {
        id: process
        stdout: SplitParser {
            onRead: line => root.read(line)
        }
        onExited: Qt.callLater(root.next)
    }

    Component.onCompleted: start(["info"])
}
