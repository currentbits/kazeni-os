import QtQuick
import Quickshell
import Quickshell.Hyprland

// Live window and workspace data for the overview, read from Quickshell's
// Hyprland IPC objects. Nothing here captures window contents: tiles are
// composed from geometry, titles and application icons only.
//
// The functions between the PURE markers use no QML or Quickshell API so
// tests/test_desktop_overview.py can run them under Node.
QtObject {
    id: root

    // Quickshell only exposes Hyprland data inside a Hyprland session.
    readonly property bool available: (Quickshell.env("HYPRLAND_INSTANCE_SIGNATURE") || "") !== ""

    // Bumped after each IPC refresh so geometry bindings re-evaluate even
    // when Quickshell reuses the same lastIpcObject.
    property int revision: 0

    readonly property int focusedWorkspace: Hyprland.focusedWorkspace ? Hyprland.focusedWorkspace.id : 1
    readonly property string focusedAddress: Hyprland.activeToplevel ? normaliseAddress(Hyprland.activeToplevel.address) : ""

    // [{ address, title, appId, icon, workspace, x, y, w, h, placed, floating,
    //    fullscreen, focused, recency }]
    readonly property var windows: {
        revision;
        if (!available)
            return [];
        const out = [];
        const all = Hyprland.toplevels ? Hyprland.toplevels.values : [];
        for (let i = 0; i < all.length; i++) {
            const t = all[i];
            const ipc = t.lastIpcObject || {};
            const address = normaliseAddress(t.address || ipc.address);
            if (address === "")
                continue;
            const wsId = t.workspace ? t.workspace.id : (ipc.workspace ? ipc.workspace.id : 0);
            // Special (scratchpad) workspaces have negative ids; they are not
            // part of the spatial overview.
            if (!validWorkspace(wsId))
                continue;
            if (ipc.mapped === false || ipc.hidden === true)
                continue;
            const appId = String((t.wayland && t.wayland.appId) || ipc["class"] || ipc.initialClass || "");
            const at = ipc.at || [];
            const size = ipc.size || [];
            const placed = at.length === 2 && size.length === 2 && size[0] > 0 && size[1] > 0;
            out.push({
                address: address,
                title: Kazeni.presenting ? "" : String(t.title || ipc.title || ""),
                appId: appId,
                icon: iconFor(appId),
                workspace: wsId,
                x: placed ? at[0] : 0,
                y: placed ? at[1] : 0,
                w: placed ? size[0] : 0,
                h: placed ? size[1] : 0,
                placed: placed,
                floating: ipc.floating === true,
                pinned: ipc.pinned === true,
                fullscreen: !!ipc.fullscreen,
                focused: address === focusedAddress,
                recency: typeof ipc.focusHistoryID === "number" ? ipc.focusHistoryID : 1000 + i
            });
        }
        return out;
    }

    readonly property var monitorNames: {
        revision;
        const list = Hyprland.monitors ? Hyprland.monitors.values : [];
        return list.map(m => String(m.name || "")).filter(name => name !== "");
    }
    readonly property bool multipleMonitors: monitorNames.length > 1

    // The strip and keyboard navigation share this order.
    readonly property var workspaces: {
        revision;
        const known = [];
        const list = Hyprland.workspaces ? Hyprland.workspaces.values : [];
        for (let i = 0; i < list.length; i++) {
            const ws = list[i];
            if (!validWorkspace(ws.id))
                continue;
            const monitor = ws.monitor;
            known.push({
                id: ws.id,
                name: String(ws.name || ws.id),
                nativeLayout: ws.lastIpcObject?.tiledLayout,
                monitor: monitor ? String(monitor.name || "") : "",
                box: monitorBox(monitor),
                active: !!(monitor && monitor.activeWorkspace && monitor.activeWorkspace.id === ws.id)
            });
        }
        const focused = Hyprland.focusedMonitor;
        const preferences = WorkspacePreferences.record;
        // A named or configured workspace remains reachable when its last
        // window closes. On several outputs use the slot map for ownership.
        const existing = new Set(known.map(ws => ws.id));
        const used = windows.map(w => w.workspace);
        const unknown = new Set(used.filter(id => !existing.has(id)));
        for (const key of Object.keys(preferences.details)) {
            const id = Number(key);
            if (existing.has(id) || unknown.has(id))
                continue;
            const row = WorkspaceMap.rows.find(r => r.ids.includes(id));
            if (multipleMonitors && (!row || row.name !== focused?.name))
                continue;
            const monitor = row ? Hyprland.monitors.values.find(m => m.name === row.name) : focused;
            known.push({ id: id, name: String(id), monitor: monitor ? monitor.name : "",
                         box: monitorBox(monitor), active: false });
        }
        const cards = workspaceCards(known, used, focusedWorkspace, monitorNames,
                              focused ? String(focused.name || "") : "", monitorBox(focused), WorkspaceMap.rows);
        const knownById = new Map(known.map(ws => [ws.id, ws]));
        return orderedCards(cards, preferences.order).map(ws => {
            const detail = preferences.details[ws.id];
            const ids = WorkspaceMap.idsFor(ws.monitor);
            return Object.assign(ws, { name: detail?.name || ws.name,
                number: multipleMonitors ? ids.indexOf(ws.id) + 1 : ws.id,
                layout: detail?.layout || (knownById.get(ws.id)?.nativeLayout === "scrolling" ? "scrolling" : "dwindle") });
        });
    }

    // Logical monitor rectangle, matching the coordinate space of window
    // `at` and `size` in Hyprland's client list.
    function monitorBox(m) {
        if (!m)
            return null;
        const ipc = m.lastIpcObject || {};
        const scale = (m.scale || ipc.scale || 1);
        let w = (m.width || ipc.width || 0) / scale;
        let h = (m.height || ipc.height || 0) / scale;
        if ((ipc.transform || 0) % 2 === 1) {
            const s = w;
            w = h;
            h = s;
        }
        if (w <= 0 || h <= 0)
            return null;
        return { x: m.x !== undefined ? m.x : (ipc.x || 0), y: m.y !== undefined ? m.y : (ipc.y || 0), w: w, h: h };
    }

    property var iconCache: ({})
    function iconFor(appId) {
        if (appId === "")
            return "";
        if (iconCache[appId] !== undefined)
            return iconCache[appId];
        let source = "";
        const entry = (typeof DesktopEntries.heuristicLookup === "function") ? DesktopEntries.heuristicLookup(appId) : DesktopEntries.byId(appId);
        if (entry && entry.icon)
            source = Quickshell.iconPath(entry.icon, true);
        if (source === "")
            source = Quickshell.iconPath(appId, true);
        if (source === "")
            source = Quickshell.iconPath(appId.toLowerCase(), true);
        iconCache[appId] = source;
        return source;
    }

    function appName(appId) {
        if (appId === "")
            return "";
        const entry = (typeof DesktopEntries.heuristicLookup === "function") ? DesktopEntries.heuristicLookup(appId) : null;
        return entry && entry.name ? String(entry.name) : appId;
    }

    function refresh() {
        if (!available)
            return;
        Hyprland.refreshMonitors();
        Hyprland.refreshWorkspaces();
        Hyprland.refreshToplevels();
        settle.restart();
    }

    // Actions. Every argument is validated before it reaches the Hyprland
    // socket; nothing is passed to a shell.
    function focusWindow(address) {
        const hex = normaliseAddress(address);
        if (hex === "")
            return false;
        Hyprland.dispatch(`hl.dsp.focus({ window = "address:0x${hex}" })`);
        return true;
    }

    function switchWorkspace(id) {
        if (!validWorkspace(id))
            return false;
        Hyprland.dispatch(`hl.dsp.focus({ workspace = ${id} })`);
        return true;
    }

    function moveWindow(address, id) {
        const hex = normaliseAddress(address);
        if (hex === "" || !validWorkspace(id) || !windows.some(w => w.address === hex && w.workspace !== id))
            return false;
        Hyprland.dispatch(`hl.dsp.window.move({ workspace = ${id}, window = "address:0x${hex}", follow = false })`);
        refresh();
        return true;
    }

    function closeWindow(address) {
        const hex = normaliseAddress(address);
        if (!hex || !windows.some(w => w.address === hex))
            return;
        Hyprland.dispatch(`kazeni_overview_close("${hex}")`);
    }

    function canSwap(a, b) {
        return a && b && a.address !== b.address && a.workspace === b.workspace
            && a.floating === b.floating && !a.fullscreen && !b.fullscreen && !a.pinned && !b.pinned;
    }

    function swapWindows(address, target) {
        const a = normaliseAddress(address);
        const b = normaliseAddress(target);
        if (!a || !b || !canSwap(windows.find(w => w.address === a), windows.find(w => w.address === b)))
            return;
        Hyprland.dispatch(`kazeni_overview_swap("${a}", "${b}")`);
        debounce.restart();
    }

    property Connections preferencesChanged: Connections {
        target: WorkspacePreferences
        function onRecordChanged() { root.debounce.restart(); }
    }

    property Timer settle: Timer {
        // IPC replies arrive asynchronously; re-evaluate once they land.
        interval: 90
        onTriggered: root.revision++
    }

    property Timer debounce: Timer {
        interval: 60
        onTriggered: root.refresh()
    }

    property Connections events: Connections {
        target: Hyprland
        function onRawEvent(event) {
            // Geometry is only in the client list, so re-read it whenever
            // windows open, close, move, resize or change workspace.
            root.debounce.restart();
        }
    }

    Component.onCompleted: refresh()

    // PURE BEGIN
    function normaliseAddress(value) {
        const s = String(value === undefined || value === null ? "" : value).trim().replace(/^0x/i, "");
        return /^[0-9a-fA-F]{1,16}$/.test(s) ? s.toLowerCase() : "";
    }

    function validWorkspace(id) {
        return typeof id === "number" && Number.isInteger(id) && id >= 1 && id <= 10000;
    }

    function workspaceIds(existing, used, focused) {
        const set = {};
        const add = id => {
            if (validWorkspace(id))
                set[id] = true;
        };
        add(1);
        add(focused);
        existing.forEach(add);
        used.forEach(add);
        const ids = Object.keys(set).map(Number).sort((a, b) => a - b);
        let next = 1;
        while (set[next])
            next++;
        if (validWorkspace(next))
            ids.push(next);
        return ids.sort((a, b) => a - b);
    }

    function orderedCards(cards, saved) {
        // Qt can reorder equal sort keys. Give every unsaved card a distinct
        // rank in the original slot order, after the user's saved positions.
        if (!saved.length)
            return cards;
        const order = new Map(saved.map((id, i) => [id, i]));
        const groups = [...new Set(cards.map(ws => ws.monitor))];
        cards.forEach((card, i) => {
            if (!order.has(card.id))
                order.set(card.id, saved.length + i);
        });
        return cards.sort((a, b) => groups.indexOf(a.monitor) - groups.indexOf(b.monitor)
                    || order.get(a.id) - order.get(b.id));
    }

    function workspaceCards(known, used, focusedId, monitors, focusedMonitor, focusedBox, rows) {
        const byId = new Map(known.map(ws => [ws.id, ws]));
        const counts = new Map();
        used.forEach(id => counts.set(id, (counts.get(id) || 0) + 1));
        let ids = workspaceIds(known.map(ws => ws.id), used, focusedId);
        const slots = new Map((rows || []).map(row => [row.name, row.ids]));
        const local = monitors.length > 1 && slots.get(focusedMonitor);
        if (local) {
            // The empty preview must agree with the focused bar even when
            // another display has reserved a smaller global ID.
            ids = ids.filter(id => byId.has(id) || counts.has(id) || id === focusedId);
            const next = local.find(id => validWorkspace(id) && !ids.includes(id));
            if (next)
                ids.push(next);
        }
        const focus = monitors.includes(focusedMonitor) ? focusedMonitor : "";
        const cards = ids.map(id => {
            const ws = byId.get(id);
            const count = counts.get(id) || 0;
            const attached = ws && monitors.includes(ws.monitor);
            // Empty synthetic slots are offered on the focused display. An
            // occupied workspace with missing IPC data has unknown ownership.
            const onFocus = focus !== "" && (id === focusedId || (!ws && count === 0));
            const monitor = attached ? ws.monitor : (onFocus ? focus : "");
            const number = local && slots.has(monitor) ? slots.get(monitor).indexOf(id) + 1 : 0;
            return {
                id: id,
                name: ws && ws.name !== String(id) ? ws.name : String(number || id),
                monitor: monitor,
                box: attached ? ws.box : (onFocus ? focusedBox : null),
                active: (attached && ws.active) || id === focusedId,
                count: count
            };
        });
        if (monitors.length <= 1)
            return cards;
        const order = monitors.filter(name => name !== focus).sort();
        if (focus !== "")
            order.unshift(focus);
        order.push("");
        function rank(card) {
            const ids = local && slots.get(card.monitor);
            const index = ids ? ids.indexOf(card.id) : -1;
            return index < 0 ? 10000 + card.id : index;
        }
        return cards.sort((a, b) => order.indexOf(a.monitor) - order.indexOf(b.monitor) || rank(a) - rank(b));
    }

    // Place windows into an area of width x height. With a known monitor box
    // the real arrangement is kept (uniformly scaled and centred); windows
    // without geometry are arranged in a grid. Returns rects in input order.
    function layout(wins, box, width, height, minSize, fitAll) {
        const min = minSize || 56;
        if (wins.length === 0 || width <= 0 || height <= 0)
            return [];
        const placed = wins.filter(w => w.placed);
        let frame = box;
        if ((!frame || fitAll) && placed.length > 0) {
            const bounds = frame ? placed.concat([frame]) : placed;
            const x0 = Math.min(...bounds.map(w => w.x));
            const y0 = Math.min(...bounds.map(w => w.y));
            const x1 = Math.max(...bounds.map(w => w.x + w.w));
            const y1 = Math.max(...bounds.map(w => w.y + w.h));
            frame = { x: x0, y: y0, w: x1 - x0, h: y1 - y0 };
        }
        if (frame && placed.length === wins.length) {
            const s = Math.min(width / frame.w, height / frame.h);
            const ox = (width - frame.w * s) / 2;
            const oy = (height - frame.h * s) / 2;
            return wins.map(w => {
                const rw = Math.min(width, Math.max(fitAll ? Math.min(min, 24) : min, w.w * s));
                const rh = Math.min(height, Math.max(fitAll ? Math.min(min * 0.75, 24) : min * 0.75, w.h * s));
                const rx = Math.min(Math.max(0, ox + (w.x - frame.x) * s), width - rw);
                const ry = Math.min(Math.max(0, oy + (w.y - frame.y) * s), height - rh);
                return { x: Math.round(rx), y: Math.round(ry), w: Math.round(rw), h: Math.round(rh) };
            });
        }
        const cols = Math.ceil(Math.sqrt(wins.length * width / height));
        const rows = Math.ceil(wins.length / cols);
        const gap = 12;
        const cw = (width - gap * (cols - 1)) / cols;
        const ch = (height - gap * (rows - 1)) / rows;
        return wins.map((w, i) => ({
            x: Math.round((i % cols) * (cw + gap)),
            y: Math.round(Math.floor(i / cols) * (ch + gap)),
            w: Math.round(cw),
            h: Math.round(ch)
        }));
    }

    // Index of the nearest rect from `from` in direction "left", "right",
    // "up" or "down", or -1. Distance favours the travel axis.
    function neighbour(rects, from, direction) {
        if (from < 0 || from >= rects.length)
            return rects.length > 0 ? 0 : -1;
        const c = r => ({ x: r.x + r.w / 2, y: r.y + r.h / 2 });
        const a = c(rects[from]);
        let best = -1;
        let bestScore = Infinity;
        for (let i = 0; i < rects.length; i++) {
            if (i === from)
                continue;
            const b = c(rects[i]);
            const dx = b.x - a.x;
            const dy = b.y - a.y;
            let along, across;
            if (direction === "left") { along = -dx; across = dy; }
            else if (direction === "right") { along = dx; across = dy; }
            else if (direction === "up") { along = -dy; across = dx; }
            else { along = dy; across = dx; }
            if (along <= 1)
                continue;
            // Accept a target that shares the cross axis, or that lies more
            // in the travel direction than across it.
            const r = rects[i], o = rects[from];
            const horizontal = direction === "left" || direction === "right";
            const overlap = horizontal ? Math.min(r.y + r.h, o.y + o.h) - Math.max(r.y, o.y) > 0 : Math.min(r.x + r.w, o.x + o.w) - Math.max(r.x, o.x) > 0;
            if (!overlap && along < Math.abs(across))
                continue;
            const score = along + 2 * Math.abs(across);
            if (score < bestScore) {
                bestScore = score;
                best = i;
            }
        }
        return best;
    }

    // Reading order (top-to-bottom, then left-to-right) for Tab cycling.
    function readingOrder(rects) {
        return rects.map((r, i) => i).sort((i, j) => {
            const a = rects[i], b = rects[j];
            if (Math.abs(a.y - b.y) > Math.min(a.h, b.h) / 2)
                return a.y - b.y;
            return a.x - b.x || i - j;
        });
    }
    // PURE END
}
