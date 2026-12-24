import QtQuick
import Quickshell
import Quickshell.Wayland
import Quickshell.Hyprland

// Desktop companion. Lives on the bottom layer (under windows), never takes
// keyboard focus and hides itself whenever the screen's active workspace
// has windows, or when the user turns it off.
PanelWindow {
    id: win

    required property var modelData
    readonly property var monitor: Hyprland.monitorFor(modelData)
    readonly property var workspace: monitor ? monitor.activeWorkspace : null
    readonly property int windowCount: (workspace && workspace.toplevels) ? workspace.toplevels.values.length : 0
    readonly property int foxSize: Math.round(Math.max(88, Math.min(150, modelData.width * 0.07)))

    screen: modelData
    visible: Settings.showKitsu && windowCount === 0
    anchors {
        bottom: true
        right: true
    }
    margins {
        bottom: 22
        right: 26
    }
    implicitWidth: foxSize
    implicitHeight: foxSize + 10
    exclusionMode: ExclusionMode.Ignore
    WlrLayershell.layer: WlrLayer.Bottom
    WlrLayershell.namespace: "kazeni-kitsu"
    WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
    color: "transparent"

    KitsuCompanion {
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        size: win.foxSize
        active: win.visible
        followPointer: true
        restingPose: Agent.present ? Agent.pose : 1
        attentionPose: Agent.present ? Agent.pose : 0

        Accessible.role: Accessible.Button
        Accessible.name: "Open Kitsu"
        Accessible.onPressAction: Kazeni.toggle("kitsu", win.modelData.name)

        TapHandler {
            onTapped: Kazeni.toggle("kitsu", win.modelData.name)
        }
    }
}
