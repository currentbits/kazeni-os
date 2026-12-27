import QtQuick
import QtQuick.Layouts
import Quickshell
import Quickshell.Hyprland
import Quickshell.Io
import "search.js" as Search

// Keyboard launcher: type to filter, arrows to select, Enter to run,
// Escape to dismiss. Kazeni actions first, then installed applications.
// The same list shows agent commands, the clipboard history and all shortcuts.
Rectangle {
    id: root

    // "launcher" | "agents" | "clipboard" | "shortcuts"
    property string view: "launcher"
    readonly property bool agentsOnly: view === "agents"
    readonly property bool appList: view === "launcher"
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
    readonly property int visibleRows: appList ? 9 : Math.max(3, Math.min(view === "shortcuts" ? 14 : 10, Math.floor((Screen.height * 0.8 - 155) / rowHeight)))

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
                title: "Terminal",
                sub: "foot",
                glyph: "terminal",
                keywords: "shell console command foot",
                run: () => Kazeni.terminal()
            },
            {
                title: "Files",
                sub: "Thunar file manager",
                glyph: "files",
                keywords: "folder directory browse thunar",
                run: () => Kazeni.files()
            },
            {
                title: "Control centre",
                sub: "Theme, volume and Kitsu",
                glyph: "settings",
                keywords: "settings preferences appearance sound",
                run: () => Kazeni.reopen("settings")
            }
        ];
        list.push({
            title: "Agent commands",
            sub: "Super+A",
            glyph: "pulse",
            keywords: "agents command palette sessions mcp mission control t3 code solenta",
            run: () => Kazeni.reopen("agents")
        }, {
            title: "Desktop overview",
            sub: "Super+Tab",
            glyph: "app",
            keywords: "windows workspaces switch",
            run: () => Kazeni.reopen("overview")
        });
        if (!Host.agentGuest)
            list.push({
                title: "Clipboard history",
                sub: "Super+Shift+V",
                glyph: "clipboard",
                keywords: "copy paste copied text clear",
                run: () => Kazeni.reopen("clipboard")
            });
        list.push({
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
                title: title,
                sub: keys,
                glyph: "image",
                keywords: "capture print picture snip region",
                hidden: mode !== "area",
                run: () => Kazeni.screenshot(mode)
            });
        if (root.systemSettingsAvailable)
            list.push({
                title: "System settings",
                sub: "Wi-Fi, Bluetooth, audio, display and recovery",
                glyph: "settings",
                keywords: "network wireless display monitor sound update recovery checkpoint diagnostics hardware appearance wallpaper",
                run: () => Kazeni.run(["kazeni-settings"])
            }, ...Search.PAGES.map(entry => ({
                title: entry.title || entry.page,
                sub: "System settings",
                glyph: entry.glyph,
                keywords: entry.keywords,
                hidden: true,
                run: () => Kazeni.run(["kazeni-settings", entry.page])
            })));
        if (root.systemSettingsAvailable)
            list.push({
                title: "Kazeni Store",
                sub: "Discover apps and manage Arch packages",
                glyph: "files",
                keywords: "applications software store pacman packages install remove",
                run: () => Kazeni.run(["kazeni-store"])
            }, {
                title: "Add your apps",
                sub: "LibreOffice, Thunderbird, GIMP, Signal and more",
                glyph: "files",
                keywords: "applications software install office mail pictures video passwords notes first start libreoffice thunderbird gimp kdenlive obs signal keepassxc neovim lazygit obsidian",
                run: () => Kazeni.run(["kazeni-setup", "--apps"])
            });
        if (root.systemSettingsAvailable && Updates.ready)
            list.push({
                title: "See the new release",
                sub: Updates.label,
                glyph: "update",
                keywords: "update upgrade install kazeni version urgent",
                run: () => Updates.open()
            });
        if (root.setupMode === "install")
            list.push({
                title: "Install Kazeni",
                sub: "Offline installation on a blank disk",
                glyph: "settings",
                keywords: "install setup disk",
                run: () => Kazeni.run(["kazeni-setup"])
            });
        if (root.setupMode === "welcome")
            list.push({
                title: "Welcome to Kazeni",
                sub: "Personalize your desktop with Kitsu",
                glyph: "settings",
                keywords: "setup onboarding theme",
                run: () => Kazeni.run(["kazeni-setup", "--welcome"])
            });
        for (const n of Theme.names) {
            const name = n;
            list.push({
                title: "Theme: " + name,
                sub: name === Theme.name ? "Current theme" : Theme.noteOf(name),
                glyph: "palette",
                keywords: "appearance wallpaper colour color " + name,
                run: () => Kazeni.setTheme(name)
            });
        }
        list.push({
            title: Settings.showKitsu ? "Hide Kitsu" : "Show Kitsu",
            sub: "Fox companion on the desktop",
            glyph: Settings.showKitsu ? "eyeOff" : "eye",
            keywords: "fox companion assistant kitsu",
            run: () => Kazeni.setKitsuVisible(!Settings.showKitsu)
        }, {
            title: "Kitsu",
            sub: Agent.present ? "Agent " + Agent.label.toLowerCase() : "Assistant status",
            glyph: "pulse",
            keywords: "assistant agents fox",
            run: () => Kazeni.reopen("kitsu")
        }, {
            title: Settings.reduceMotion ? "Allow motion" : "Reduce motion",
            sub: "Shell animations",
            glyph: "pulse",
            keywords: "accessibility animation motion",
            hidden: true,
            run: () => Settings.reduceMotion = !Settings.reduceMotion
        }, {
            title: Volume.muted ? "Unmute" : "Mute",
            sub: "Sound",
            glyph: Volume.muted ? "volume" : "mute",
            keywords: "volume audio silence",
            hidden: true,
            run: () => Volume.keyMute()
        }, {
            title: Volume.microphoneMuted ? "Unmute the microphone" : "Mute the microphone",
            sub: "Sound",
            glyph: Volume.microphoneMuted ? "microphone" : "microphoneOff",
            keywords: "audio input",
            hidden: true,
            run: () => Volume.keyMicrophone()
        }, {
            title: "Reload Hyprland configuration",
            sub: "hyprctl reload",
            glyph: "refresh",
            keywords: "hyprland config reload own personal shortcuts",
            hidden: true,
            run: () => Quickshell.execDetached(["hyprctl", "reload"])
        });
        if (root.systemSettingsAvailable)
            list.push({
                title: "Lock the screen",
                sub: "Super+L",
                glyph: "lock",
                keywords: "session secure away",
                hidden: true,
                run: () => Quickshell.execDetached(["/usr/share/kazeni/session/lock"])
            });
        // After the lock, so that "lo" and Enter end no session.
        list.push({
            title: "Log out",
            sub: "Exit the Hyprland session",
            glyph: "logout",
            keywords: "logout exit quit session sign out",
            hidden: true,
            run: () => Hyprland.dispatch("hl.dsp.exit()")
        });
        if (!Host.agentGuest)
            list.push({
                title: Settings.nightLight ? "Turn night light off" : "Turn night light on",
                sub: "Warmer colours",
                glyph: "moon",
                keywords: "blue evening warm display",
                hidden: true,
                run: () => Settings.nightLight = !Settings.nightLight
            });
        if (Quickshell.screens.length > 1)
            list.push({
                title: "Move the window to the next monitor",
                sub: "Super+Alt+arrow",
                glyph: "desktop",
                keywords: "display screen",
                hidden: true,
                run: () => Hyprland.dispatch('hl.dsp.window.move({ monitor = "+1" })')
            });
        if (Agent.canControl)
            list.splice(list.findIndex(it => it.title === "Kitsu") + 1, 0, {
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
        const out = [];
        const entries = DesktopEntries.applications.values;
        for (let i = 0; i < entries.length; i++) {
            const e = entries[i];
            if (e.noDisplay || skip.indexOf(e.id) >= 0)
                continue;
            const entry = e;
            out.push({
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

    // Recently copied text, newest first. Enter copies it again.
    readonly property var clips: view !== "clipboard" ? [] : Clipboard.history.map(entry => {
        const lines = entry.text.trim().split("\n");
        const text = entry.text;
        return {
            title: lines[0].trim().slice(0, 300),
            sub: "",
            detail: (lines.length > 1 ? lines.length + " lines  " : "") + Qt.formatDateTime(entry.time, "HH:mm"),
            glyph: "clipboard",
            keywords: text,
            run: () => Clipboard.copy(text)
        };
    })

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
        const q = needle;
        const all = view === "agents" ? agentActions : view === "clipboard" ? clips
            : view === "shortcuts" ? shortcuts : builtins.concat(apps);
        const scored = [];
        for (let i = 0; i < all.length; i++) {
            const s = q !== "" ? Search.score(all[i], q) : all[i].hidden ? -1 : 1;
            if (s >= 0)
                scored.push({
                    s: s + (all[i].builtin ? 5 : 0),
                    i: i,
                    it: all[i]
                });
        }
        scored.sort((a, b) => (b.s - a.s) || (a.i - b.i));
        return scored.slice(0, 80).map(x => x.it);
    }

    function move(delta) {
        if (results.length === 0)
            return;
        current = (current + delta + results.length) % results.length;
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
        if (moved)
            current = index;
        if (moved || pointer.x < 0)
            pointer = at;
    }

    onNeedleChanged: current = 0
    onViewChanged: {
        input.clear();
        checking = true;
        current = 0;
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
                            root.move(Math.min(root.visibleRows, Math.max(1, root.results.length - 1 - root.current)));
                            break;
                        case Qt.Key_PageUp:
                            root.move(-Math.min(root.visibleRows, root.current));
                            break;
                        case Qt.Key_Return:
                        case Qt.Key_Enter:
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
                    text: root.agentsOnly ? "Find a command" : root.view === "clipboard" ? "Search copied text"
                        : root.view === "shortcuts" ? "Search shortcuts, for example window" : "Search apps, settings and actions"
                    color: Theme.muted
                    font.pixelSize: 16
                    font.weight: Font.Medium
                }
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
                text: root.view === "clipboard" && Clipboard.history.length === 0 ? "Text that you copy appears here"
                    : !root.appList && root.view !== "clipboard" && root.checking ? "Loading…" : "No matches"
                color: Theme.muted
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
                text: root.view === "clipboard" ? "Kept in memory until you sign out"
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
            KButton {
                visible: root.view === "clipboard"
                enabled: Clipboard.history.length > 0
                opacity: enabled ? 1 : 0.45
                text: "Clear"
                onClicked: {
                    Clipboard.clear();
                    input.forceActiveFocus();
                }
            }
        }
    }
}
