import QtQuick
import QtQuick.Layouts
import Quickshell
import Quickshell.Hyprland
import Quickshell.Io
import "search.js" as Search

// Command menu: type to filter, arrows to select, Enter to run,
// and Ctrl+Tab to change category.
// The same list shows agent commands, the clipboard history and all shortcuts.
Rectangle {
    id: root

    // "launcher" | "agents" | "clipboard" | "shortcuts"
    property string view: "launcher"
    readonly property bool agentsOnly: view === "agents"
    readonly property bool appList: view === "launcher"
    property string category: "All"
    property string query: ""
    property var commands: []
    property bool checking: true

    // The host catalogue is shared with Mission Control. Never read project
    // files or pass search text to an executable.
    Process {
        running: root.agentsOnly
        command: Host.agentGuest ? ["true"] : ["/bin/sh", "-c",
            "[ -x /usr/local/bin/kazeni-mission ] && cat /opt/kazeni/kazeni/commands.json"]
        stdout: StdioCollector {
            onStreamFinished: {
                try {
                    root.commands = text.trim() ? JSON.parse(text) : [];
                } catch (e) {
                    root.commands = [];
                }
                root.checking = false;
            }
        }
    }

    readonly property var agentActions: {
        if (checking)
            return [];
        const actions = commands.map(command => ({
            title: command.title,
            sub: command.sub,
            glyph: command.glyph,
            keywords: command.id + " mission control",
            run: () => Kazeni.run(["/usr/local/bin/kazeni-mission", "--open", command.id])
        }));
        if (Agent.canControl) {
            const resume = Agent.pauseRequested || Agent.phase === "paused";
            actions.unshift({
                title: resume ? "Resume agent" : "Pause agent",
                glyph: resume ? "play" : "pause",
                sub: "Before the next guest command",
                run: () => Agent.togglePause()
            });
        }
        actions.push({
            title: "Kitsu status",
            glyph: "pulse",
            sub: Agent.present ? Agent.label : "Open the companion panel",
            run: () => Kazeni.reopen("kitsu")
        }, {
            title: "Desktop overview",
            glyph: "app",
            sub: "Switch windows and workspaces",
            run: () => Kazeni.reopen("overview")
        });
        return actions;
    }
    property int current: 0
    readonly property string needle: query.trim().toLowerCase()
    readonly property int rowHeight: agentsOnly ? 44 : 40
    readonly property int visibleRows: Math.max(1, Math.min(
        appList ? 9 : view === "shortcuts" ? 14 : 10,
        Math.floor((Screen.height * 0.8 - 155) / rowHeight)))

    // Detect installation mode before surfacing either setup action.
    property string setupMode: ""
    Process {
        running: root.appList && !Host.agentGuest
        command: ["/bin/sh", "-c",
            "command -v kazeni-setup >/dev/null || exit 1; "
            + "if [ -f /etc/kazeni-installed ]; then echo welcome; else echo install; fi"]
        stdout: SplitParser {
            onRead: data => root.setupMode = data.trim()
        }
    }

    property bool systemSettingsAvailable: false
    Process {
        running: root.appList && !Host.agentGuest
        command: ["/bin/sh", "-c",
            "command -v kazeni-settings >/dev/null && [ -f /etc/kazeni-installed ] && [ ! -e /run/archiso ]"]
        onExited: exitCode => root.systemSettingsAvailable = exitCode === 0
    }

    // Built-in actions. Closures only reference singletons, because the
    // launcher is destroyed as soon as it closes.
    readonly property var builtins: {
        if (!appList)
            return [];
        const list = [
            {
                category: "Applications",
                title: "Terminal",
                sub: "Default terminal",
                glyph: "terminal",
                keywords: "shell console command foot",
                run: () => Kazeni.terminal()
            },
            {
                category: "Applications",
                title: "Files",
                sub: "Default file manager",
                glyph: "files",
                keywords: "folder directory browse thunar",
                run: () => Kazeni.files()
            },
            {
                category: "Settings",
                title: "Control centre",
                sub: "Theme, volume, dock and presentation mode",
                glyph: "settings",
                keywords: "settings preferences appearance sound",
                run: () => Kazeni.reopen("settings")
            }
        ];
        list.push({
            category: "Tools",
            title: "Drop-down terminal",
            sub: "Show or hide the same session",
            glyph: "terminal",
            keywords: "dropdown shell console foot",
            run: () => Hyprland.dispatch('kazeni_shortcut("Desktop: Drop-down terminal")')
        }, {
            category: "Tools",
            title: "Agent commands",
            sub: "Super+A",
            glyph: "pulse",
            keywords: "agents command palette sessions mcp mission control t3 code solenta",
            run: () => Kazeni.reopen("agents")
        }, {
            category: "Tools",
            title: "Desktop overview",
            sub: "Super+Tab",
            glyph: "app",
            keywords: "windows workspaces switch",
            run: () => Kazeni.reopen("overview")
        }, {
            category: "Tools",
            title: "Notifications",
            sub: "Super+N",
            glyph: "bell",
            keywords: "notification history do not disturb",
            run: () => Kazeni.reopen("notifications")
        }, {
            category: "Tools",
            title: "Calendar",
            sub: "Browse months and find today",
            glyph: "calendar",
            keywords: "date day week month year clock",
            run: () => Kazeni.reopen("calendar")
        });
        if (!Host.agentGuest)
            list.push({
                category: "Tools",
                title: "Scratchpad",
                sub: "Quick notes on this computer",
                glyph: "note",
                keywords: "write text jot memo notepad",
                run: () => Kazeni.reopen("scratchpad")
            }, {
                category: "Tools",
                title: "Clipboard history",
                sub: "Super+Shift+V",
                glyph: "clipboard",
                keywords: "copy paste copied text clear",
                run: () => Kazeni.reopen("clipboard")
            });
        list.push({
            category: "Tools",
            title: "Keyboard shortcuts",
            sub: "Super+F1",
            glyph: "keyboard",
            keywords: "keys bindings hotkeys help cheat sheet",
            run: () => Kazeni.reopen("shortcuts")
        });
        for (const [mode, title, keys] of [["area", "Screenshot of an area or window", "Print Screen"],
                ["window", "Screenshot of the active window", "Super+Print Screen"],
                ["screen", "Screenshot of the whole screen", "Shift+Print Screen"]])
            list.push({
                category: "Tools",
                title: title,
                sub: keys,
                glyph: "image",
                keywords: "capture print picture snip region",
                hiddenInAll: mode !== "area",
                run: () => Kazeni.screenshot(mode)
            });
        if (!Host.agentGuest)
            list.push({
                category: "Tools",
                title: "Review before sharing",
                sub: "Edit a screenshot before saving or copying",
                glyph: "image",
                keywords: "screenshot private redact capture area window monitor",
                run: () => Kazeni.reopen("review")
            });
        if (Recording.available) {
            list.push({
                category: "Tools",
                title: "Dictate text",
                sub: "Review a local voice draft",
                glyph: "microphone",
                keywords: "offline speech dictation microphone voice typing whisper",
                run: () => Kazeni.run(["kazeni-dictate"])
            }, {
                category: "Tools",
                title: "Edit recording",
                sub: "Trim a clip and export a smaller copy",
                glyph: "image",
                keywords: "video playback compress mp4 trim",
                run: () => Kazeni.run(["kazeni-video"])
            });
            list.push({
                category: "Tools",
                title: Recording.active ? "Stop recording" : "Record screen",
                sub: "Super+Shift+R",
                glyph: "image",
                keywords: "recording video capture area window monitor system sound microphone",
                run: () => Recording.active ? Recording.stop() : Kazeni.reopen("record")
            });
        }
        for (const drive of Drives.list) {
            const id = drive.id;
            list.push({
                category: "System",
                title: (drive.mounted ? "Show " : "Open ") + drive.name,
                sub: "USB drive, " + drive.sizeText,
                glyph: "drive",
                keywords: "usb drive stick disk memory card mount files " + drive.model,
                run: () => Drives.open(id)
            }, {
                category: "System",
                title: "Remove " + drive.name + " safely",
                explicitSelection: true,
                sub: "USB drive, " + drive.sizeText,
                glyph: "drive",
                keywords: "usb drive stick disk memory card eject unmount unplug " + drive.model,
                run: () => Drives.remove(id)
            });
        }
        if (root.systemSettingsAvailable)
            list.push({
                category: "Settings",
                title: "System settings",
                sub: "Wi-Fi, Bluetooth, audio, display and recovery",
                glyph: "settings",
                keywords: "network wireless display monitor sound update recovery checkpoint diagnostics hardware appearance wallpaper",
                run: () => Kazeni.run(["kazeni-settings"])
            }, ...Search.PAGES.map(entry => ({
                category: "Settings",
                title: entry.title || entry.page,
                sub: "System settings",
                glyph: entry.glyph,
                keywords: entry.keywords,
                hiddenInAll: true,
                run: () => Kazeni.run(["kazeni-settings", entry.page])
            })));
        if (root.systemSettingsAvailable)
            list.push({
                category: "Applications",
                title: "Web apps",
                sub: "Save websites as apps or manage shortcuts",
                glyph: "globe",
                keywords: "chromium browser site add remove window",
                run: () => Kazeni.run(["kazeni-web-apps"])
            }, {
                category: "Applications",
                title: "Kazeni Store",
                sub: "Discover apps and manage Arch packages",
                glyph: "files",
                keywords: "applications software store pacman packages install remove",
                run: () => Kazeni.run(["kazeni-store"])
            }, {
                category: "Applications",
                title: "Add your apps",
                sub: "LibreOffice, Thunderbird, GIMP, Signal and more",
                glyph: "files",
                keywords: "applications software install office mail pictures video passwords notes first start libreoffice thunderbird gimp kdenlive obs signal keepassxc neovim lazygit obsidian",
                run: () => Kazeni.run(["kazeni-setup", "--apps"])
            });
        if (root.systemSettingsAvailable && Updates.ready)
            list.push({
                category: "System",
                title: "See the new release",
                sub: Updates.label,
                glyph: "update",
                keywords: "update upgrade install kazeni version urgent",
                run: () => Updates.open()
            });
        if (root.setupMode === "install")
            // Keep the installer visible on the live desktop, just after Terminal.
            list.splice(1, 0, {
                category: "System",
                title: "Install Kazeni",
                explicitSelection: true,
                sub: "Install offline and erase the selected disk",
                glyph: "settings",
                keywords: "install setup disk",
                run: () => Kazeni.run(["kazeni-setup"])
            });
        if (root.setupMode === "welcome")
            list.push({
                category: "Settings",
                title: "Welcome to Kazeni",
                sub: "Personalize your desktop with Kitsu",
                glyph: "settings",
                keywords: "setup onboarding theme",
                run: () => Kazeni.run(["kazeni-setup", "--welcome"])
            });
        for (const n of Theme.names) {
            const name = n;
            list.push({
                category: "Settings",
                title: "Theme: " + name,
                sub: name === Theme.name ? "Current theme" : Theme.noteOf(name),
                glyph: "palette",
                keywords: "appearance wallpaper colour color " + name,
                run: () => Kazeni.setTheme(name)
            });
        }
        list.push({
            category: "Settings",
            title: Settings.showKitsu ? "Hide Kitsu" : "Show Kitsu",
            sub: "Fox companion on the desktop",
            glyph: Settings.showKitsu ? "eyeOff" : "eye",
            keywords: "fox companion assistant kitsu",
            run: () => Kazeni.setKitsuVisible(!Settings.showKitsu)
        }, {
            category: "Tools",
            title: "Kitsu",
            sub: Agent.present ? "Agent " + Agent.label.toLowerCase() : "Assistant status",
            glyph: "pulse",
            keywords: "assistant agents fox",
            run: () => Kazeni.reopen("kitsu")
        }, {
            category: "Settings",
            title: Settings.reduceMotion ? "Allow motion" : "Reduce motion",
            sub: "Shell animations",
            glyph: "pulse",
            keywords: "accessibility animation motion",
            hiddenInAll: true,
            run: () => Kazeni.setReducedMotion(!Settings.reduceMotion)
        }, {
            category: "Settings",
            title: Volume.muted ? "Unmute" : "Mute",
            sub: "Sound",
            glyph: Volume.muted ? "volume" : "mute",
            keywords: "volume audio silence",
            hiddenInAll: true,
            run: () => Volume.keyMute()
        }, {
            category: "Settings",
            title: Volume.microphoneMuted ? "Unmute the microphone" : "Mute the microphone",
            sub: "Sound",
            glyph: Volume.microphoneMuted ? "microphone" : "microphoneOff",
            keywords: "audio input",
            hiddenInAll: true,
            run: () => Volume.keyMicrophone()
        }, {
            category: "System",
            title: "Reload Hyprland configuration",
            explicitSelection: true,
            sub: "hyprctl reload",
            glyph: "refresh",
            keywords: "hyprland config reload own personal shortcuts",
            hiddenInAll: true,
            run: () => Quickshell.execDetached(["hyprctl", "reload"])
        });
        if (root.systemSettingsAvailable)
            list.push({
                category: "System",
                title: "Lock the screen",
                explicitSelection: true,
                sub: "Super+L",
                glyph: "lock",
                keywords: "session secure away",
                hiddenInAll: true,
                run: () => Quickshell.execDetached(["/usr/share/kazeni/session/lock"])
            });
        // After the lock, so that "lo" and Enter end no session.
        list.push({
            category: "System",
            title: "Log out",
            explicitSelection: true,
            sub: "Exit the Hyprland session",
            glyph: "logout",
            keywords: "logout exit quit session sign out",
            hiddenInAll: true,
            run: () => Hyprland.dispatch("hl.dsp.exit()")
        });
        if (!Host.agentGuest)
            list.push({
                category: "Settings",
                title: Settings.nightLight ? "Turn night light off" : "Turn night light on",
                sub: "Warmer colours",
                glyph: "moon",
                keywords: "blue evening warm display",
                hiddenInAll: true,
                run: () => Settings.nightLight = !Settings.nightLight
            });
        if (Quickshell.screens.length > 1)
            list.push({
                category: "System",
                title: "Move the window to the next monitor",
                sub: "Super+Alt+arrow",
                glyph: "desktop",
                keywords: "display screen",
                hiddenInAll: true,
                run: () => Hyprland.dispatch('hl.dsp.window.move({ monitor = "+1" })')
            });
        if (Agent.canControl)
            list.splice(list.findIndex(it => it.title === "Kitsu") + 1, 0, {
                category: "Tools",
                title: Agent.pauseRequested || Agent.phase === "paused" ? "Resume agent" : "Pause agent",
                sub: "Applies before the agent's next command",
                glyph: Agent.pauseRequested || Agent.phase === "paused" ? "play" : "pause",
                keywords: "agent coding session pause resume continue kitsu",
                run: () => Agent.togglePause()
            });
        for (const it of list)
            it.builtin = true;
        return list;
    }

    // Installed applications (freedesktop entries), sorted by name.
    // foot and Thunar are already covered by the built-in actions.
    readonly property var apps: {
        if (!appList)
            return [];
        const skip = ["foot", "footclient", "foot-server", "thunar", "Thunar", "org.xfce.thunar"];
        if (!Host.ownerDesktop)
            skip.push("org.kazeni.Agents");
        const out = [];
        const entries = DesktopEntries.applications.values;
        for (let i = 0; i < entries.length; i++) {
            const e = entries[i];
            if (e.noDisplay || skip.indexOf(e.id) >= 0)
                continue;
            const entry = e;
            out.push({
                category: "Applications",
                title: e.name || e.id,
                sub: e.genericName || e.comment || "",
                source: e.icon ? Quickshell.iconPath(e.icon, true) : "",
                keywords: Array.prototype.join.call(e.keywords || [], " ") + " " + e.id,
                // execute() ignores Terminal=true, so programs such as btop and Neovim get a window of their own.
                run: () => entry.runInTerminal ? Kazeni.run(["foot"].concat(entry.workingDirectory ? ["--working-directory=" + entry.workingDirectory] : [], ["--"], Array.prototype.slice.call(entry.command))) : entry.execute()
            });
        }
        out.sort((a, b) => a.title.localeCompare(b.title));
        return out;
    }

    readonly property var clips: view !== "clipboard" ? [] : Clipboard.history.slice()
        .sort((a, b) => Number(b.pinned) - Number(a.pinned))
        .map(entry => {
            const isText = entry.mime === Clipboard.textMime;
            const lines = isText ? entry.data.trim().split("\n") : [];
            const format = entry.mime === "image/png" ? "PNG" : "JPEG";
            const size = Math.ceil(entry.bytes / 1024) + " KiB";
            return {
                title: isText ? lines[0].trim().slice(0, 300) : format + " image",
                sub: entry.pinned ? "Pinned" : "",
                detail: (isText ? (lines.length > 1 ? lines.length + " lines  " : "") : size + "  ")
                    + Qt.formatDateTime(entry.time, "HH:mm"),
                glyph: "clipboard",
                keywords: isText ? entry.data : format + " image picture " + size,
                clipId: entry.id,
                pinned: entry.pinned,
                run: () => Clipboard.copy(entry.id)
            };
        })

    readonly property var selectedClip: view === "clipboard" ? results[current] : null

    function editClip(pin) {
        if (!selectedClip)
            return;
        const id = selectedClip.clipId;
        if (pin) {
            Clipboard.togglePin(id);
            current = results.findIndex(entry => entry.clipId === id);
        } else {
            Clipboard.remove(id);
            current = Math.min(current, results.length - 1);
        }
        input.forceActiveFocus();
    }

    // The bindings that Hyprland uses now, including the user's own.
    property var bindings: []
    Process {
        running: root.view === "shortcuts"
        command: ["hyprctl", "-j", "binds"]
        stdout: StdioCollector {
            onStreamFinished: {
                try {
                    root.bindings = Search.shortcuts(JSON.parse(text));
                } catch (e) {
                    root.bindings = [];
                }
                root.checking = false;
            }
        }
    }
    readonly property var shortcuts: bindings.map(entry => {
        const action = entry.action;
        return {
            title: entry.title,
            sub: entry.group,
            detail: entry.keys,
            glyph: "keyboard",
            keywords: entry.keys.replace(/\+/g, " "),
            // Hyprland reads this as a Lua string, so only plain text may pass.
            run: /^[\w ,.:'-]+$/.test(action)
                ? () => Hyprland.dispatch(`kazeni_shortcut("${action}")`) : null
        };
    })

    readonly property var results: {
        const all = view === "agents" ? agentActions : view === "clipboard" ? clips
            : view === "shortcuts" ? shortcuts : builtins.concat(apps);
        return Search.results(all, needle, appList ? category : "All", appList ? all.length : 80);
    }

    function chooseCategory(name) {
        category = name;
        input.forceActiveFocus();
    }

    function cycleCategory(delta) {
        const categories = Search.CATEGORIES;
        const index = categories.indexOf(category);
        chooseCategory(categories[(index + delta + categories.length) % categories.length]);
    }

    function move(delta) {
        if (results.length === 0)
            return;
        const start = current < 0 && delta < 0 ? 0 : current;
        current = (start + delta + results.length) % results.length;
        list.positionViewAtIndex(current, ListView.Contain);
    }

    // Paging stops at the ends. Arrow keys and Tab continue to wrap.
    function page(direction) {
        if (!results.length)
            return;
        current = Search.pageIndex(current, direction, visibleRows, results.length);
        list.positionViewAtIndex(current, ListView.Contain);
    }

    function activate(index) {
        const it = results[index];
        if (!it || !it.run)
            return;
        const run = it.run;
        Kazeni.close();
        run();
    }

    // A pointer that rests where the list opens or changes must not select anything, or Enter
    // would run whatever happens to be below it.
    property point pointer: Qt.point(-1, -1)

    function pointAt(index, at) {
        const moved = pointer.x >= 0 && Math.abs(at.x - pointer.x) + Math.abs(at.y - pointer.y) > 2;
        if (moved && !results[index]?.explicitSelection)
            current = index;
        if (moved || pointer.x < 0)
            pointer = at;
    }

    onNeedleChanged: {
        if (!appList)
            current = 0;
    }
    onResultsChanged: {
        if (appList)
            current = Search.defaultIndex(results);
        else if (view === "clipboard")
            current = Math.max(0, Math.min(current, results.length - 1));
    }
    onViewChanged: {
        input.clear();
        checking = true;
        category = "All";
        current = appList ? Search.defaultIndex(results) : 0;
    }

    width: Math.min(view === "shortcuts" ? 760 : agentsOnly ? 628 : 580, parent.width - 32)
    height: column.implicitHeight
    radius: Theme.panelRadius
    color: Theme.surface
    border.width: 1
    border.color: Theme.edge

    Component.onCompleted: input.forceActiveFocus()

    // Swallow clicks so they do not reach the dismiss area behind.
    MouseArea {
        anchors.fill: parent
    }

    ColumnLayout {
        id: column
        width: parent.width
        spacing: 0

        RowLayout {
            visible: root.agentsOnly
            Layout.fillWidth: true
            Layout.leftMargin: 18
            Layout.rightMargin: 20
            Layout.topMargin: 12
            spacing: 10

            FoxSprite {
                size: 38
                pose: Agent.present ? Agent.pose : 0
            }
            KText {
                Layout.fillWidth: true
                text: "Agent commands"
                font.pixelSize: 18
                font.weight: Font.Bold
            }
            KText {
                text: root.checking ? "" : Agent.present ? Agent.label :
                      root.commands.length ? "Mission Control" : "Guest desktop"
                color: Theme.mint
                font.pixelSize: 12
            }
        }

        RowLayout {
            Layout.fillWidth: true
            Layout.margins: 14
            Layout.bottomMargin: 12
            spacing: 12

            Icon {
                name: "search"
                size: 18
                color: Theme.accent
            }

            Item {
                Layout.fillWidth: true
                implicitHeight: 26

                TextInput {
                    id: input
                    anchors.fill: parent
                    verticalAlignment: TextInput.AlignVCenter
                    color: Theme.text
                    selectionColor: Theme.accentWash
                    selectedTextColor: Theme.text
                    font.family: Theme.font
                    font.pixelSize: 16
                    font.weight: Font.Medium
                    clip: true
                    focus: true
                    onTextChanged: root.query = text

                    Accessible.role: Accessible.EditableText
                    Accessible.name: root.agentsOnly ? "Search agent commands" : root.view === "clipboard" ? "Search the clipboard history"
                        : root.view === "shortcuts" ? "Search keyboard shortcuts" : "Search Kazeni"

                    Keys.onPressed: event => {
                        if (root.appList && (event.modifiers & Qt.ControlModifier)
                                && (event.key === Qt.Key_Tab || event.key === Qt.Key_Backtab)) {
                            root.cycleCategory(event.key === Qt.Key_Backtab || (event.modifiers & Qt.ShiftModifier) ? -1 : 1);
                            event.accepted = true;
                            return;
                        }
                        if (root.view === "clipboard" && event.modifiers === Qt.ControlModifier
                                && (event.key === Qt.Key_P || event.key === Qt.Key_Delete)) {
                            if (!event.isAutoRepeat)
                                root.editClip(event.key === Qt.Key_P);
                            event.accepted = true;
                            return;
                        }
                        switch (event.key) {
                        case Qt.Key_Down:
                            root.move(1);
                            break;
                        case Qt.Key_Up:
                            root.move(-1);
                            break;
                        case Qt.Key_Tab:
                            root.move(event.modifiers & Qt.ShiftModifier ? -1 : 1);
                            break;
                        case Qt.Key_Backtab:
                            root.move(-1);
                            break;
                        case Qt.Key_PageDown:
                            root.page(1);
                            break;
                        case Qt.Key_PageUp:
                            root.page(-1);
                            break;
                        case Qt.Key_Return:
                        case Qt.Key_Enter:
                            if (!event.isAutoRepeat || !root.appList)
                                root.activate(root.current);
                            break;
                        case Qt.Key_Escape:
                            Kazeni.close();
                            break;
                        default:
                            return;
                        }
                        event.accepted = true;
                    }
                }

                KText {
                    anchors.fill: parent
                    visible: input.text.length === 0
                    text: root.agentsOnly ? "Find a command" : root.view === "clipboard" ? "Search clipboard history"
                        : root.view === "shortcuts" ? "Search shortcuts, for example window" : "Search apps, settings and actions"
                    color: Theme.muted
                    font.pixelSize: 16
                    font.weight: Font.Medium
                }
            }

            BarButton {
                visible: input.text.length > 0
                label: "Clear search"
                onClicked: {
                    input.clear();
                    input.forceActiveFocus();
                }
                Icon { name: "close"; size: 15; color: Theme.muted }
            }

            Rectangle {
                implicitWidth: escLabel.implicitWidth + 12
                implicitHeight: 22
                radius: 4
                color: "transparent"
                border.width: 1
                border.color: Theme.edge

                Text {
                    id: escLabel
                    anchors.centerIn: parent
                    text: "Esc"
                    color: Theme.muted
                    font.family: Theme.mono
                    font.pixelSize: 11
                }

                MouseArea {
                    anchors.fill: parent
                    cursorShape: Qt.PointingHandCursor
                    onClicked: Kazeni.close()
                }
            }
        }

        RowLayout {
            visible: root.appList
            Layout.fillWidth: true
            Layout.leftMargin: 12
            Layout.rightMargin: 12
            Layout.bottomMargin: 8
            spacing: 4

            Repeater {
                model: Search.CATEGORIES
                delegate: Rectangle {
                    id: chip
                    required property string modelData
                    readonly property bool selected: root.category === modelData

                    Layout.fillWidth: true
                    Layout.preferredWidth: label.implicitWidth + 18
                    Layout.minimumWidth: 0
                    implicitHeight: 28
                    radius: Theme.radius
                    color: selected ? Theme.accentWash : mouse.containsMouse ? Theme.lift : "transparent"
                    Behavior on color { ColorAnimation { duration: Theme.anim * 0.75 } }
                    border.width: selected ? 1 : 0
                    border.color: Theme.edge

                    Accessible.role: Accessible.Button
                    Accessible.name: modelData
                    Accessible.checkable: true
                    Accessible.checked: selected
                    Accessible.onPressAction: root.chooseCategory(modelData)

                    KText {
                        id: label
                        anchors.fill: parent
                        anchors.leftMargin: 3
                        anchors.rightMargin: 3
                        horizontalAlignment: Text.AlignHCenter
                        text: chip.modelData
                        color: chip.selected ? Theme.accent : Theme.muted
                        font.pixelSize: 12
                    }

                    MouseArea {
                        id: mouse
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: root.chooseCategory(chip.modelData)
                    }
                }
            }
        }

        Rectangle {
            Layout.fillWidth: true
            Layout.leftMargin: 12
            Layout.rightMargin: 12
            implicitHeight: 1
            color: Theme.hair
        }

        ListView {
            id: list
            Layout.fillWidth: true
            Layout.margins: 6
            implicitHeight: Math.max(1, Math.min(root.results.length, root.visibleRows)) * root.rowHeight
            clip: true
            model: root.results
            onModelChanged: if (root.appList) positionViewAtBeginning()
            currentIndex: root.current
            boundsBehavior: Flickable.StopAtBounds
            highlightFollowsCurrentItem: false

            delegate: Rectangle {
                id: row

                required property var modelData
                required property int index
                readonly property bool selected: index === root.current

                width: ListView.view.width
                visible: y + height > list.contentY && y < list.contentY + list.height
                height: root.rowHeight
                radius: Theme.radius
                color: selected ? Theme.accentWash : (hover.containsMouse ? Theme.lift : "transparent")
                Behavior on color { ColorAnimation { duration: Theme.anim * 0.6 } }

                Rectangle {
                    anchors.left: parent.left
                    anchors.verticalCenter: parent.verticalCenter
                    width: 3
                    radius: 2
                    color: Theme.accent
                    height: row.selected ? parent.height * 0.46 : 0
                    Behavior on height {
                        NumberAnimation { duration: Theme.anim; easing.type: Easing.OutCubic }
                    }
                }

                Accessible.role: Accessible.ListItem
                Accessible.name: modelData.title
                Accessible.selected: selected

                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 12
                    anchors.rightMargin: 12
                    spacing: 12

                    Item {
                        implicitWidth: 20
                        implicitHeight: 20

                        Image {
                            id: appIcon
                            anchors.fill: parent
                            visible: !!row.modelData.source && status === Image.Ready
                            source: row.modelData.source || ""
                            sourceSize.width: 40
                            sourceSize.height: 40
                            asynchronous: true
                            smooth: true
                        }
                        Icon {
                            anchors.centerIn: parent
                            visible: !appIcon.visible
                            name: row.modelData.glyph || "app"
                            size: 18
                            color: row.selected ? Theme.accent : Theme.muted
                        }
                    }

                    KText {
                        textFormat: Text.PlainText
                        text: row.modelData.title
                        color: row.selected ? Theme.accent : Theme.text
                        Layout.maximumWidth: parent.width * (root.view === "clipboard" ? 0.75 : 0.55)
                    }

                    KText {
                        Layout.fillWidth: true
                        textFormat: Text.PlainText
                        text: row.modelData.sub || ""
                        color: Theme.muted
                        font.weight: Font.Medium
                        font.pixelSize: 12
                    }

                    KText {
                        visible: text !== ""
                        textFormat: Text.PlainText
                        text: row.modelData.detail || ""
                        color: root.view === "shortcuts" ? Theme.accent : Theme.muted
                        font.pixelSize: 12
                    }
                }

                MouseArea {
                    id: hover
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onPositionChanged: mouse => root.pointAt(row.index, mapToItem(null, mouse.x, mouse.y))
                    onClicked: root.activate(row.index)
                }
            }

            KText {
                anchors.centerIn: parent
                visible: root.results.length === 0
                text: root.view === "clipboard" && Clipboard.history.length === 0
                    ? (!Clipboard.available ? "Clipboard history is unavailable" : Clipboard.paused ? "Clipboard history is paused"
                       : Clipboard.imagesEnabled ? "Copied text and images appear here" : "Copied text appears here")
                    : !root.appList && root.view !== "clipboard" && root.checking ? "Loading…" : "No matches"
                color: Theme.muted
            }
        }

        RowLayout {
            visible: root.appList
            Layout.fillWidth: true
            Layout.leftMargin: 18
            Layout.rightMargin: 18
            Layout.topMargin: 4
            Layout.bottomMargin: 12
            spacing: 12
            KText {
                Layout.fillWidth: true
                text: root.current < 0 && root.results.length
                    ? "Press ↓ to select before Enter"
                    : root.width < 440 ? "↑ ↓  Select     Enter  Run"
                    : "Ctrl+Tab  Categories     ↑ ↓  Select     Enter  Run"
                color: Theme.muted
                font.pixelSize: 12
            }
            KText {
                visible: root.results.length > root.visibleRows && root.current >= 0
                text: (root.current + 1) + " / " + root.results.length
                color: Theme.muted
                font.family: Theme.mono
                font.pixelSize: 11
            }
        }

        RowLayout {
            visible: !root.appList
            Layout.fillWidth: true
            Layout.leftMargin: 20
            Layout.rightMargin: 20
            Layout.bottomMargin: 14
            Layout.topMargin: 6
            spacing: 14
            KText {
                Layout.fillWidth: true
                text: root.view === "clipboard" ? (Clipboard.paused ? "History paused" : "History is kept in memory")
                    : root.view === "shortcuts" ? root.systemSettingsAvailable
                        ? "Change them in System settings" : "Your own shortcuts: ~/.config/kazeni/hyprland.lua"
                    : root.commands.length ? "Choose a project when prompted" : "Local desktop controls"
                color: Theme.muted
                font.pixelSize: 12
            }
            KText {
                // Groups of keys and the user's own shortcuts cannot run from the list.
                readonly property bool runs: root.view !== "shortcuts" || !!root.results[root.current]?.run
                text: "↑ ↓  Select" + (!runs ? "" : "      Enter  "
                    + (root.view === "clipboard" ? "Copy" : root.view === "shortcuts" ? "Run" : "Open"))
                color: Theme.muted
                font.pixelSize: 12
            }
        }

        RowLayout {
            visible: root.view === "clipboard"
            Layout.fillWidth: true
            Layout.leftMargin: 20
            Layout.rightMargin: 20
            Layout.bottomMargin: 14

            KButton {
                text: Clipboard.paused ? "Resume" : "Pause"
                enabled: Clipboard.available
                onClicked: {
                    Clipboard.paused = !Clipboard.paused;
                    input.forceActiveFocus();
                }
            }

            Item { Layout.fillWidth: true }

            KButton {
                text: root.selectedClip?.pinned ? "Unpin" : "Pin"
                enabled: !!root.selectedClip
                onClicked: root.editClip(true)
            }

            KButton {
                text: "Delete"
                enabled: !!root.selectedClip
                onClicked: root.editClip(false)
            }

            KButton {
                text: "Clear all"
                enabled: Clipboard.history.length > 0
                onClicked: {
                    Clipboard.clearAll();
                    input.forceActiveFocus();
                }
            }
        }
    }
}
