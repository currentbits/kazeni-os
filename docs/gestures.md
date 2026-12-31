# Touchpad gestures and clipboard shortcuts

Open **System settings → Keyboard & pointer → Touchpad gestures**. You can assign each horizontal or vertical swipe with three or four fingers to workspace switching, the window overview, search or **Off**.

By default, swipe left with three fingers to go to the next workspace, or right to go back. With more than one display, this uses the same workspace order as the next and previous workspace keyboard shortcuts for the active display. Swipe vertically with four fingers to toggle the overview. The other swipes are off. Short and cancelled swipes do not trigger an action.

Each finger count and axis has one action. Choosing a new action replaces the previous one for that swipe. Keyboard shortcuts and swipes can invoke the same action independently. If you define the same swipe in your own Hyprland configuration, set that swipe to **Off** here so Hyprland can register your binding without a duplicate. **Restore keyboard and pointer defaults** also resets your swipes.

**Super+Alt+C** copies and **Super+Alt+V** pastes in Foot, other supported terminals and apps that support Ctrl+Insert to copy and Ctrl+V to paste. Foot’s usual Ctrl+Shift+C and Ctrl+Shift+V still work, and Ctrl+C still interrupts terminal commands. Other terminal emulators may use different clipboard shortcuts. Super+Shift+V still opens clipboard history. System settings treats the desktop clipboard chords as fixed shortcuts when checking for conflicts.
