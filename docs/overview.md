# Workspace and window overview

[Shell controls](../desktop/quickshell/README.md) · [Desktop and design](design.md)

Press **Super+Tab** to see every Hyprland workspace and its windows on the focused monitor. Press **Super+Tab** again or **Esc** to close it.

## What it shows

- **Workspace strip.** Each workspace appears as a card with a miniature of its real window arrangement and the application icons. Workspace 1, the current workspace, workspaces with windows and the next free number are always listed. A green dot marks the current workspace.
- **Stage.** The selected workspace is drawn large over a dimmed copy of the current wallpaper. Windows keep their real positions and proportions. Each card shows the application icon, window title and application name. Floating and full-screen windows are labelled. A green dot marks the focused window. Windows without known geometry are arranged in a grid.
- **Live data.** The overview reads Hyprland's workspace and client lists through Quickshell. It refreshes when windows open, close, move or change workspace.

The overview never captures window contents. Cards are composed from titles, geometry and icon-theme images, so a document name or other sensitive information in a window title can still appear. Special (scratchpad) workspaces are not shown.

Outside a Hyprland session the overview says that it needs Hyprland and shows no windows.

## Controls

| Input | Effect |
| --- | --- |
| ← ↑ ↓ → | Select the nearest window in that direction. Left and Right continue onto the previous or next workspace |
| Tab, Shift+Tab | Cycle through every window on every workspace |
| PgUp, PgDn, Ctrl+← / Ctrl+→ | Select the previous or next workspace |
| Home, End | Select the first or last window on the workspace |
| 1–9, 0 | Switch to workspace 1–9 or 10 and close |
| Enter, Space | Focus the selected window, or switch to the selected empty workspace |
| Esc | Cancel a drag, otherwise close |
| Click a window | Focus it |
| Click a workspace | Preview it in the stage. Click it again or double-click to switch |
| Scroll over the stage | Select the previous or next workspace |
| Drag a window onto a workspace | Move it there without following it (`follow = false`) |
| Click outside the overview | Close |

Focusing a window on another workspace or monitor switches to it. The overview only sends [Lua actions](https://wiki.hypr.land/configuring/code-snippets/) for `hl.dsp.focus` and `hl.dsp.window.move` over the Hyprland socket. Window addresses and workspace numbers are validated first, and nothing runs in a shell.

## Limitations

- Window cards are not live previews. Thumbnails are deliberately left out to avoid showing private content.
- The overview opens on one monitor. Workspaces on other monitors appear in the strip, laid out against their own monitor.
- Closing windows and creating named workspaces are not available from the overview.
