pragma Singleton

import QtQuick
import Quickshell
import "DockLogic.js" as Logic

Singleton {
    id: root

    Loader {
        id: overview
        active: DockSettings.enabled
        sourceComponent: OverviewModel {}
    }

    function desktopEntry(id) {
        if (!id)
            return null;
        return DesktopEntries.byId(id)
            || (typeof DesktopEntries.heuristicLookup === "function" ? DesktopEntries.heuristicLookup(id) : null);
    }

    readonly property var windows: {
        if (!overview.item)
            return [];
        const displays = new Map(overview.item.workspaces.map(workspace => [workspace.id, workspace.monitor]));
        const pinnedIds = new Map();
        for (const id of DockSettings.pinned) {
            const entry = desktopEntry(id);
            if (entry)
                pinnedIds.set(entry.id, id);
        }
        return overview.item.windows.map(window => {
            const entry = desktopEntry(window.appId);
            const id = entry ? pinnedIds.get(entry.id) || entry.id : "";
            return Object.assign({}, window, { id: id, screen: displays.get(window.workspace) || "" });
        });
    }

    function entries(screen) {
        if (!DockSettings.enabled)
            return [];
        return Logic.groups(windows, DockSettings.pinned, screen).map(group => {
            const entry = desktopEntry(group.id);
            group.label = (entry && entry.name) || group.title || group.appId || "Window";
            group.icon = entry && entry.icon ? Quickshell.iconPath(entry.icon, true) : "";
            if (!group.icon && group.local.length)
                group.icon = group.local[0].icon;
            group.focused = group.local.some(window => window.focused);
            group.launchable = !!entry;
            return group;
        });
    }

    function activate(group) {
        if (!DockSettings.enabled || !overview.item)
            return;
        const window = Logic.focusTarget(group);
        if (window) {
            overview.item.focusWindow(window.address);
            return;
        }
        const entry = desktopEntry(group.id);
        if (!entry)
            return;
        if (entry.runInTerminal) {
            const directory = entry.workingDirectory ? ["--working-directory=" + entry.workingDirectory] : [];
            Kazeni.run(["foot"].concat(directory, ["--"], Array.prototype.slice.call(entry.command)));
        } else {
            entry.execute();
        }
    }
}
