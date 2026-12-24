//@ pragma Env QS_NO_RELOAD_POPUP=1

// Kazeni desktop shell for Quickshell on Hyprland.
// Launch: qs -p /usr/share/kazeni/quickshell/shell.qml
import QtQuick
import Quickshell
import Quickshell.Io
import Quickshell.Hyprland

ShellRoot {
    id: shell

    Variants {
        model: Quickshell.screens
        delegate: Component {
            Wallpaper {}
        }
    }

    Variants {
        model: Quickshell.screens
        delegate: Component {
            Kitsu {}
        }
    }

    Variants {
        model: Quickshell.screens
        delegate: Component {
            Bar {}
        }
    }

    Variants {
        model: Quickshell.screens
        delegate: Component {
            Popups {}
        }
    }

    Variants {
        model: Quickshell.screens
        delegate: Component {
            NotificationBanner {}
        }
    }

    // qs -p /usr/share/kazeni/quickshell/shell.qml ipc call kazeni <function> [arg]
    IpcHandler {
        target: "kazeni"

        function launcher(): void {
            Kazeni.toggle("launcher", "");
        }
        function agents(): void {
            Kazeni.toggle("agents", "");
        }
        function overview(): void {
            Kazeni.toggle("overview", "");
        }
        function settings(): void {
            Kazeni.toggle("settings", "");
        }
        function kitsu(): void {
            Kazeni.toggle("kitsu", "");
        }
        function notifications(): void {
            Kazeni.toggle("notifications", "");
        }
        function close(): void {
            Kazeni.close();
        }
        function toggleFox(): void {
            Kazeni.setKitsuVisible(!Settings.showKitsu);
        }
        function theme(name: string): string {
            return Kazeni.setTheme(name);
        }
        function desktopPreferences(): string {
            return JSON.stringify({
                theme: Theme.name,
                wallpaper: ["Theme", ...Theme.names].includes(Settings.wallpaper)
                    ? Settings.wallpaper : "Theme",
                showKitsu: Settings.showKitsu,
                reduceMotion: Settings.reduceMotion
            });
        }
        function setDesktopPreference(key: string, value: string): string {
            if (key === "theme" && Theme.names.includes(value)) {
                Kazeni.setTheme(value);
            } else if (key === "wallpaper" && ["Theme", ...Theme.names].includes(value)) {
                Settings.wallpaper = value;
            } else if (key === "showKitsu" && (value === "true" || value === "false")) {
                Kazeni.setKitsuVisible(value === "true");
            } else if (key === "reduceMotion" && (value === "true" || value === "false")) {
                Settings.reduceMotion = value === "true";
            } else if (key === "defaults" && value === "true") {
                Settings.theme = "Wind";
                Settings.wallpaper = "Theme";
                Settings.showKitsu = true;
                Settings.reduceMotion = false;
            } else {
                return "";
            }
            return desktopPreferences();
        }
        function nextTheme(): string {
            return Kazeni.cycleTheme();
        }
        function terminal(): void {
            Kazeni.terminal();
        }
        function files(): void {
            Kazeni.files();
        }
        // Coding agent state ("none" without a session) and pause control.
        function agent(): string {
            return Agent.present ? Agent.phase : "none";
        }
        function pauseAgent(): void {
            Agent.pause();
        }
        function resumeAgent(): void {
            Agent.resume();
        }
    }

    // Faster alternative to IPC: bind = SUPER, SPACE, global, kazeni:launcher
    GlobalShortcut {
        appid: "kazeni"
        name: "launcher"
        description: "Toggle the Kazeni launcher"
        onPressed: Kazeni.toggle("launcher", "")
    }
    GlobalShortcut {
        appid: "kazeni"
        name: "settings"
        description: "Toggle the Kazeni control centre"
        onPressed: Kazeni.toggle("settings", "")
    }
    GlobalShortcut {
        appid: "kazeni"
        name: "kitsu"
        description: "Toggle the Kitsu panel"
        onPressed: Kazeni.toggle("kitsu", "")
    }
    GlobalShortcut {
        appid: "kazeni"
        name: "close"
        description: "Close Kazeni panels"
        onPressed: Kazeni.close()
    }
}
