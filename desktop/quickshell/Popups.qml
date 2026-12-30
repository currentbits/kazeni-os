import QtQuick
import Quickshell
import Quickshell.Io
import Quickshell.Wayland

// Per-screen host for the search lists, control centre and other panels.
// Sits on the overlay layer below the bar (it respects the bar's exclusive
// zone), dims the desktop and closes on an outside click or Escape.
PanelWindow {
    id: win

    required property var modelData
    readonly property bool shown: Kazeni.panel !== "" && Kazeni.screenName === modelData.name
    readonly property string panel: shown ? Kazeni.panel : ""
    readonly property bool searching: ["launcher", "agents", "clipboard", "shortcuts"].includes(panel)
    property bool ownerDesktop: false

    Process {
        running: !Host.agentGuest
        command: ["test", "-x", "/usr/local/bin/kazeni-mission"]
        onExited: (code, status) => win.ownerDesktop = code === 0 && status === 0
    }

    component PopupLoader: Loader {
        id: popup
        transform: Translate { id: offset }
        onLoaded: enter.restart()
        ParallelAnimation {
            id: enter
            NumberAnimation {
                target: popup
                property: "opacity"
                from: Settings.reduceMotion ? 1 : 0
                to: 1
                duration: Theme.anim * 0.8
                easing.type: Easing.OutQuad
            }
            NumberAnimation {
                target: offset
                property: "y"
                from: Settings.reduceMotion ? 0 : -7
                to: 0
                duration: Theme.anim
                easing.type: Easing.OutCubic
            }
        }
    }

    screen: modelData
    visible: shown
    anchors {
        top: true
        bottom: true
        left: true
        right: true
    }
    WlrLayershell.layer: WlrLayer.Overlay
    WlrLayershell.namespace: "kazeni-popup"
    WlrLayershell.keyboardFocus: WlrKeyboardFocus.Exclusive
    color: "transparent"

    FocusScope {
        anchors.fill: parent
        focus: true

        Keys.onEscapePressed: Kazeni.close()

        Rectangle {
            anchors.fill: parent
            color: win.searching ? "#47030b10" : "#1f030b10"
        }

        MouseArea {
            anchors.fill: parent
            onClicked: Kazeni.close()
        }

        PopupLoader {
            active: win.searching
            focus: active
            anchors.horizontalCenter: parent.horizontalCenter
            y: Math.round(parent.height * 0.14)
            width: parent.width
            sourceComponent: Item {
                width: parent ? parent.width : 0
                height: launcher.height
                Launcher {
                    id: launcher
                    view: win.panel
                    anchors.horizontalCenter: parent.horizontalCenter
                }
            }
        }

        Loader {
            active: win.panel === "overview"
            focus: active
            anchors.fill: parent
            sourceComponent: Overview {}
        }

        Loader {
            active: win.panel === "share"
            focus: active
            anchors.centerIn: parent
            sourceComponent: SharePicker {}
        }

        Loader {
            active: win.panel === "record"
            focus: active
            anchors.centerIn: parent
            sourceComponent: RecordPicker {}
        }

        PopupLoader {
            active: win.panel === "settings"
            focus: active
            anchors.top: parent.top
            anchors.right: parent.right
            anchors.margins: 8
            width: Math.min(360, parent.width - 16)
            height: Math.min(parent.height - 16, item ? item.implicitHeight : 0)
            sourceComponent: ControlCentre {}
        }

        PopupLoader {
            active: ["network", "audio", "bluetooth"].includes(win.panel)
            focus: active
            anchors.top: parent.top
            anchors.right: parent.right
            anchors.margins: 8
            width: Math.min(360, parent.width - 16)
            sourceComponent: DeviceControls { page: win.panel }
        }

        PopupLoader {
            active: win.panel === "scratchpad" && !Host.agentGuest
            focus: active
            anchors.centerIn: parent
            width: Math.min(560, parent.width - 24)
            height: Math.min(440, parent.height - 24)
            sourceComponent: Scratchpad {}
        }

        PopupLoader {
            active: win.panel === "calendar"
            focus: active
            anchors.top: parent.top
            anchors.topMargin: 8
            anchors.horizontalCenter: parent.horizontalCenter
            width: Math.min(340, parent.width - 16)
            sourceComponent: CalendarPanel {}
        }

        PopupLoader {
            active: win.panel === "notifications"
            focus: active
            anchors.top: parent.top
            anchors.right: parent.right
            anchors.margins: 8
            width: Math.min(400, parent.width - 16)
            height: Math.min(parent.height - 16, item ? item.implicitHeight : 0)
            sourceComponent: NotificationCentre {}
        }

        PopupLoader {
            active: win.panel === "kitsu"
            focus: active
            anchors.top: parent.top
            anchors.right: parent.right
            anchors.margins: 8
            sourceComponent: KitsuPanel { ownerDesktop: win.ownerDesktop }
        }
    }
}
