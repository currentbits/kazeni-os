import QtQuick
import Quickshell
import Quickshell.Wayland

// Shows Osd at the bottom of the focused monitor. It never takes input.
PanelWindow {
    id: win

    required property var modelData

    screen: modelData
    visible: Osd.shown && Kazeni.focusedScreenName() === modelData.name
    anchors.bottom: true
    margins.bottom: 56
    implicitWidth: 280
    implicitHeight: 48
    exclusionMode: ExclusionMode.Ignore
    mask: Region {}
    WlrLayershell.layer: WlrLayer.Overlay
    WlrLayershell.namespace: "kazeni-osd"
    color: "transparent"

    OsdCard {
        anchors.fill: parent
    }
}
