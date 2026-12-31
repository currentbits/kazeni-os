# Arrange and mirror displays

Open **System settings → Display**. Select a connected display by its connector name or select it in the diagram. The diagram shows each extended display at its logical size after scaling and rotation. A source and its mirrors share a rectangle.

## Arrange an extended desktop

Drag the selected display to an edge of another display. With keyboard focus in the diagram, use the arrow keys to place the selected display on that side of its neighbour. Choose **Apply display settings**. Kazeni keeps the other extended displays at the positions shown in the diagram. You can also choose an automatic direction from **Position**.

Choose **Yes** within 15 seconds to keep the layout. Press **No** or close the question to restore the previous settings immediately. Hyprland also restores them when the timer expires, including if System Settings exits during the trial.

## Mirror a display

Select the display that should show a copy. Under **Show on this display**, choose **Mirror** followed by the source connector, then apply and confirm the change. To give that display its own desktop again, choose **Extend desktop** and apply. Extend a mirror before changing its source. Hyprland moves workspaces off an output when it becomes a mirror.

If the source is unplugged, the remaining display runs independently. Kazeni restores the confirmed mirror when the source returns. If removing a display leaves a gap in a layout with explicit positions, Kazeni temporarily uses automatic positioning to keep that desktop reachable. The confirmed positions return when the displays form a connected layout again.

## Use monitor profiles

Choose **Save current layout as a profile** and give the layout a name. A profile stores the connected display set and its positions, modes, scales and mirror sources. To restore it, connect that set of displays, select the profile, choose **Apply profile**, and confirm within 15 seconds. The confirmed layout becomes the current layout. **Delete profile** removes the saved preset.

Displays with a unique make, model and serial number can return on a different connector. Use the same connectors for displays with indistinguishable identities. A profile whose saved mode is no longer available needs a new snapshot.

An output-specific rule in your own `hyprland.lua`, including a `desc:` rule, takes precedence. A display trial that would change an output covered by such a rule is refused as a whole. This can affect a diagram move or profile involving more than one output. Change those rules in your Hyprland configuration.

## Settings file

Confirmed settings live in `displays` in Kazeni's `settings.json`. An entry can use logical coordinates such as `"-1920x0"` for its `position`. Mirror entries use `mirror` for the source connector and, when available, `mirror_description` for the source identity. The optional `display_profiles` object maps profile names to lists of display entries. Choosing a profile copies its entries for the connected displays into `displays` after confirmation.
