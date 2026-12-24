import QtQuick
import Quickshell
import Quickshell.Wayland

// Full-screen background layer showing the theme wallpaper, with a short
// cross-fade when the theme changes.
PanelWindow {
    id: win

    required property var modelData
    readonly property string target: Settings.asset(Settings.wallpaper === "Theme"
        ? Theme.wallpaper : Theme.wallpaperOf(Settings.wallpaper))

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
    color: Theme.canvas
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
        fillMode: Image.PreserveAspectCrop
        smooth: true
        cache: false
    }

    Image {
        id: front
        anchors.fill: parent
        fillMode: Image.PreserveAspectCrop
        smooth: true
        asynchronous: true
        cache: false
        opacity: 0
        onStatusChanged: {
            if (status === Image.Ready) {
                fade.restart();
            } else if (status === Image.Error && String(source).endsWith(".webp")) {
                // WebP needs qt6-imageformats; try a PNG of the same name.
                source = String(source).replace(/\.webp$/, ".png");
            }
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
