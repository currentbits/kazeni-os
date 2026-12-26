pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Io

// Where this desktop runs. Disposable agent guests show the same shell with
// fewer services. Until the check has finished, the answer is the careful one.
Singleton {
    id: root

    property bool agentGuest: true

    Process {
        running: true
        command: ["/bin/sh", "-c", "[ -e /dev/kazeni-task ] || [ -e /dev/virtio-ports/org.kazeni.agent ]"]
        onExited: (code, status) => root.agentGuest = code !== 1 || status !== 0
    }
}
