function pins(value) {
    if (!Array.isArray(value))
        return [];
    return Array.from(new Set(value.filter(id => typeof id === "string" && id.length > 0))).slice(0, 64);
}

function reorder(order, source, target) {
    const from = order.indexOf(source);
    const to = order.indexOf(target);
    if (from < 0 || to < 0 || from === to)
        return order;
    const updated = order.slice();
    updated.splice(from, 1);
    updated.splice(to, 0, source);
    return updated;
}

function groups(windows, order, screen) {
    const byKey = new Map(order.map(id => ["desktop:" + id, {
        key: "desktop:" + id, id: id, appId: id, pinned: true, local: [], remote: []
    }]));
    for (const window of windows) {
        const key = window.id ? "desktop:" + window.id
            : window.appId ? "class:" + window.appId.toLowerCase() : "window:" + window.address;
        if (!byKey.has(key)) {
            if (window.screen !== screen)
                continue;
            byKey.set(key, {
                key: key, id: window.id, appId: window.appId, title: window.title,
                pinned: false, local: [], remote: []
            });
        }
        const group = byKey.get(key);
        if (window.screen === screen)
            group.local.push(window);
        else if (group.pinned && window.screen)
            group.remote.push(window);
    }
    return Array.from(byKey.values());
}

function focusTarget(group) {
    const candidates = group.local.length ? group.local : group.remote;
    if (!candidates.length)
        return null;
    const ranked = candidates.slice().sort((a, b) => a.recency - b.recency);
    return ranked.find(window => window.focused) || ranked[0];
}
