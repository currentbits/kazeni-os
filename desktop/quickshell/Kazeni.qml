pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Hyprland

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

    Connections {
        target: Quickshell
        function onScreensChanged() {
            if (root.panel && !root.screenExists(root.screenName))
                root.close();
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
        if (Theme.names.indexOf(name) >= 0)
            Settings.theme = name;
        return Theme.name;
    }

    function cycleTheme() {
        const names = Theme.names;
        return setTheme(names[(names.indexOf(Theme.name) + 1) % names.length]);
    }

    function setKitsuVisible(visible) {
        Settings.showKitsu = visible;
    }
}
