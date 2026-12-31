# Default apps

Open **System settings → Default apps** to choose which installed apps open web links, folders, text, images, video, PDFs and email links. You can also choose which terminal Super+Enter opens.

Each picker shows installed apps that advertise support for the category. A category may cover several file types. Choose an app to use it for the whole category. The current setting says **Varies by file or link type** when the associated apps differ. Apps can still offer their own **Open With** menu for individual files and formats.

**Restore Kazeni defaults** selects Chromium, Foot, Thunar, Text Editor, Ristretto, mpv and Papers. It clears the email choice made in the page. A Kazeni installation can start without an email app. Install one such as Thunderbird to handle email links.

File and link choices use the freedesktop associations in your account’s `mimeapps.list` under `$XDG_CONFIG_HOME` (usually `~/.config`). More specific desktop association files can override these choices. Kazeni keeps the regular terminal choice under `kazeni/terminal` in the same configuration directory. The drop-down terminal uses Foot so it can keep its shell running between openings.
