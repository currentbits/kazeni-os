.pragma library

const maximum = 50;
const maximumBytes = 16 * 1024 * 1024;

function add(history, entry) {
    const duplicate = history.find(item => item.mime === entry.mime && item.data === entry.data);
    if (duplicate) {
        entry.id = duplicate.id;
        entry.pinned = duplicate.pinned;
    }
    const next = [entry, ...history.filter(item => item !== duplicate)];
    let bytes = next.reduce((total, item) => total + item.bytes, 0);
    for (let i = next.length - 1; i >= 0 && (next.length > maximum || bytes > maximumBytes); i--) {
        if (!next[i].pinned) {
            // Preserve previous entries when even evicting every unpinned item cannot fit the new one.
            if (i === 0)
                return history;
            bytes -= next[i].bytes;
            next.splice(i, 1);
        }
    }
    return next;
}
