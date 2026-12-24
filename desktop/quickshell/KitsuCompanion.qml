import QtQuick

// Keep the original poses and proportions. Pivot the sprite at its feet.
Item {
    id: root

    property real size: 96
    property int restingPose: 1
    property int attentionPose: restingPose
    property bool active: true
    property bool followPointer: false
    property bool canGreet: false
    readonly property bool greeting: canGreet && active && visible && greetingTimer.running
    readonly property int pose: greeting ? 2 : (pointer.hovered ? attentionPose : restingPose)
    readonly property bool motionAllowed: active && visible && !Settings.reduceMotion

    implicitWidth: size
    implicitHeight: size

    function greet() {
        if (!canGreet || !active || !visible)
            return;
        greetingTimer.restart();
        if (motionAllowed)
            settle.restart();
    }

    onCanGreetChanged: if (!canGreet) greetingTimer.stop()
    onVisibleChanged: if (!visible) greetingTimer.stop()
    onActiveChanged: if (!active) greetingTimer.stop()
    onRestingPoseChanged: if (motionAllowed) settle.restart()

    HoverHandler {
        id: pointer
        enabled: root.followPointer && root.active && root.visible
        cursorShape: Qt.PointingHandCursor
    }

    Timer {
        id: greetingTimer
        interval: 1800
    }

    FoxSprite {
        id: sprite
        readonly property real horizontal: pointer.hovered && root.width > 0
            ? Math.max(-1, Math.min(1, 2 * pointer.point.position.x / root.width - 1))
            : 0
        readonly property bool breathing: root.motionAllowed && root.pose === 1 && !pointer.hovered
        property real lean: root.motionAllowed ? horizontal : 0
        property real lift: root.motionAllowed && pointer.hovered ? -root.size * 0.02 : 0
        property real breathScale: 1
        property real reactionLift: 0

        size: root.size
        pose: root.pose
        transformOrigin: Item.Bottom
        x: root.motionAllowed ? lean * size * 0.012 : 0
        y: root.motionAllowed ? lift + reactionLift : 0
        rotation: root.motionAllowed ? lean * 1.8 : 0
        scale: root.motionAllowed ? breathScale : 1

        Behavior on lean {
            enabled: root.motionAllowed
            NumberAnimation { duration: 180; easing.type: Easing.OutCubic }
        }

        Behavior on lift {
            enabled: root.motionAllowed
            NumberAnimation { duration: 220; easing.type: Easing.OutCubic }
        }

        onBreathingChanged: {
            if (!breathing) {
                breathe.stop();
                breathScale = 1;
            }
        }
    }

    onMotionAllowedChanged: {
        if (!motionAllowed) {
            settle.stop();
            sprite.reactionLift = 0;
        }
    }

    Timer {
        running: sprite.breathing
        repeat: true
        interval: 4600
        onTriggered: breathe.restart()
    }

    SequentialAnimation {
        id: breathe
        NumberAnimation {
            target: sprite
            property: "breathScale"
            to: 1.016
            duration: 1050
            easing.type: Easing.InOutSine
        }
        NumberAnimation {
            target: sprite
            property: "breathScale"
            to: 1
            duration: 1250
            easing.type: Easing.InOutSine
        }
    }

    SequentialAnimation {
        id: settle
        NumberAnimation {
            target: sprite
            property: "reactionLift"
            to: -root.size * (root.pose === 2 ? 0.048 : 0.026)
            duration: 150
            easing.type: Easing.OutCubic
        }
        NumberAnimation {
            target: sprite
            property: "reactionLift"
            to: 0
            duration: 330
            easing.type: Easing.InOutSine
        }
    }
}
