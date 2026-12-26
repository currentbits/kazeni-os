pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Io
import "rules.js" as Rules

// Warmer colours in the evening through hyprsunset. The schedule turns the switch once
// for each day and night. A choice by hand stays until the next one, also after a restart.
Singleton {
    id: root

    readonly property int from: 20
    readonly property int until: 7
    readonly property int kelvin: 4000
    readonly property string period: Rules.period(clock.date, from, until)

    // Always called later: the saved settings arrive one by one.
    function follow() {
        if (!Settings.nightSchedule || Settings.nightPeriod === period)
            return;
        Settings.nightPeriod = period;
        Settings.nightLight = period.endsWith("night");
    }

    function setSchedule(on) {
        Settings.nightPeriod = "";
        Settings.nightSchedule = on;
    }

    onPeriodChanged: Qt.callLater(follow)
    Component.onCompleted: Qt.callLater(follow)

    Connections {
        target: Settings
        function onNightScheduleChanged() {
            Qt.callLater(root.follow);
        }
    }

    SystemClock {
        id: clock
        precision: SystemClock.Minutes
    }

    Process {
        running: Settings.nightLight && !Host.agentGuest
        command: ["setpriv", "--pdeathsig", "TERM", "hyprsunset", "--temperature", String(root.kelvin)]
    }
}
