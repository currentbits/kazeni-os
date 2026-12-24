import QtQuick

// One pose from the 2x2 Kitsu sprite sheet (fox.webp), in reading order:
// 0 alert, 1 asleep, 2 happy, 3 curious.
Item {
    id: root

    property int pose: 1
    property real size: 96

    implicitWidth: size
    implicitHeight: size
    clip: true

    Image {
        id: sheet
        width: root.size * 2
        height: root.size * 2
        x: -(root.pose % 2) * root.size
        y: -Math.floor(root.pose / 2) * root.size
        source: Settings.asset("fox.webp")
        sourceSize.width: Math.ceil(root.size * 4)
        sourceSize.height: Math.ceil(root.size * 4)
        fillMode: Image.Stretch
        smooth: true
        mipmap: true
        asynchronous: true
        // WebP needs qt6-imageformats; fall back to a PNG of the same name if present.
        onStatusChanged: {
            if (status === Image.Error && String(source).endsWith(".webp"))
                source = Settings.asset("fox.png");
        }
    }
}
