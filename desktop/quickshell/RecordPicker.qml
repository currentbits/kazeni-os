import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Rectangle {
    id: root

    width: 390
    height: choices.implicitHeight + 32
    radius: Theme.panelRadius
    color: Theme.surface
    border.color: Theme.edge

    readonly property bool applicationSound: sound.currentIndex === 3
    readonly property bool useCamera: cameraDevice.currentIndex > 0
    readonly property bool starting: Recording.pendingRecording !== null
    property real overlayX: 1
    property real overlayY: 1
    property real overlaySize: 0.28

    Component.onCompleted: Recording.refreshCameras()

    function clamp(value, minimum, maximum) {
        return Math.max(minimum, Math.min(maximum, value));
    }

    function refreshCameras() {
        cameraDevice.currentIndex = 0;
        Recording.previewCamera("");
        Recording.refreshCameras();
    }

    function refreshStreams() {
        stream.currentIndex = 0;
        Recording.refreshPlaybackStreams();
    }

    MouseArea { anchors.fill: parent }

    ColumnLayout {
        id: choices
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.margins: 16
        spacing: 10

        KText {
            text: "Screen recording"
            font.bold: true
            font.pixelSize: 16
        }

        RowLayout {
            Layout.fillWidth: true
            KText { text: "Sound" }

            ComboBox {
                id: sound
                Layout.fillWidth: true
                Accessible.name: "Recording sound"
                model: ["Off", "System sound", "Microphone", "Application sound"]
                onActivated: {
                    if (root.applicationSound)
                        root.refreshStreams();
                }
            }
        }

        RowLayout {
            visible: root.applicationSound
            Layout.fillWidth: true

            ComboBox {
                id: stream
                Layout.fillWidth: true
                Layout.preferredWidth: 200
                Accessible.name: "Application playback stream"
                textRole: "label"
                valueRole: "id"
                model: [{ label: "Choose an app and stream", id: "" }].concat(
                    Recording.playbackStreams.map(item => ({
                        label: "#" + item.serial + "  " + item.application + " — " + item.stream,
                        id: item.id
                    })))
            }

            KButton {
                text: "Refresh"
                enabled: !Recording.loadingPlaybackStreams
                onClicked: root.refreshStreams()
            }
        }

        TextMetrics {
            id: streamLabel
            font: stream.font
            text: stream.currentText
        }

        KText {
            visible: root.applicationSound && stream.currentIndex > 0 && streamLabel.advanceWidth > stream.availableWidth
            Layout.fillWidth: true
            textFormat: Text.PlainText
            text: stream.currentText
            wrapMode: Text.Wrap
            maximumLineCount: 3
            color: Theme.muted
        }

        RowLayout {
            Layout.fillWidth: true
            KText { text: "Camera" }

            ComboBox {
                id: cameraDevice
                Layout.fillWidth: true
                Layout.preferredWidth: 200
                Accessible.name: "Recording camera"
                textRole: "label"
                valueRole: "id"
                model: [{ label: "Off", id: "" }].concat(Recording.cameras)
                enabled: !root.starting && !Recording.active && !Recording.loadingCameras
                onActivated: Recording.previewCamera(currentValue)
            }

            KButton {
                text: "Refresh"
                enabled: !root.starting && !Recording.active && !Recording.loadingCameras
                onClicked: root.refreshCameras()
            }
        }

        KText {
            Layout.fillWidth: true
            visible: !root.starting && text !== ""
            textFormat: Text.PlainText
            wrapMode: Text.WordWrap
            color: Theme.muted
            text: Recording.loadingCameras ? "Looking for cameras…"
                : Recording.cameraError ? Recording.cameraError
                : Recording.previewError ? Recording.previewError
                : Recording.cameras.length === 0 ? "No cameras found."
                : root.useCamera && !Recording.previewFrame ? "Opening the selected camera…" : ""
        }

        Rectangle {
            id: canvas
            visible: root.useCamera && !!Recording.previewFrame
            Layout.alignment: Qt.AlignHCenter
            Layout.preferredWidth: 240
            Layout.preferredHeight: 135
            color: Theme.lift
            border.color: Theme.edge
            radius: Theme.radius
            clip: true
            readonly property real maximumWidth: Math.min(width, height * 4 / 3)

            KText {
                anchors.top: parent.top
                anchors.left: parent.left
                anchors.margins: 8
                text: "Overlay placement"
                color: Theme.muted
            }

            Rectangle {
                id: thumbnail
                x: (canvas.width - width) * root.overlayX
                y: (canvas.height - height) * root.overlayY
                width: canvas.maximumWidth * root.overlaySize
                height: width * 3 / 4
                color: Theme.surface
                border.color: Theme.accent
                border.width: 1

                Image {
                    anchors.fill: parent
                    anchors.margins: 1
                    source: Recording.previewFrame
                    cache: false
                }

                MouseArea {
                    anchors.fill: parent
                    cursorShape: Qt.SizeAllCursor
                    property point pressPoint
                    property point start
                    onPressed: mouse => {
                        pressPoint = mapToItem(canvas, mouse.x, mouse.y);
                        start = Qt.point(thumbnail.x, thumbnail.y);
                    }
                    onPositionChanged: mouse => {
                        if (!pressed)
                            return;
                        const point = mapToItem(canvas, mouse.x, mouse.y);
                        root.overlayX = root.clamp((start.x + point.x - pressPoint.x)
                            / (canvas.width - thumbnail.width), 0, 1);
                        root.overlayY = root.clamp((start.y + point.y - pressPoint.y)
                            / (canvas.height - thumbnail.height), 0, 1);
                    }
                }

                Rectangle {
                    anchors.bottom: parent.bottom
                    anchors.right: parent.right
                    width: 14
                    height: 14
                    color: Theme.accent

                    MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.SizeFDiagCursor
                        property point pressPoint
                        property point start
                        property real startWidth
                        onPressed: mouse => {
                            pressPoint = mapToItem(canvas, mouse.x, mouse.y);
                            start = Qt.point(thumbnail.x, thumbnail.y);
                            startWidth = thumbnail.width;
                        }
                        onPositionChanged: mouse => {
                            if (!pressed)
                                return;
                            const point = mapToItem(canvas, mouse.x, mouse.y);
                            const distance = (point.x - pressPoint.x + (point.y - pressPoint.y) * 4 / 3) / 2;
                            root.overlaySize = root.clamp((startWidth + distance) / canvas.maximumWidth, 0.15, 0.6);
                            root.overlayX = root.clamp(start.x / (canvas.width - thumbnail.width), 0, 1);
                            root.overlayY = root.clamp(start.y / (canvas.height - thumbnail.height), 0, 1);
                        }
                    }
                }
            }
        }

        RowLayout {
            Layout.fillWidth: true
            visible: canvas.visible

            KText { text: "Left ↔ right" }
            Slider {
                Layout.fillWidth: true
                Accessible.name: "Overlay horizontal position"
                value: root.overlayX
                onMoved: root.overlayX = value
            }
            KText { text: "Top ↔ bottom" }
            Slider {
                Layout.fillWidth: true
                Accessible.name: "Overlay vertical position"
                value: root.overlayY
                onMoved: root.overlayY = value
            }
            KText { text: "Size" }
            Slider {
                Layout.fillWidth: true
                Accessible.name: "Camera overlay size"
                from: 0.15
                to: 0.6
                value: root.overlaySize
                onMoved: root.overlaySize = value
            }
        }

        Repeater {
            model: [
                { label: "Draw an area", mode: "area" },
                { label: "Record only the active window", mode: "window" },
                { label: "Record the whole monitor", mode: "screen" }
            ]
            KButton {
                required property var modelData
                text: modelData.label
                Layout.fillWidth: true
                enabled: !root.starting
                    && (!root.applicationSound || (modelData.mode === "window" && stream.currentIndex > 0
                        && !Recording.loadingPlaybackStreams))
                    && (!root.useCamera || (modelData.mode === "window" && !!Recording.previewFrame))
                opacity: enabled ? 1 : 0.45
                onClicked: Recording.record(modelData.mode,
                    ["none", "system", "microphone", "application"][sound.currentIndex], stream.currentValue,
                    cameraDevice.currentValue, [root.overlayX, root.overlayY, root.overlaySize])
            }
        }

        KText {
            Layout.fillWidth: true
            wrapMode: Text.WordWrap
            visible: !root.applicationSound
            text: sound.currentIndex === 1
                ? "System sound can include other apps, even when you record one window."
                : root.useCamera ? "Camera overlays are available for isolated window recordings."
                : "Window recording follows the window and stops when you close it."
        }

        KText {
            visible: root.applicationSound
            Layout.fillWidth: true
            wrapMode: Text.WordWrap
            text: Recording.loadingPlaybackStreams ? "Looking for playback streams…"
                : Recording.playbackError ? Recording.playbackError
                : Recording.playbackStreams.length === 0 ? "No playback streams found. Start playback and refresh."
                : "Choose sound separately from the active video window. A browser stream may include several tabs."
        }

        KButton {
            text: "Cancel"
            onClicked: Kazeni.close()
        }
    }
}
