pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Hyprland
import "desktopProfile.js" as Profile

// Shell-wide UI state and the real desktop actions used by the bar,
// launcher, IPC handler and global shortcuts.
Singleton {
    id: root

    // "" | "launcher" | "settings" | "kitsu" | "notifications" | "agents" | "overview"
    //    | "clipboard" | "shortcuts" | "calendar" | "network" | "audio" | "bluetooth" | "share" | "record"
    //    | "scratchpad" | "review"
    property string panel: ""
    // Connector name (e.g. DP-1) of the screen that shows the panel.
    property string screenName: ""
    // Presentation lasts only for this session. Keep the saved quiet hours intact.
    property bool presenting: false
    property int previewGeneration: 0

    Connections {
        target: Quickshell
        function onScreensChanged() {
            if (root.panel && !root.screenExists(root.screenName))
                root.close();
        }
    }

    Connections {
        target: Host
        function onOwnerDesktopChanged() {
            if (!Host.ownerDesktop)
                root.cancelDesktopPreview();
        }
    }

    function screenExists(name) {
        const screens = Quickshell.screens;
        for (let i = 0; i < screens.length; i++)
            if (screens[i].name === name)
                return true;
        return false;
    }

    function focusedScreenName() {
        const m = Hyprland.focusedMonitor;
        if (m && screenExists(m.name))
            return m.name;
        const screens = Quickshell.screens;
        return screens.length > 0 ? screens[0].name : "";
    }

    function open(name, screen) {
        root.screenName = (screen && screenExists(screen)) ? screen : focusedScreenName();
        root.panel = name;
    }

    // Switch to another panel on the screen already in use.
    function reopen(name) {
        open(name, root.screenName);
    }

    function toggle(name, screen) {
        if (root.panel === name)
            close();
        else
            open(name, screen);
    }

    function close() {
        root.panel = "";
    }

    function run(command) {
        close();
        Quickshell.execDetached(command);
    }

    function terminal() {
        if (Host.agentGuest)
            return run(["foot"]);
        run(["/usr/bin/python3", "/usr/share/kazeni/default_apps.py", "terminal"]);
    }

    function files() {
        if (Host.agentGuest)
            return run(["thunar"]);
        run(["/usr/bin/python3", "/usr/share/kazeni/default_apps.py", "files"]);
    }

    // Waits until the panel has left the screen.
    function screenshot(mode) {
        run(["kazeni-screenshot", mode, "--delay", "0.5"]);
    }

    function reviewScreenshot(mode) {
        if (!Host.agentGuest)
            run(["kazeni-screenshot", mode, "--review", "--delay", "0.5"]);
    }

    function setTheme(name) {
        if (Theme.names.includes(name)) {
            cancelDesktopPreview();
            Settings.saveAppearance({ theme: name, palette: null });
        }
        return Theme.savedName;
    }

    function cycleTheme() {
        const names = Theme.names;
        return setTheme(names[(names.indexOf(Theme.savedName) + 1) % names.length]);
    }

    function setKitsuVisible(visible) {
        cancelDesktopPreview();
        Settings.showKitsu = visible;
    }

    function setReducedMotion(reduced) {
        cancelDesktopPreview();
        Settings.reduceMotion = reduced;
    }

    function desktopSnapshot() {
        return {
            theme: Theme.savedName,
            wallpaper: ["Theme", ...Theme.names].includes(Settings.wallpaper) ? Settings.wallpaper : "Theme",
            showKitsu: Settings.showKitsu,
            reduceMotion: Settings.reduceMotion,
            palette: Theme.savedPalette,
            bar: Host.ownerDesktop && Profile.validBar(Settings.bar) ? Settings.bar : Profile.defaultBar()
        };
    }

    function desktopProfileUndo() {
        return Profile.validUndo(Settings.profileUndo, Theme.palettes) ? Settings.profileUndo : null;
    }

    function applyDesktopProfile(expected, desired, action) {
        if (!Host.ownerDesktop || !["import", "edit", "undo"].includes(action))
            return false;

        const request = Profile.parse(expected);
        const next = Profile.parse(desired);
        let previous = request;
        if (action === "undo") {
            if (!Profile.hasFields(request, ["current", "undo"]) || !Profile.validUndo(request.undo, Theme.palettes))
                return false;
            previous = request.current;
        }
        if (!Profile.validSnapshot(previous, Theme.palettes) || !Profile.validSnapshot(next, Theme.palettes))
            return false;
        if (!Settings.reloadPreferences())
            return false;

        const current = desktopSnapshot();
        if (!Profile.sameSnapshot(Profile.withBar(previous, current.bar), current))
            return false;
        if (action === "import" && Profile.sameSnapshot(Profile.withBar(next, current.bar), current))
            return false;

        const changes = Object.assign({}, next);
        if (action === "undo") {
            const undo = desktopProfileUndo();
            if (!undo || !Profile.sameSnapshot(request.undo.before, undo.before)
                || !Profile.sameSnapshot(request.undo.applied, undo.applied))
                return false;
            changes.profileUndo = null;
        } else if (action === "import") {
            changes.profileUndo = previous.bar === undefined && next.bar === undefined
                ? { before: previous, applied: next }
                : { before: current, applied: Profile.withBar(next, current.bar) };
        }
        if (!Settings.saveAppearance(changes))
            return false;
        cancelDesktopPreview();
        return true;
    }

    function restoreAppearanceDefaults() {
        cancelDesktopPreview();
        return Settings.saveAppearance({
            theme: "Wind", wallpaper: "Theme", showKitsu: true, reduceMotion: false,
            palette: null, bar: Profile.defaultBar(), nightSchedule: false, nightLight: false
        });
    }

    function startDesktopPreview(expected, desired) {
        if (!Host.ownerDesktop)
            return false;

        const previous = Profile.parse(expected);
        const next = Profile.parse(desired);
        if (!Profile.validSnapshot(previous, Theme.palettes) || !Profile.validSnapshot(next, Theme.palettes)
            || !Settings.reloadPreferences())
            return false;

        const current = desktopSnapshot();
        if (!Profile.sameSnapshot(Profile.withBar(previous, current.bar), current))
            return false;

        const now = Date.now();
        Settings.appearancePreview = {
            before: current,
            desired: Profile.withBar(next, current.bar),
            token: now + "-" + Math.random() + "-" + (++root.previewGeneration),
            deadline: now + previewExpiry.interval
        };
        previewExpiry.restart();
        return true;
    }

    function desktopPreview() {
        const preview = Settings.appearancePreview;
        if (!preview)
            return null;
        const remainingMs = preview.deadline - Date.now();
        if (!Host.ownerDesktop || remainingMs <= 0) {
            cancelDesktopPreview();
            return null;
        }
        return {token: preview.token, remainingMs: Math.min(remainingMs, previewExpiry.interval)};
    }

    function finishDesktopPreview(token, keep) {
        const status = desktopPreview();
        if (!status || status.token !== token)
            return false;
        const preview = Settings.appearancePreview;
        if (keep && applyDesktopProfile(JSON.stringify(preview.before), JSON.stringify(preview.desired), "edit"))
            return true;
        cancelDesktopPreview();
        return !keep;
    }

    function cancelDesktopPreview() {
        previewExpiry.stop();
        Settings.appearancePreview = null;
    }

    Timer {
        id: previewExpiry
        interval: 15000
        onTriggered: root.cancelDesktopPreview()
    }
}
