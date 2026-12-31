# Optional desktop dock

The dock starts off. On the owner desktop, open Control Centre and turn on **Show dock**. Each connected display gets a dock on the selected edge.

Click an application to focus its most recently used window on that display. For a pinned app with windows only on another display, the dock focuses the most recently used window there. If a pinned app has no windows, it opens a new one. The dot below an icon indicates a running app on that display, and the longer mark indicates the focused app.

Right-click a running app with a desktop launcher and select **Pin to dock**. Right-click a pin to remove it. Drag a pinned icon onto another pin to change their order. Scroll over the icons when there are more than the dock can fit. Apps on regular workspaces appear on the display that owns their workspace.

Open the sliders button to choose the left, bottom or right edge, change icon size, or turn on **Auto-hide**. With auto-hide on, touch the short accent strip at the display edge with the pointer to reveal the dock. A dock with auto-hide off reserves space for itself. The dock uses the current Wind, Orbit or Porcelain palette and respects **Reduce motion**.

Display placement, icon size, auto-hide and pin order are shared across displays. The owner desktop saves these choices in `$XDG_STATE_HOME/kazeni/dock.json` (usually `~/.local/state/kazeni/dock.json`). Agent guests have no dock controls.

Tests cover application grouping, focus selection and pin order. On an installed 0.57 desktop in QEMU, we enabled the dock in Control Centre and verified that each of two virtual displays at 100% and 200% scale had its own dock. Edge reveal and dragging pins still need a live test.
