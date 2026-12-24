import QtQuick

// Small agent status light. Breathes slowly while the agent is working,
// unless reduced motion is on.
Rectangle {
    id: root

    property color tone: Agent.tone
    property bool breathing: Agent.phase === "running" && !Agent.pausing

    implicitWidth: 7
    implicitHeight: 7
    radius: width / 2
    color: tone

    SequentialAnimation on opacity {
        running: root.visible && root.breathing && !Settings.reduceMotion
        loops: Animation.Infinite
        onRunningChanged: if (!running)
            root.opacity = 1
        NumberAnimation {
            to: 0.35
            duration: 1100
            easing.type: Easing.InOutSine
        }
        NumberAnimation {
            to: 1
            duration: 1100
            easing.type: Easing.InOutSine
        }
    }
}
