.pragma library

// Small decisions of the services, without Qt, so that tests can run them.

// nmcli reports the software switch as enabled even without a Wi-Fi adapter.
function wifiState(status) {
    switch (status.trim()) {
    case "enabled:enabled": return "on";
    case "enabled:disabled": return "off";
    case "disabled:enabled":
    case "disabled:disabled": return "blocked";
    default: return "unavailable";
    }
}

// Brightness: `raw` is what the panel uses, from 0 to `maximum`. `level` from 0 to 1
// follows how bright the light looks. The lowest step is 1% of the light.
function brightnessLevel(raw, maximum) {
    return Math.sqrt(raw / maximum);
}

function brightnessRaw(level, maximum) {
    const lowest = Math.max(1, Math.ceil(maximum / 100));
    return Math.max(lowest, Math.min(maximum, Math.round(Math.max(0, level) ** 2 * maximum)));
}

// Each key press changes the raw value, also on a panel with few steps.
function brightnessStep(raw, maximum, presses) {
    const direction = Math.sign(presses);
    const lowest = brightnessRaw(0, maximum);
    for (let i = 0; i < Math.abs(presses); i++) {
        const next = brightnessRaw(brightnessLevel(raw, maximum) + direction * 0.05, maximum);
        if (direction > 0)
            raw = Math.min(maximum, Math.max(next, raw + 1));
        else if (raw > lowest)
            raw = Math.max(lowest, Math.min(next, raw - 1));
    }
    return raw;
}

// The player for the keys: one that plays, otherwise the one used last, otherwise the first.
// If several play, the one used last wins.
function pickPlayer(players, last) {
    const playing = players.filter(player => player.isPlaying);
    const candidates = playing.length ? playing : players;
    return candidates.find(player => player.dbusName === last) || candidates[0] || null;
}

// Names the day or night that `date` belongs to, for example "2026-12-24 night".
// A night keeps the date of its evening.
function period(date, from, until) {
    const start = new Date(date.getTime());
    const hour = start.getHours();
    if (hour < until)
        start.setDate(start.getDate() - 1);
    return [start.getFullYear(), start.getMonth() + 1, start.getDate()].join("-")
        + (hour >= from || hour < until ? " night" : " day");
}
