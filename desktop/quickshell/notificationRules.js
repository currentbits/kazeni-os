function appKey(name) {
    return name.trim().slice(0, 100) || "Application";
}

function groupEntries(history) {
    const groups = new Map();
    for (const entry of history) {
        if (!groups.has(entry.app))
            groups.set(entry.app, { app: entry.app, entries: [] });
        groups.get(entry.app).entries.push(entry);
    }
    return Array.from(groups.values());
}

function parseTime(value) {
    const match = /^(\d{2}):(\d{2})$/.exec(value.trim());
    if (!match || Number(match[1]) > 23 || Number(match[2]) > 59)
        return -1;
    return Number(match[1]) * 60 + Number(match[2]);
}

function inSchedule(date, start, end) {
    const minute = date.getHours() * 60 + date.getMinutes();
    if (start === end)
        return false;
    return start < end ? minute >= start && minute < end : minute >= start || minute < end;
}

function reminderTime(day, value) {
    const minute = parseTime(value);
    if (minute < 0)
        return NaN;
    const date = new Date(day);
    date.setHours(Math.floor(minute / 60), minute % 60, 0, 0);
    // A wall-clock time in a daylight saving gap does not exist.
    return date.getHours() * 60 + date.getMinutes() === minute ? date.getTime() : NaN;
}

function calendarDays(month, firstDayOfWeek) {
    const first = new Date(month.getFullYear(), month.getMonth(), 1, 12);
    const offset = (first.getDay() - firstDayOfWeek + 7) % 7;
    return Array.from({ length: 42 }, (_, index) =>
        new Date(first.getFullYear(), first.getMonth(), 1 - offset + index, 12));
}
