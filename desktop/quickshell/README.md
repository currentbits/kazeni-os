# Kazeni Quickshell shell

The first native Kazeni shell, written in QML for [Quickshell](https://quickshell.org) on Hyprland. It follows the slim dark bar in [docs/design.md](../../docs/design.md) and the [design study](../../design/index.html). See the [live image guide](../../docs/live.md) for the boot test and known limitations.

```sh
qs -p /usr/share/kazeni/quickshell/shell.qml
```

## What works

- **Top bar on every monitor.** The K mark opens the launcher. Workspaces 1–4 are always shown, and higher ones appear when they exist. The active workspace has an accent tint and an underline. Click a number to switch, or scroll to move to the next or previous existing workspace. The bar also shows the focused window title, the date and time, and a Kitsu button with a small fox. The button stays usable when tiled windows cover the desktop fox. During a coding session it adds a status light and, on wide bars, the agent state. The control-centre button shows the PipeWire volume (scroll to change it) and the battery level when the machine has one.
- **Launcher.** It opens on the focused monitor. Typing filters the list straight away. Every typed word must match the title, subtitle or keywords, in any order. Use ↑/↓, Tab or PgUp/PgDn to move, Enter to run and Esc or an outside click to close. Built-in actions: Terminal (`foot`), Files (`thunar`), Control centre, the three themes, Show/Hide Kitsu, Kitsu status and, during a coding session, Pause/Resume agent. A few actions only appear when you search for them: Reduce motion, Night light, Mute, Lock the screen, Reload Hyprland configuration (`hyprctl reload`) and Log out (`hyprctl dispatch 'hl.dsp.exit()'`). Installed `.desktop` applications are listed after the built-in actions.
- **Shortcut list and clipboard history.** Super+F1 and Super+Shift+V open the same search list with [other content](../../docs/daily-use.md). `Clipboard.qml` keeps the copied text in memory only. Shortcuts come from `hyprctl -j binds`.
- **Indicator.** The volume, brightness and media keys arrive as Hyprland global shortcuts. `Osd.qml` shows the result at the bottom of the focused monitor and takes no input.
- **Agent commands.** Super+A searches [project commands](../../docs/commands.md) and local guest actions.
- **Desktop overview.** Super+Tab opens a [workspace map](../../docs/overview.md). Use Tab to select a window, Enter to focus it, or drag it to another workspace.
- **Control centre.** Theme tiles for Wind, Orbit and Porcelain (each sets the wallpaper and accent), a volume slider and mute, brightness, microphone and media controls when the hardware or a player is there, Night light, Show Kitsu, Reduce motion, and Terminal/Files buttons. It can be used with the keyboard (Tab, Space/Enter, arrow keys on the slider, Esc).
- **Notifications.** Click the bell or press Super+N for [desktop notifications](../../docs/notifications.md#desktop-notification-centre), recent history and Do not disturb.
- **Updates.** A small arrow appears in the bar when the daily check found a new release of Kazeni. An urgent one also says so in words. Click it, or choose **See the new release** in the launcher, to open the Updates page. The shell reads only what the check has written, and only on an installed system.
- **Wallpapers.** These sit on the background layer and cross-fade when the theme changes.
- **Kitsu.** The [interactive fox](../../docs/kitsu.md) sits on the bottom layer in the bottom-right corner. It hides when the monitor's active workspace has windows or when it is turned off, and never takes keyboard focus. Without a coding session it sleeps and looks up when pointed at. During a session its pose follows the agent. Clicking the fox or the bar button opens the Kitsu panel.
- **Coding agent status.** In a task desktop the guest agent atomically replaces `$XDG_RUNTIME_DIR/kazeni-agent.json`. The shell reads it every second and when it changes. The Kitsu panel shows the state (working, paused, finished or failed), the short commit, the number of commands run and the latest progress message as plain text. If the file is missing, there is no coding session and the panel says so. The file may appear after the shell starts. **Pause agent** creates `$XDG_RUNTIME_DIR/kazeni-pause` and **Resume agent** removes it. The agent checks this file before its next command and reports the new state, so the panel shows *Pausing* or *Resuming* until it does.
- **Saved settings.** Theme, Kitsu visibility, reduced motion and night light are saved to `$XDG_STATE_HOME/kazeni/shell.json` (by default `~/.local/state/kazeni/shell.json`) and reloaded if the file changes.

Open Mission Control for project-wide session lists, approvals and fleet controls.

## Hyprland bindings

The [live configuration](../hypr/hyprland.lua) uses Super+Space for the launcher, Super+S for the control centre, Super+N for notifications and Super+K for Kitsu. Every binding there has a description, `Group: action`, from which the shortcut list is made. The keys of the panels reach the shell as Hyprland global shortcuts, also if you change them in System settings. So each name in `call()` needs a `PanelKey` or `Key` in `shell.qml`. The same actions are available from the terminal.

```sh
qs -p /usr/share/kazeni/quickshell/shell.qml ipc call kazeni launcher
qs -p /usr/share/kazeni/quickshell/shell.qml ipc call kazeni theme Orbit
```

| IPC function | Effect |
| --- | --- |
| `launcher` | Toggle the launcher on the focused monitor |
| `agents` | Toggle agent commands |
| `overview` | Toggle the workspace map |
| `settings` | Toggle the control centre |
| `kitsu` | Toggle the Kitsu panel |
| `notifications` | Toggle the notification centre |
| `clipboard` | Toggle the clipboard history. Does nothing in an agent guest |
| `shortcuts` | Toggle the shortcut list |
| `close` | Close any open panel |
| `toggleFox` | Show or hide the desktop fox |
| `theme <Wind\|Orbit\|Porcelain>` | Set the theme. Returns the active theme |
| `nextTheme` | Switch to the next theme. Returns the active theme |
| `terminal` | Start `foot` |
| `files` | Start `thunar` |
| `agent` | Return the coding agent state, or `none` without a session |
| `pauseAgent` | Ask the coding agent to pause before its next command |
| `resumeAgent` | Let a paused coding agent continue |

`qs -p /usr/share/kazeni/quickshell/shell.qml ipc show` lists the registered functions.

Layer namespaces for `layerrule`: `kazeni-wallpaper`, `kazeni-kitsu`, `kazeni-bar`, `kazeni-popup`, `kazeni-notification`, `kazeni-osd`.

## Runtime requirements

- `quickshell` built with Hyprland, Wayland layer-shell, PipeWire, notifications and UPower support (the Arch package is).
- `qt6-imageformats` to decode the WebP assets.
- `wl-clipboard` and `jq` for the clipboard history, `hyprsunset` for night light, `brightnessctl` for the backlight and `kazeni-screenshot` with `grim`, `slurp` and `libnotify` for screenshots. Without one of them only that feature is missing.
- `foot` and `thunar` for the built-in actions. The Manrope font is optional; another font is used if it is missing.
- Assets in `/usr/share/kazeni/assets/`: `wind.webp`, `orbit.webp`, `porcelain.webp` and `fox.webp` (a 2×2 sheet: alert, asleep, happy, curious). Set `KAZENI_ASSETS=/path` to use another directory during development.
