function fieldCount(text) {
    // Count member separators outside strings, including escaped strings.
    return text.replace(/"(?:[^"\\]|\\.)*"/g, "").split(":").length - 1;
}

function parse(text) {
    if (text.length > 4096)
        return null;
    try {
        const value = JSON.parse(text);
        // JSON.parse collapses duplicate members. Refuse ambiguous snapshots.
        return fieldCount(text) === fieldCount(JSON.stringify(value)) ? value : null;
    } catch (_) {
        return null;
    }
}

function hasFields(value, fields) {
    return value !== null && typeof value === "object" && !Array.isArray(value)
        && Object.keys(value).length === fields.length
        && fields.every(key => Object.prototype.hasOwnProperty.call(value, key));
}

function hexColor(value) {
    return typeof value === "string" && value.length === 7 && /^#[0-9a-f]{6}$/.test(value);
}

function linearChannel(color, start) {
    const channel = parseInt(color.slice(start, start + 2), 16) / 255;
    return channel <= 0.04045 ? channel / 12.92 : Math.pow((channel + 0.055) / 1.055, 2.4);
}

function luminance(color) {
    return 0.2126 * linearChannel(color, 1)
        + 0.7152 * linearChannel(color, 3)
        + 0.0722 * linearChannel(color, 5);
}

function validPalette(value, stock) {
    if (!hasFields(value, ["base", "accent"]) || !hexColor(value.base) || !hexColor(value.accent))
        return false;
    const base = luminance(value.base);
    return base <= 0.08 && [value.accent, stock.text, stock.muted, stock.mint].every(color => {
        const foreground = luminance(color);
        return (Math.max(base, foreground) + 0.05) / (Math.min(base, foreground) + 0.05) >= 4.5;
    });
}

function defaultBar() {
    return ["clock", "queue"];
}

function validBar(value) {
    if (!Array.isArray(value) || value.length > 3)
        return false;
    const items = new Set(value);
    return items.size === value.length && Array.from(items).every(item => ["clock", "load", "queue"].includes(item));
}

function sameBar(a, b) {
    return a === b || (Array.isArray(a) && Array.isArray(b)
        && a.length === b.length && a.every((item, i) => item === b[i]));
}

function validSnapshot(value, palettes) {
    const fields = ["theme", "wallpaper", "showKitsu", "reduceMotion", "palette"];
    if (!hasFields(value, fields) && !(hasFields(value, [...fields, "bar"]) && validBar(value.bar)))
        return false;
    const names = Object.keys(palettes);
    return names.includes(value.theme) && (value.wallpaper === "Theme" || names.includes(value.wallpaper))
        && typeof value.showKitsu === "boolean" && typeof value.reduceMotion === "boolean"
        && (value.palette === null || validPalette(value.palette, palettes[value.theme]));
}

function sameSnapshot(a, b) {
    return a.theme === b.theme && a.wallpaper === b.wallpaper && a.showKitsu === b.showKitsu
        && a.reduceMotion === b.reduceMotion && sameBar(a.bar, b.bar)
        && (a.palette === b.palette
            || (a.palette !== null && b.palette !== null
                && a.palette.base === b.palette.base && a.palette.accent === b.palette.accent));
}

// Old v1 clients have no bar field. Their edits leave the current bar alone.
function withBar(snapshot, bar) {
    return snapshot.bar === undefined ? Object.assign({bar}, snapshot) : snapshot;
}

function validUndo(value, palettes) {
    return hasFields(value, ["before", "applied"])
        && validSnapshot(value.before, palettes) && validSnapshot(value.applied, palettes)
        && !sameSnapshot(value.before, value.applied);
}
