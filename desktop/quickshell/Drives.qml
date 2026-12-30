pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Io

// USB drives, as kazeni-drives sees them through udisks2. That helper also shows the message when a drive is
// plugged in. Only an installed system has it running: the live image and agent guests get no drives here.
Singleton {
    id: root

    property var list: []
    property bool available: false

    function open(id) {
        Kazeni.run(["kazeni-drives", "open", id]);
    }

    function remove(id) {
        Kazeni.run(["kazeni-drives", "remove", id]);
    }

    Process {
        running: !Host.agentGuest
        command: ["/bin/sh", "-c",
            "[ -f /etc/kazeni-installed ] && [ ! -e /run/archiso ] && command -v kazeni-drives >/dev/null"]
        onExited: (code, status) => root.available = code === 0 && status === 0
    }

    Process {
        id: watch
        running: root.available
        command: ["kazeni-drives", "watch"]
        stdout: SplitParser {
            onRead: data => {
                try {
                    const answer = JSON.parse(data);
                    if (Array.isArray(answer.drives))
                        root.list = answer.drives.filter(drive => /^[A-Za-z0-9_]{1,200}$/.test(drive.id));
                } catch (e) {
                    // A broken line changes nothing. The next change sends the whole list again.
                }
            }
        }
        onExited: {
            root.list = [];
            restart.start();
        }
    }

    Timer {
        id: restart
        interval: 5000
        onTriggered: watch.running = root.available
    }
}
