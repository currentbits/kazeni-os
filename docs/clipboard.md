# Clipboard history

On a personal desktop, press **Super+Shift+V** to open clipboard history. Type to search the full text of an entry or an image's format and size. Use the arrow keys to select an entry and **Enter** to copy it. Paste it into the destination app as usual.

Use **Pin** or **Ctrl+P** to keep an entry at the top and protect it from automatic eviction. The same control unpins it. **Delete** or **Ctrl+Delete** removes the selected entry. **Clear all** empties the history, including pins, and clears the active clipboard selection.

**Pause** suspends additions to history. You can still search and use existing entries. **Resume** continues with new copies. The pause lasts until you resume or the shell restarts.

Image history is off by default. When enabled in **System settings → Appearance → Clipboard history**, history can store PNG and JPEG clipboard offers, including PNG screenshots. Disable image history to remove all previously captured images. The list shows the format, size and time of an image.

The shell stores up to 50 entries and 16 MiB of clipboard payloads in memory. Individual limits are 64 KiB for text and 4 MiB for images. When space runs out, the oldest unpinned entries go first. If pins fill the limit, an entry that cannot fit is dropped. Pins last for the shell session. A screen lock clears the history by default. If you turn off that setting, existing entries become available again when you unlock. The shell skips additions while locked.

The history skips clipboard offers that Wayland's clipboard tool reports as sensitive. Apps need to mark their sensitive copies for automatic exclusion. Agent desktops have no clipboard history.
