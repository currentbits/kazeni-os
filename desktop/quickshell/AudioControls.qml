import QtQuick
import QtQuick.Layouts

ColumnLayout {
    spacing: 8

    RowLayout {
        Layout.fillWidth: true
        spacing: 10

        BarButton {
            activeFocusOnTab: true
            label: Volume.muted ? "Unmute" : "Mute"
            enabled: Volume.ready
            onClicked: Volume.toggleMute()

            Icon {
                name: Volume.muted ? "mute" : "volume"
                size: 16
                color: Volume.ready ? Theme.text : Theme.muted
            }
        }
        KSlider {
            Layout.fillWidth: true
            visible: Volume.ready
            label: "Volume"
            value: Volume.volume
            onMoved: v => Volume.set(v)
        }
        KText {
            visible: Volume.ready
            Layout.preferredWidth: 40
            horizontalAlignment: Text.AlignRight
            font.family: Theme.mono
            text: Math.round(Volume.volume * 100) + "%"
        }
        KText {
            visible: !Volume.ready
            Layout.fillWidth: true
            color: Theme.muted
            text: "No audio output"
        }
        BarButton {
            activeFocusOnTab: true
            visible: Volume.microphoneReady
            label: Volume.microphoneMuted ? "Unmute the microphone" : "Mute the microphone"
            onClicked: Volume.toggleMicrophone()

            Icon {
                name: Volume.microphoneMuted ? "microphoneOff" : "microphone"
                size: 16
                color: Volume.microphoneMuted ? Theme.muted : Theme.text
            }
        }
    }
    KButton {
        Layout.fillWidth: true
        text: "Audio devices and applications"
        onClicked: Kazeni.run(["pavucontrol"])
    }
}
