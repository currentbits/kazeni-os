# Workspace and window overview

[Shell controls](../desktop/quickshell/README.md) · [Desktop and design](design.md)

Press **Super+Tab** to see every Hyprland workspace and its windows on the focused monitor. Press **Super+Tab** again or **Esc** to close it.

## What it shows

- **Workspace strip.** Each workspace appears as a card with a miniature of its real window arrangement and the application icons. On one display the strip includes workspace 1, the current workspace, workspaces with windows and the next free number. With several displays the focused display comes first, with an empty slot for a new workspace. A green dot marks the active workspace on each display.
- **Stage.** The selected workspace is drawn large over a dimmed copy of the current wallpaper. Windows keep their real positions and proportions. Each card shows the application icon, window title and application name. Floating and full-screen windows are labelled. A green dot marks the focused window. Windows without known geometry are arranged in a grid.
- **Live data.** The overview reads Hyprland's workspace and client lists through Quickshell. It refreshes when windows open, close, move or change workspace.

The overview never captures window contents. Cards are composed from titles, geometry and icon-theme images, so a document name or other sensitive information in a window title can still appear. Special (scratchpad) workspaces are not shown.

Outside a Hyprland session the overview says that it needs Hyprland and shows no windows.

## Workspace numbers on several monitors

Two monitors can each show workspace 1. Press **Super+2** to change the focused display to its own workspace 2. Add **Shift** to take the focused window with you. Scrolling over a bar cycles through the active workspace and those with windows on that display. In the overview, use **PgUp** and **PgDn** to reach another display’s cards.

The numbers refer to the current desktop session. Hyprland and your own Lua rules use unique IDs across all monitors. Restarting the shell or changing which monitors are connected can change the numbers. When only one display remains, the bar shows the Hyprland IDs again.

## Layout, names and order

On the owner desktop, select a workspace and press the **Layout** button or **F3** to cycle through **Dwindle**, **Scrolling** and **Floating**. Dwindle is the default split layout. Scrolling puts tiles in native Hyprland columns that can extend beyond the display. Switch to Floating to let windows overlap and move freely. Returning to a tiled layout puts windows that Kazeni floated back into tiling. Windows that were already floating keep their floating state. Hyprland rebuilds the tiled arrangement when switching algorithms. **Super+J** changes the split direction while using Dwindle.

Press **Rename** or **F2** to edit the selected workspace’s display name. Save an empty name to clear it. Use **Move workspace left** or **Move workspace right** to reorder cards within their display. The bar and overview show the chosen order and retain the workspace numbers used by shortcuts.

Kazeni saves layout, name and order by Hyprland workspace ID in `$XDG_STATE_HOME/kazeni/workspaces.json` (usually `~/.local/state/kazeni/workspaces.json`). The choices apply again after sign-in. Agent guests use the default workspace settings.

## Controls

| Input | Effect |
| --- | --- |
| ← ↑ ↓ → | Select the nearest window in that direction. Left and Right continue onto the previous or next workspace |
| Tab, Shift+Tab | Cycle through every window on every workspace |
| PgUp, PgDn, Ctrl+← / Ctrl+→ | Select the previous or next workspace |
| Home, End | Select the first or last window on the workspace |
| Shift+PgUp, Shift+PgDn | Move the selected window to the previous or next workspace in the strip |
| Shift+← ↑ ↓ → | Swap the selected window with a nearby window in that direction |
| Delete | Ask the selected window to close |
| F2, F3 | Rename the workspace or cycle its layout on the owner desktop |
| Ctrl+Shift+← / Ctrl+Shift+→ | Reorder the workspace within its display on the owner desktop |
| 1–9, 0 | Switch to workspace 1–9 or 10 on the focused monitor and close |
| Enter, Space | Focus the selected window, or switch to the selected empty workspace |
| Esc | Cancel a drag, otherwise close |
| Click a window | Focus it |
| Click × on a window card | Ask that window to close |
| Click a workspace | Preview it in the stage. Click it again or double-click to switch |
| Scroll over the stage | Select the previous or next workspace |
| Drag a window onto a workspace | Move it there without following it (`follow = false`) |
| Drag a window onto another window in the stage | Swap their positions. Both windows must be tiled or both floating, with neither fullscreen nor pinned |
| Click outside the overview | Close |

Focusing a window on another workspace or monitor switches to it. The overview sends validated [Lua actions](https://wiki.hypr.land/configuring/code-snippets/) over the Hyprland socket, including `hl.dsp.focus` and `hl.dsp.window.move`. Closing uses Hyprland’s close request, so applications can offer to save before exiting.

## Limitations

- Window cards are not live previews. Thumbnails are deliberately left out to avoid showing private content.
- The overview opens on one monitor. Workspaces on other monitors appear in the strip, laid out against their own monitor.
- Preferences attach to workspace IDs. Monitor changes can affect which local number a workspace displays.
- A workspace’s windows and their geometry belong to the current desktop session.

## Development trial

On a desktop running Hyprland 0.57.2 with the current Kazeni shell and Hyprland configuration installed:

1. Open at least three terminals in workspace 1. In the overview, select Scrolling and check that all three remain selectable, including columns beyond the visible screen. Go back to the workspace and move focus between the columns.
2. Manually float one window before selecting Floating. Open another window there. Move a Kazeni-floated window to a tiled workspace, then return the original workspace to Dwindle. Check that the manually floated window stays floating and the other windows tile.
3. Rename a workspace and move it one position in the strip. Check its bar label and number shortcut. Sign out and back in, then check the name, order and layout.
4. Move a window with both drag and **Shift+PgDn**, swap with drag and **Shift+arrow**, and close an expendable window with **Delete** and another using **×**.
5. On two displays, repeat the move across displays, then disconnect and reconnect one display. Check access to the moved window and the remaining number shortcuts. In an agent guest, check that workspace preferences are unavailable and the existing overview still works.
