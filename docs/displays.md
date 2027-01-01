# Arrange and mirror displays

Open **System settings → Display**. Select a connected display by its connector name or select it in the diagram. The diagram shows each extended display at its logical size after scaling and rotation. A source and its mirrors share a rectangle.

## Arrange an extended desktop

Drag the selected display to an edge of another display. With keyboard focus in the diagram, use the arrow keys to place the selected display on that side of its neighbour. Choose **Apply display settings**. Kazeni keeps the other extended displays at the positions shown in the diagram. You can also choose an automatic direction from **Position**.

Choose **Yes** within 15 seconds to keep the layout. Press **No** or close the question to restore the previous settings immediately. Hyprland also restores them when the timer expires, including if System Settings exits during the trial.

## Mirror a display

Select the display that should show a copy. Under **Show on this display**, choose **Mirror** followed by the source connector, then apply and confirm the change. To give that display its own desktop again, choose **Extend desktop** and apply. Extend a mirror before changing its source. Hyprland moves workspaces off an output when it becomes a mirror.

If the source is unplugged, the remaining display runs independently. If removing a display leaves a gap in a layout with explicit positions, Kazeni temporarily uses automatic positioning to keep the desktop reachable.

## Reconnect a dock

When you confirm a display change, Kazeni remembers the arrangement for the full set of enabled displays. You can keep different modes, scales, positions and mirror sources for the same laptop with each dock and on its own. Kazeni restores the most recent arrangement for the matching set, including when you sign in with those displays already connected. It keeps up to 16 sets. A uniquely identified display with a serial number can return on a different connector. Displays without a unique serialised identity use their saved connectors.

If you unplug a monitor during a trial, the trial reverts and the settings for the remaining set take effect. For a set you have never confirmed, Kazeni uses your existing per-monitor settings and Hyprland defaults. If a saved mode is no longer offered, Kazeni uses the display's preferred mode.

**Use the monitor’s own settings** clears the selected monitor's preferences for the current set and any older per-monitor entry for that monitor. **Forget monitors that are not connected** also removes remembered arrangements that contain those monitors.

## Use monitor profiles

Choose **Save current layout as a profile** and give the layout a name. A profile stores the connected display set and its positions, modes, scales and mirror sources. To restore it, connect that set of displays, select the profile, choose **Apply profile**, and confirm within 15 seconds. The confirmed layout becomes the current layout. **Delete profile** removes the saved preset.

Displays with a unique make, model and serial number can return on a different connector. Use the same connectors for displays with indistinguishable identities. A profile whose saved mode is no longer available needs a new snapshot.

An output-specific rule in your own `hyprland.lua`, including a `desc:` rule, takes precedence. A display trial that would change an output covered by such a rule is refused as a whole. This can affect a diagram move or profile involving more than one output. Change those rules in your Hyprland configuration.

## Settings file

Kazeni stores confirmed sets in `display_arrangements` in `settings.json`, with the most recently confirmed set first. Each set is a list of display entries. The older `displays` list supplies per-monitor settings when there is no matching set. An entry can use logical coordinates such as `"-1920x0"` for its `position`. Mirror entries use `mirror` for the source connector and, when available, `mirror_description` for the source identity. The optional `display_profiles` object maps profile names to lists of display entries. Confirming a profile application remembers its arrangement for that connected set.
