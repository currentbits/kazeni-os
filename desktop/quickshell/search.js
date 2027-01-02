.pragma library

// How well an entry { title, sub, keywords } matches a query, or -1. Every word
// of the query must occur somewhere, in any order. Titles count for more, and whole words
// for more than beginnings: "wind" is the theme and not a screenshot of a window.
function score(entry, query) {
    const title = entry.title.toLowerCase();
    if (title === query)
        return 120;
    if (title.startsWith(query))
        return 100;
    const starts = title.split(/[\s:·\-_.]+/);
    const rest = ((entry.sub || "") + " " + (entry.keywords || "")).toLowerCase();
    let total = 90;
    for (const word of query.split(/\s+/)) {
        if (starts.includes(word))
            continue;
        if (starts.some(start => start.startsWith(word)))
            total = Math.min(total, 80);
        else if (title.includes(word))
            total = Math.min(total, 60);
        else if (rest.includes(word))
            total = Math.min(total, 30);
        else
            return -1;
    }
    return total;
}

const CATEGORIES = ["All", "Applications", "Settings", "Tools", "System"];

function results(entries, query, category, limit) {
    const scored = [];
    for (let i = 0; i < entries.length; i++) {
        const entry = entries[i];
        if (category !== "All" && entry.category !== category)
            continue;
        const match = query ? score(entry, query) : category === "All" && entry.hiddenInAll ? -1 : 1;
        if (match >= 0)
            scored.push({ entry, index: i, score: match + (entry.builtin ? 5 : 0) });
    }
    scored.sort((a, b) => (b.score - a.score) || (a.index - b.index));
    return scored.slice(0, limit).map(it => it.entry);
}

function defaultIndex(entries) {
    return entries.length && !entries[0].explicitSelection ? 0 : -1;
}

function pageIndex(current, direction, rows, count) {
    if (!count)
        return -1;
    const next = current < 0 ? 0 : current + direction * rows;
    return Math.max(0, Math.min(count - 1, next));
}

// The pages of System settings by their names there, with the words that people may look for.
const PAGES = [
    { page: "Wi-Fi", glyph: "settings", keywords: "wifi wireless network internet connection" },
    { page: "Bluetooth", glyph: "settings", keywords: "headphones pair device" },
    { page: "Audio", glyph: "volume", keywords: "sound volume speaker output" },
    { page: "Display", glyph: "desktop", keywords: "monitor screen resolution scale position mirror arrangement profiles" },
    { page: "Shortcuts", title: "Change shortcuts", glyph: "keyboard", keywords: "keys bindings hotkeys own command" },
    { page: "Keyboard & pointer", glyph: "keyboard", keywords: "and mouse touchpad gestures swipe repeat caps lock num lock speed scrolling" },
    { page: "Startup apps", glyph: "app", keywords: "autostart login sign in start" },
    { page: "Default apps", glyph: "app", keywords: "browser files terminal editor mail images video pdf open with" },
    { page: "Agents", glyph: "fleet", keywords: "mission control model client mcp permissions usage" },
    { page: "Firewall", glyph: "settings", keywords: "firewall ports network incoming ssh tailscale" },
    { page: "Printers", glyph: "settings", keywords: "printer printing queue print usb ipp airprint driver" },
    { page: "Power", glyph: "battery", keywords: "battery saver balanced performance profiles sleep suspend lid" },
    { page: "Extensions", glyph: "settings", keywords: "signed widgets queue permissions plug-ins" },
    { page: "Appearance", glyph: "palette", keywords: "theme gallery bar language wallpaper motion clipboard history images clear lock profile" },
    { page: "Keyboard & region", glyph: "keyboard", keywords: "and layout language time zone formats locale" },
    { page: "Hardware", glyph: "settings", keywords: "diagnostics drivers graphics report" },
    { page: "Updates & recovery", glyph: "update", keywords: "and upgrade checkpoint restore boot version" }
];

const KEY_NAMES = {
    "return": "Enter", "print": "Print Screen", "prior": "Page Up", "next": "Page Down",
    "left": "←", "right": "→", "up": "↑", "down": "↓",
    "mouse:272": "left button", "mouse:273": "right button", "mouse_up": "wheel up", "mouse_down": "wheel down",
    "xf86audioraisevolume": "Volume up", "xf86audiolowervolume": "Volume down", "xf86audiomute": "Mute",
    "xf86audiomicmute": "Microphone mute", "xf86monbrightnessup": "Brightness up",
    "xf86monbrightnessdown": "Brightness down", "xf86audioplay": "Play", "xf86audiopause": "Pause",
    "xf86audionext": "Next track", "xf86audioprev": "Previous track"
};
const MODIFIERS = [[64, "Super"], [4, "Ctrl"], [8, "Alt"], [1, "Shift"]];

function keyName(bind) {
    if (bind.keycode >= 10 && bind.keycode <= 18)
        return String(bind.keycode - 9);
    const key = bind.key || (bind.keycode ? "key " + bind.keycode : "");
    const known = KEY_NAMES[key.toLowerCase()];
    return known || (key.length === 1 ? key.toUpperCase() : key.replace(/^XF86/, ""));
}

// The groups in hyprland.lua and settings.lua. Only their shortcuts are known to kazeni_shortcut there.
const GROUPS = ["Desktop", "Screenshots", "Windows", "Workspaces", "Sound and screen", "Your shortcuts"];

// Turns the answer of `hyprctl -j binds` into one entry per description:
// { group, title, keys, action }. `action` is the description that kazeni_shortcut
// in hyprland.lua accepts, or "" for the user's own and when several keys do different things.
function shortcuts(binds) {
    const entries = new Map();
    for (const bind of binds) {
        if (bind.submap)
            continue;
        const modifiers = MODIFIERS.filter(m => bind.modmask & m[0]).map(m => m[1]).join("+");
        const key = keyName(bind);
        const own = !bind.description;
        const id = bind.description || modifiers + "+" + key;
        if (!entries.has(id)) {
            const parts = /^([^:]{1,40}): (.+)$/.exec(bind.description || "");
            entries.set(id, {
                group: parts ? parts[1] : "Your shortcuts",
                title: parts ? parts[2] : own ? "No description" : bind.description,
                action: parts && GROUPS.includes(parts[1]) && !bind.mouse ? bind.description : "",
                combos: new Map()
            });
        }
        const combos = entries.get(id).combos;
        combos.set(modifiers, [...(combos.get(modifiers) || []), key]);
    }
    return Array.from(entries.values(), entry => {
        let family = false;
        const keys = Array.from(entry.combos, ([modifiers, names]) => {
            let text = names.join(" or ");
            if (names.length === 9 && names.every((name, i) => name === String(i + 1)))
                text = "1 to 9";
            else if (names.length === 4 && names.every(name => "←→↑↓".includes(name)))
                text = "arrow";
            family = family || text === "1 to 9" || text === "arrow";
            return (modifiers ? modifiers + "+" : "") + text;
        }).join("  or  ");
        return { group: entry.group, title: entry.title, keys: keys, action: family ? "" : entry.action };
    });
}
