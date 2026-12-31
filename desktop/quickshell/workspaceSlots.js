.pragma library

// Numbers on screen are local to an output. Hyprland IDs are global. Reserve
// empty slots too, otherwise opening a window on B can renumber the bar on A.
function valid(id) {
    return Number.isInteger(id) && id > 0 && id <= 10000;
}

function assign(previous, monitors, workspaces) {
    const rows = monitors.map(name => ({ name: name, ids: [] }));
    const owners = new Map();
    for (const ws of workspaces) {
        if (valid(ws.id))
            owners.set(ws.id, ws.monitor);
    }
    const used = new Set(owners.keys());
    const claimed = new Set();
    // Keep occupied slots on their output. When an output disappears,
    // a migrated workspace takes a free slot on its new output.
    for (const row of rows) {
        const old = previous.find(r => r.name === row.name);
        if (!old)
            continue;
        old.ids.forEach((id, i) => {
            // Quickshell announces a newly created workspace before its
            // monitor is known. Keep its reservation until ownership arrives.
            const owner = owners.get(id);
            if ((owner === row.name || owner === "") && !claimed.has(id)) {
                row.ids[i] = id;
                claimed.add(id);
            }
        });
    }
    for (const row of rows) {
        const ids = row.ids;
        let next = 0;
        for (const id of Array.from(owners.keys()).sort((a, b) => a - b)) {
            if (owners.get(id) !== row.name || claimed.has(id))
                continue;
            while (ids[next])
                next++;
            ids[next++] = id;
            claimed.add(id);
        }
    }
    // Reserve the first ten number keys before allocating new IDs. Reuse
    // vacant reservations unless Hyprland has given the ID to another output.
    for (const row of rows) {
        const old = previous.find(r => r.name === row.name);
        for (let i = 0; old && i < 10; i++) {
            const id = old.ids[i];
            if (!row.ids[i] && valid(id) && !used.has(id)) {
                row.ids[i] = id;
                used.add(id);
            }
        }
    }
    let free = 1;
    for (const row of rows) {
        for (let i = 0; i < Math.max(10, row.ids.length); i++) {
            if (row.ids[i])
                continue;
            while (used.has(free))
                free++;
            if (valid(free)) {
                row.ids[i] = free;
                used.add(free++);
            }
        }
    }
    return rows;
}

function visible(ids, active, occupied) {
    const count = Math.max(4, ids.indexOf(active) + 1, ...occupied.map(id => ids.indexOf(id) + 1));
    return ids.slice(0, count).filter(valid);
}

function cycle(ids, active, delta) {
    const index = ids.indexOf(active);
    if (index < 0 || !delta || ids.length < 2)
        return 0;
    return ids[(index + (delta > 0 ? -1 : 1) + ids.length) % ids.length];
}

function validLayout(value) {
    return value === "dwindle" || value === "scrolling" || value === "floating";
}

function workspaceName(value) {
    if (typeof value !== "string" || value.length > 64 || /[\u0000-\u001f\u007f-\u009f]/.test(value))
        return null;
    // Reject unpaired UTF-16 surrogates, which the Lua JSON reader cannot decode.
    try {
        encodeURIComponent(value);
        return value;
    } catch (_) {
        return null;
    }
}

function workspacePreferences(value) {
    const details = {};
    for (const [key, entry] of Object.entries(value?.details || {})) {
        const id = Number(key);
        if (!valid(id) || String(id) !== key || !entry)
            continue;
        const name = workspaceName(entry.name);
        const layout = entry.layout;
        if ((name || validLayout(layout)) && Object.keys(details).length < 256) {
            details[id] = {};
            if (name)
                details[id].name = name;
            if (validLayout(layout))
                details[id].layout = layout;
        }
    }
    const order = Array.isArray(value?.order) ? [...new Set(value.order.filter(valid))] : [];
    return { details: details, order: order };
}

// Visual order leaves shortcut numbers and monitor ownership intact.
function ordered(ids, order) {
    const available = new Set(ids.filter(valid));
    const first = order.filter(id => available.delete(id));
    return first.concat([...available]);
}

function reorder(order, visible, id, step) {
    const index = visible.indexOf(id);
    const other = index + step;
    if (index < 0 || Math.abs(step) !== 1 || other < 0 || other >= visible.length)
        return null;
    const updated = visible.slice();
    [updated[index], updated[other]] = [updated[other], updated[index]];
    return updated.concat(order.filter(n => !visible.includes(n)));
}
