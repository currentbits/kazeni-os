import QtQuick
import QtQuick.Layouts
import Quickshell.Io
import "rules.js" as Rules

ColumnLayout {
    id: root

    required property bool bluetooth
    property string state: ""
    property bool changeFailed: false
    readonly property string radio: bluetooth ? "Bluetooth" : "Wi-Fi"
    readonly property bool available: state === "on" || state === "off"
    readonly property var command: bluetooth
        ? ["bluetoothctl", "--timeout", "4"] : ["nmcli", "--wait", "5"]

    function refresh() {
        if (!status.running && !change.running)
            status.running = true;
    }

    Component.onCompleted: refresh()

    Timer {
        interval: 3000
        repeat: true
        running: true
        onTriggered: root.refresh()
    }

    Process {
        id: status
        environment: ({ LC_ALL: "C" })
        command: root.command.concat(root.bluetooth ? ["show"]
            : ["--colors", "no", "-t", "-f", "WIFI-HW,WIFI", "radio"])
        stdout: StdioCollector {}
        onExited: (code, exitStatus) => {
            if (code !== 0 || exitStatus !== 0) {
                root.state = "unavailable";
                return;
            }
            if (root.bluetooth) {
                const powered = stdout.text.match(/^\s*Powered:\s*(yes|no)\s*$/m);
                root.state = powered ? (powered[1] === "yes" ? "on" : "off") : "unavailable";
            } else {
                root.state = Rules.wifiState(stdout.text);
            }
        }
    }

    Process {
        id: change
        environment: ({ LC_ALL: "C" })
        onExited: (code, exitStatus) => {
            root.changeFailed = code !== 0 || exitStatus !== 0;
            Qt.callLater(root.refresh);
        }
    }

    KText {
        Layout.fillWidth: true
        color: Theme.muted
        text: root.changeFailed ? "Could not change " + root.radio
            : root.state === "blocked" ? "Wi-Fi is disabled by a hardware switch"
            : root.available ? root.radio + " is " + root.state
            : root.state ? root.radio + " is unavailable" : "Checking " + root.radio + "…"
    }

    KButton {
        Layout.fillWidth: true
        visible: root.available
        enabled: !change.running && !status.running
        text: "Turn " + root.radio + (root.state === "on" ? " off" : " on")
        onClicked: {
            const target = root.state === "on" ? "off" : "on";
            root.changeFailed = false;
            change.command = root.command.concat(root.bluetooth ? ["power", target] : ["radio", "wifi", target]);
            change.running = true;
        }
    }

    KButton {
        Layout.fillWidth: true
        visible: !root.bluetooth
        text: "Choose a network"
        onClicked: Kazeni.run(["foot", "--", "nmtui", "connect"])
    }

    KButton {
        Layout.fillWidth: true
        text: root.bluetooth ? "Manage Bluetooth devices" : "Saved connections"
        onClicked: Kazeni.run([root.bluetooth ? "blueman-manager" : "nm-connection-editor"])
    }
}
