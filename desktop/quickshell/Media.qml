pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Services.Mpris
import "rules.js" as Rules

// The media player that the keys and the control centre act on: the one that
// plays, otherwise the one that was used last.
Singleton {
    id: root

    // A plain object, because `player` must not depend on its own last value.
    readonly property var memory: ({ last: "" })
    readonly property var player: Rules.pickPlayer(Mpris.players.values.filter(player => player.canControl), memory.last)
    onPlayerChanged: if (player) memory.last = player.dbusName
    readonly property bool playing: player !== null && player.isPlaying
    readonly property string title: player ? (player.trackTitle || player.identity || "Media player").slice(0, 200) : ""

    function toggle() {
        if (player && player.canTogglePlaying)
            player.togglePlaying();
    }

    function next() {
        if (player && player.canGoNext)
            player.next();
    }

    function previous() {
        if (player && player.canGoPrevious)
            player.previous();
    }

    function key(action) {
        if (!player) {
            Osd.show("play", "Nothing to play");
            return;
        }
        const icon = action === "next" ? "next" : action === "previous" ? "previous" : playing ? "pause" : "play";
        root[action]();
        Osd.show(icon, title);
    }
}
