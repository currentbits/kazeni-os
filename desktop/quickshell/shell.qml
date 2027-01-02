//@ pragma Env QS_NO_RELOAD_POPUP=1

// Kazeni desktop shell for Quickshell on Hyprland.
// Launch: qs -p /usr/share/kazeni/quickshell/shell.qml
import QtQuick
import Quickshell
import Quickshell.Io
import Quickshell.Hyprland

ShellRoot {
    id: shell

    // An update replaces these files. The running desktop keeps the old ones until the next sign-in, because new
    // interface code does not fit the programs that are still running.
    settings.watchFiles: false

    Binding {
        target: Clipboard
        property: "imagesEnabled"
        value: !Host.agentGuest && Settings.clipboardImages
    }

    Binding {
        target: Clipboard
        property: "clearOnLock"
        value: Settings.clearOnLock
    }

    Binding {
        target: Notifications
        property: "presenting"
        value: Kazeni.presenting
    }

    Variants {
        model: DockSettings.enabled ? Quickshell.screens : []
        delegate: Component {
            Dock {}
        }
    }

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

    Variants {
        model: Quickshell.screens
        delegate: Component {
            OsdWindow {}
        }
    }

    // Set up app defaults on sign-in and after a theme change. Coalesce successive choices
    // and let a running update finish before applying a newer choice.
    readonly property string appTheme: Theme.savedName
    onAppThemeChanged: appThemeDelay.restart()
    Component.onCompleted: appThemeDelay.restart()

    Timer {
        id: appThemeDelay
        interval: 200
        onTriggered: {
            if (!appAppearance.running) {
                appAppearance.theme = shell.appTheme;
                appAppearance.running = true;
            }
        }
    }

    Process {
        id: appAppearance
        property string theme: ""
        command: ["/usr/bin/python3", "-I", "/usr/share/kazeni/appearance.py", "apply", theme]
        onExited: if (theme !== shell.appTheme) appThemeDelay.restart()
    }

    // These services work while no panel is open.
    readonly property var services: [Clipboard, NightLight, Brightness, Media, Volume, UserSettings, Drives, Sharing, Recording]

    // qs -p /usr/share/kazeni/quickshell/shell.qml ipc call kazeni <function> [arg]
    IpcHandler {
        target: "kazeni"

        function share(request: string): string {
            return Sharing.ask(request);
        }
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
        function calendar(): void {
            Kazeni.toggle("calendar", "");
        }
        function kitsu(): void {
            Kazeni.toggle("kitsu", "");
        }
        function notifications(): void {
            Kazeni.toggle("notifications", "");
        }
        function scratchpad(): void {
            if (!Host.agentGuest)
                Kazeni.toggle("scratchpad", "");
        }
        function clipboard(): void {
            if (!Host.agentGuest)
                Kazeni.toggle("clipboard", "");
        }
        function sessionLock(state: string): void {
            if (Host.agentGuest)
                return;
            if (state === "lock") {
                Kazeni.close();
                Kazeni.cancelDesktopPreview();
                Clipboard.locked = true;
            } else if (state === "unlock") {
                Clipboard.locked = false;
            }
        }
        function shortcuts(): void {
            Kazeni.toggle("shortcuts", "");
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
            const result = Kazeni.desktopSnapshot();
            result.clipboardImages = Settings.clipboardImages;
            result.clearOnLock = Settings.clearOnLock;
            if (Host.ownerDesktop) {
                result.profileVersion = 1;
                result.profileUndo = Kazeni.desktopProfileUndo();
            } else {
                delete result.palette;
                delete result.bar;
            }
            return JSON.stringify(result);
        }
        function applyDesktopProfile(expected: string, desired: string, action: string): string {
            return Kazeni.applyDesktopProfile(expected, desired, action) ? desktopPreferences() : "";
        }
        function previewDesktopProfile(expected: string, desired: string): string {
            return !Clipboard.locked && Kazeni.startDesktopPreview(expected, desired) ? desktopPreview() : "";
        }
        function desktopPreview(): string {
            const preview = Kazeni.desktopPreview();
            return preview ? JSON.stringify(preview) : "";
        }
        function keepDesktopPreview(token: string): string {
            return Kazeni.finishDesktopPreview(token, true) ? desktopPreferences() : "";
        }
        function revertDesktopPreview(token: string): string {
            return Kazeni.finishDesktopPreview(token, false) ? desktopPreferences() : "";
        }
        function refreshQueueWidget(): void {
            BarData.refreshQueue();
        }
        function setDesktopPreference(key: string, value: string): string {
            if (key === "theme" && Theme.names.includes(value)) {
                Kazeni.setTheme(value);
            } else if (key === "wallpaper" && ["Theme", ...Theme.names].includes(value)) {
                Kazeni.cancelDesktopPreview();
                Settings.wallpaper = value;
            } else if (key === "showKitsu" && (value === "true" || value === "false")) {
                Kazeni.setKitsuVisible(value === "true");
            } else if (key === "reduceMotion" && (value === "true" || value === "false")) {
                Kazeni.setReducedMotion(value === "true");
            } else if (!Host.agentGuest && key === "clipboardImages" && ["true", "false"].includes(value)) {
                Settings.clipboardImages = value === "true";
            } else if (!Host.agentGuest && key === "clearOnLock" && ["true", "false"].includes(value)) {
                Settings.clearOnLock = value === "true";
            } else if (key === "defaults" && value === "true") {
                if (!Kazeni.restoreAppearanceDefaults())
                    return "";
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

    // The keys of hyprland.lua. Hyprland sends them without starting a process.
    component Key: GlobalShortcut {
        appid: "kazeni"
    }
    Variants {
        model: Array.from({length: 18}, (_, i) => i)
        delegate: Component {
            Key {
                required property int modelData
                readonly property bool moveWindow: modelData >= 9
                readonly property int number: modelData % 9 + 1
                name: (moveWindow ? "moveTo" : "goTo") + number
                onPressed: WorkspaceMap.byNumber(number, moveWindow)
            }
        }
    }

    component StepKey: Key {
        required property int step
        onPressed: WorkspaceMap.stepBy(step)
    }
    StepKey {
        name: "nextWorkspace"
        step: 1
    }
    StepKey {
        name: "previousWorkspace"
        step: -1
    }

    // A key opens its panel, or closes it if it is open.
    component PanelKey: Key {
        onPressed: Kazeni.toggle(name, "")
    }
    PanelKey {
        name: "launcher"
    }
    PanelKey {
        name: "agents"
    }
    PanelKey {
        name: "overview"
    }
    PanelKey {
        name: "settings"
    }
    PanelKey {
        name: "kitsu"
    }
    PanelKey {
        name: "notifications"
    }
    PanelKey {
        name: "shortcuts"
    }
    Key {
        name: "scratchpad"
        onPressed: {
            if (!Host.agentGuest)
                Kazeni.toggle(name, "");
        }
    }
    Key {
        name: "clipboard"
        onPressed: {
            if (!Host.agentGuest)
                Kazeni.toggle(name, "");
        }
    }

    // These also work while the screen is locked.
    Key {
        name: "volumeUp"
        onPressed: Volume.keyStep(0.05)
    }
    Key {
        name: "volumeDown"
        onPressed: Volume.keyStep(-0.05)
    }
    Key {
        name: "volumeMute"
        onPressed: Volume.keyMute()
    }
    Key {
        name: "microphoneMute"
        onPressed: Volume.keyMicrophone()
    }
    Key {
        name: "brightnessUp"
        onPressed: Brightness.keyStep(true)
    }
    Key {
        name: "brightnessDown"
        onPressed: Brightness.keyStep(false)
    }
    Key {
        name: "mediaPlay"
        onPressed: Media.key("toggle")
    }
    Key {
        name: "mediaNext"
        onPressed: Media.key("next")
    }
    Key {
        name: "mediaPrevious"
        onPressed: Media.key("previous")
    }
}
