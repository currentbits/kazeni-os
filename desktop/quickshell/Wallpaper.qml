import QtQuick
import Quickshell
import Quickshell.Wayland

// Full-screen background layer showing the theme wallpaper, with a short
// cross-fade when the theme changes.
PanelWindow {
    id: win

    required property var modelData
    // The pictures are 3840 pixels wide. Decode only what the screen needs, which saves memory in small guests.
    readonly property size pixels: Qt.size(Math.ceil(modelData.width * modelData.devicePixelRatio),
        Math.ceil(modelData.height * modelData.devicePixelRatio))
    readonly property string target: Settings.asset(Theme.wallpaperChoice === "Theme"
        ? Theme.wallpaper : Theme.wallpaperOf(Theme.wallpaperChoice))

    screen: modelData
    anchors {
        top: true
        bottom: true
        left: true
        right: true
    }
    exclusionMode: ExclusionMode.Ignore
    WlrLayershell.layer: WlrLayer.Background
    WlrLayershell.namespace: "kazeni-wallpaper"
    // Dark like the sign-in screen, so that nothing flashes before the picture is there.
    color: Theme.base
    // Click-through: the desktop surface takes no input.
    mask: Region {}

    function show(url) {
        fade.stop();
        back.source = front.source;
        front.opacity = 0;
        front.source = url;
    }

    onTargetChanged: show(target)
    Component.onCompleted: show(target)

    Image {
        id: back
        anchors.fill: parent
        sourceSize: win.pixels
        fillMode: Image.PreserveAspectCrop
        smooth: true
        cache: false
    }

    Image {
        id: front
        anchors.fill: parent
        sourceSize: win.pixels
        fillMode: Image.PreserveAspectCrop
        smooth: true
        asynchronous: true
        cache: false
        opacity: 0
        onStatusChanged: {
            if (status === Image.Ready)
                fade.restart();
        }
    }

    NumberAnimation {
        id: fade
        target: front
        property: "opacity"
        to: 1
        duration: Theme.anim * 2
        easing.type: Easing.OutCubic
        onFinished: back.source = ""
    }
}
