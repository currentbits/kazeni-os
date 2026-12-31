# Everyday keys and tools

[Documentation](README.md) · [Desktop shell](../desktop/quickshell/README.md) · [System settings](settings.md)

Press **Super+F1** for a list of all shortcuts. Super is the Windows key, or Command on a Mac keyboard. Type to search the list. Select a shortcut of Kazeni and press **Enter** to run it. Your own shortcuts and groups of keys, such as the arrow keys, are listed but do not run from there. You can also open the list from the launcher with **Super+Space**.

The list is read from the running desktop. It always shows the keys that work now, including [your own](#your-own-shortcuts-and-monitor-settings).

## Command menu

Press **Super+Space** or click the K in the bar. Type to search everything, or choose **Applications**, **Settings**, **Tools** or **System**. Use **Ctrl+Tab** and **Ctrl+Shift+Tab** to change categories without clearing the search. Choose **All** to search across categories again.

Use the arrow keys to select a result and press **Enter** to open it. **Page Up** and **Page Down** move a page at a time and stop at either end. The counter shows your position in longer lists. Click the × beside the search to clear it without changing categories. For actions such as **Log out** and **Remove safely**, you must select the row first, even if it is the only result. You can also click a row. **Esc** closes the menu.

## Drop-down terminal

Press **Super+T** or choose **Drop-down terminal** in **Tools**. Press the shortcut again to hide the terminal. Commands keep running while it is hidden. You can bring it back on another workspace.

To end the session, type `exit` at the shell prompt. The next time you open the drop-down terminal you get a fresh shell. **Super+Return** still opens a separate terminal.

## Scratchpad

Press **Super+Shift+N** or choose **Tools → Scratchpad** in the [command menu](#command-menu). Write a note and press **Esc** to put it away. Open it again from any workspace. Kazeni saves automatically as you type. **Ctrl+S** saves immediately. If saving fails, keep the session open and choose **Retry** or copy your text somewhere else before signing out.

The scratchpad keeps one plain-text note per account in `${XDG_STATE_HOME:-~/.local/state}/kazeni/scratchpad/note.txt`. It is stored locally with owner-only permissions. It is not a password manager. Disposable agent desktops have no scratchpad.

## Web apps

Open **Super+Space → Applications → Web apps**. Enter a name and a full address such as `https://example.com` or `http://localhost:3000`. Choose **Add web app**. You can now search for the name in the command menu or select it in **Web apps** and choose **Open**.

Each site opens in its own window and shares your Chromium profile, including sign-ins and site data. If you removed Chromium, install it from the Store to open a web app. Use a regular site address without private links or tokens. The shortcut stores its address in your applications folder.

Select an entry and choose **Remove** to delete its launcher shortcut. Removing the shortcut leaves the site's data in Chromium.

## Shortcuts

| Keys | Action |
| --- | --- |
| Super+Space | [Command menu](#command-menu) |
| Super+Shift+N | [Scratchpad](#scratchpad) |
| Super+T | Show or hide the [drop-down terminal](#drop-down-terminal) |
| Super+Return, Super+E | Terminal, files |
| Super+Tab | [All windows and workspaces](overview.md) |
| Alt+Tab, Alt+Shift+Tab | Next or previous window on this workspace |
| Super+Q or Alt+F4 | Close the window |
| Super+F, Super+Shift+F | Maximise, full screen |
| Super+V, Super+J | Float or tile, change the split direction |
| Super+arrow | Go to the window on that side. Add Shift to move the window |
| Super+Alt+arrow | Move the window to the monitor on that side |
| Super+1 to 9 | Go to a workspace. Add Shift to move the window |
| Super+Ctrl+Left or Right | Previous or next workspace |
| Super+S, Super+N | Control centre, [notifications](notifications.md#desktop-notification-centre) |
| Super+A, Super+K | [Agent commands](commands.md), [Kitsu](kitsu.md) |
| Super+Shift+V | [Clipboard history](#clipboard-history) |
| Super+L | [Lock the screen](session.md) |
| Print Screen | [Screenshot](#screenshots) |

Hold Super and drag with the left mouse button to move a window, or with the right button to resize it. The number keys work in every keyboard layout. The bar shows workspaces 1 to 4, and higher ones when you use them. The numbers are [local to each monitor](overview.md#workspace-numbers-on-several-monitors).

## Bar controls

Click the clock or open **Calendar** from **Tools** in the [command menu](#command-menu). Use the arrows beside the month to go back or forward. **Today** returns to the current month. The calendar uses your regional settings.

The right end of the bar has three controls. If the screen is narrow, press **Super+S** to reach them in the Control centre.

- **Network** lets you turn Wi-Fi on or off, choose a network or edit saved connections.
- **Audio** lets you change the volume, mute the speakers or microphone, and open the mixer for individual apps and devices. You can also scroll over the speaker or the Control centre button to adjust the volume.
- **Bluetooth** lets you switch the radio on or off and open the device manager to pair devices.

Press **Esc** or click outside a panel to close it.

## USB drives

On an installed system, a USB drive shows its name and size when you plug it in. Choose **Open** to mount its file systems and open the first one in Files. Open a drive or choose **Remove safely** later from the Control centre or the launcher. Files can also open a volume from its sidebar. An encrypted drive asks for its passphrase.

Wait for the message that says you can unplug the drive. If a program is using it, close the files or window and try again. Unlock the screen before opening a drive.

## Screenshots

| Keys | Picture |
| --- | --- |
| Print Screen or Super+Shift+S | Draw an area, or click a window. A click on the empty desktop takes the whole monitor. **Esc** cancels |
| Super+Print Screen | The active window. Alt+Print Screen works too on some keyboards, but Linux often takes it for itself |
| Shift+Print Screen | The whole monitor |

The picture is saved in `Pictures/Screenshots` and copied, so that you can paste it. A message offers **Open** and **Show in folder**. The buttons stay in the notification centre for ten minutes. All three are also in the launcher. In a terminal, `kazeni-screenshot screen --delay 5` waits five seconds first.

### Review before sharing

Open **Review before sharing** from the launcher or Control centre. Choose **Only the active window** to exclude covering windows. The area and monitor choices include everything visible there. **Ctrl+Print Screen** starts an area review directly. The quick shortcuts above still save and copy immediately.

**Redact** covers a rectangle with solid black. Drag across the private detail, or focus the canvas and move with the arrow keys. Press Enter at each corner. Hold Shift to move ten pixels at a time. The tool menu also offers Crop, Arrow, Text, Number and Pick colour. The picker reads the edited pixel and shows its HEX and RGB values. Use **Ctrl+Z** to undo and **Ctrl+Shift+Z** to redo.

The review stays in memory. **Save PNG** (**Ctrl+S**) writes to `Pictures/Screenshots`. **Copy PNG** (**Ctrl+Shift+C**) sends the edited image to the clipboard, where your history settings apply. Each export contains only the visible, flattened pixels. Press **Esc** or lock the screen to discard the review. Files and copies you already exported remain subject to the usual file and clipboard settings.

For a longer page, choose **Scrolling area** and draw a rectangle over the content. Leave scrollbars, moving banners and animations outside it. Choose **Capture next**, scroll down a little while the preview is hidden and leave at least half the previous view visible. The preview returns after four seconds. Check the join before continuing. If the overlap is uncertain, Kazeni keeps the accepted frames. Choose **Review screenshot** to edit the result. A capture is limited to 64 frames, 16,000 pixels in height and 16 million pixels in total.

For local OCR, install **English screenshot OCR** (`tesseract-data-eng`) from the Store. This pulls in Tesseract. Redact and crop first, then choose **Recognize text**. Kazeni reads the edited pixels locally. Check the draft before copying. Editing the picture later cannot retract text you already copied.

## Screen sharing

Start sharing in Chromium or another app that uses the screen sharing portal. Choose a monitor, a window or **Draw an area**. Use **Cancel** or **Esc** to dismiss the picker. When the bar says **Screen shared**, use the app that started sharing to stop it.

Choose the window again if Chromium asks separately for the preview and the stream. You can move or resize a shared window. Closing it ends its share. If another share is still active, the bar keeps showing **Screen shared**.

The [first 0.55.1 image](image-history.md#resize-regression-trial-on-installed-0551) predates the resize fix. On that build, if the picture freezes or closing the window leaves sharing active, stop sharing in the app.

## Screen recording

Focus the window you want, then choose **Record screen** from the launcher or Control centre. Choose **Record only the active window** to keep other windows out of the video, even when they cover it. The recording follows the window across displays and stops when you close it. Resizing fits the picture into the original video size, with black bars if needed. If Kazeni cannot capture the window on its own, it stops.

Choose **Draw an area** or **Record the whole monitor** to include everything that appears there. Sound is off by default. **System sound** can include other apps even when you record only one window. Choose **Microphone** to record your voice.

To record one playback stream, start playback, choose **Application sound**, then select the app and stream. Choose **Record only the active window**. The video window and sound source are independent. One browser stream can include several tabs. If you cannot identify a stream, leave sound off. **Refresh** updates the list and clears the choice. If the stream has already closed, choose again. If it disconnects during recording, Kazeni warns you and the rest of the video is silent.

**Camera** starts off. Select a camera to preview it for an isolated window recording. Drag the preview to position the overlay, then use its resize handle or size slider. Check the camera indicator during recording. If the device stops delivering frames, Kazeni drops the overlay and keeps recording the window.

**Super+Shift+R** starts an area recording without sound. Press it again or click the timer in the bar to stop. Locking the screen also stops the recording. The finished file goes in `Videos/Recordings`, with **Open** and **Show in folder** in the notification. Kazeni keeps the Matroska file if it cannot finish the MP4.

### Edit a recording

Choose **Edit** on the saved notification or **Edit recording** from the launcher or Control centre. Open an MP4 or MKV, adjust the start and end sliders or enter seconds, and use **Play selection** to preview with mpv. Choose a quality preset and check the size estimate. Actual size depends on the content. **Export MP4** creates a new file beside the original. Cancelling an export or running out of space leaves the original in place.

## Desktop dictation

Choose a local English Whisper model in [Kitsu’s voice settings](command-centre.md). Open **Dictate text** from the launcher or Control centre. Use **Start** and **Stop** or hold the talk button. From another window, use **Super+Shift+D** to start and stop, or hold **Super+D** while speaking. Check the microphone indicator. Each recording lasts at most 15 seconds.

Review the text and correct any mistakes. If you started with a shortcut in GNOME Text Editor, return to the same document and cursor and press **Super+Alt+D** to confirm insertion. Kazeni checks the destination again. For a browser or another app, use **Copy draft** and paste it yourself while the draft is open. Never paste private text into a password field or a terminal. Kazeni does not send the draft or press Enter. Escape or session lock discards the draft. Explicit copies can enter clipboard history according to your preferences.

## Volume, brightness and media keys

The volume, mute, microphone, brightness and media keys show a small indicator at the bottom of the screen. They also work while the screen is locked, but the lock screen hides the indicator. The volume stops at 100%. The brightness keys control the built-in display. The lowest step is about 1% of its light, so the picture stays visible. The media keys control the player that is playing, or else the one that you used last.

The **Control centre** has the same controls. It shows brightness, the microphone and the media player only when the computer has them. For a supported external monitor use [Display → External brightness](settings.md#external-brightness).

## Presentation mode

Press **Super+S** and turn on **Presentation mode**. While the shell is running, the bar asks Hyprland to prevent idle lock and sleep. Banners, agent counts and window titles on the bar and overview disappear. Switch it off to resume the usual quiet schedule. The switch resets at sign-out. You can still press **Super+L** to lock manually on an installed desktop.

Visible windows, workspace names and anything you open yourself, including the notification centre and agent console, can still appear on a shared display. Close private windows before mirroring. To show a launcher strip on each monitor, turn on the optional [dock](dock.md) in the same control centre.

## Clipboard history

Use [Super+Alt+C and Super+Alt+V](gestures.md) to copy and paste in supported applications. Press **Super+Shift+V** to search up to 50 entries, pin a copy or pause collection. Press **Enter** to copy an entry again, then paste it. [Image history](clipboard.md) is optional. The history clears on lock by default.

- The history is kept in memory only. It ends when you sign out or when the desktop shell restarts.
- Passwords are left out when the password manager marks them with `x-kde-passwordManagerHint`. Not every password manager does this. A password that you copy from another place, such as a web page, does appear.
- **Clear** empties the history and the clipboard.
- There is no clipboard history in the desktops of agents.

## Night light

Open the **Control centre** with **Super+S**. **Night light** makes the colours warmer. **Automatic** turns it on at 20:00 and off at 07:00. You can still use the switch by hand in between. Your choice then stays until the next change at 20:00 or 07:00, also when you sign out. Night light needs a graphics driver with colour correction. Many virtual machines do not have it.

## Apps and default programs

A new installation has these apps. The installer needs no network for them.

| App | For |
| --- | --- |
| Chromium | Web pages and links |
| mpv | Videos and music |
| Papers | PDF documents |
| Xournal++ | Handwritten notes, also on PDF documents |
| Text Editor | Plain text files |
| Calculator | Sums and conversions |
| File Roller | Archives such as zip and tar |
| btop | What uses the processor, memory and disks. It opens in Terminal |
| Ristretto | Pictures |

Noto fonts show most languages of the world, emoji, and Chinese, Japanese and Korean in the terminal, the shell and other programs. Chinese, Japanese and Korean share many characters with different forms. Kazeni chooses the forms of the language of the text or of the system, for example Japanese forms when the system language is Japanese. The rule is `/etc/fonts/conf.d/64-kazeni-cjk.conf`. Delete that link to use fontconfig's own choice. More apps come from [Add your apps](session.md#first-start) or the [Store](store.md). Each app can be removed in the Store, and an update does not bring it back.

Opening a file in Files uses the program in the table above. These defaults are in `/usr/share/applications/hyprland-mimeapps.list` and apply to every account. Your own choices come first: choose **Open With** in Files, or run for example `xdg-mime default firefox.desktop x-scheme-handler/https`. They are saved in `~/.config/mimeapps.list`, which updates never change.

### mpv

`/etc/mpv/mpv.conf` lets mpv use the graphics card to decode video where the driver can. It also lets mpv draw with the processor when there is no graphics acceleration, as in many virtual machines. Without that, mpv plays only the sound there. Your own `~/.config/mpv/mpv.conf` comes after it.

### Chromium

Chromium runs natively on Wayland and follows the dark theme. A new account gets `~/.config/chromium-flags.conf`, which asks Chromium to decode video on the graphics card where a VA-API driver exists. Change or delete that file as you like. Kazeni adds no account, bookmark, extension or service to Chromium, and sends nothing itself. Chromium has its own defaults: it can still contact Google and other services, for example for search suggestions and updates of its components. You can change that in its settings.

Kazeni starts no keyring service, so Chromium does not ask for a keyring password. Chromium then keeps saved passwords in its profile in your home directory, encrypted with a key that is the same on every computer. This is Chromium's own choice when no keyring runs. Disk encryption protects them while the computer is off. Any program that runs as your user can read them. If you prefer, keep passwords in KeePassXC, or start Chromium with `--password-store=gnome-libsecret` after you install a keyring such as `gnome-keyring`.

## Firewall

Search for **Firewall** to see whether it is on or to allow a service such as SSH. New installations start with incoming access closed. See [Firewall in System settings](settings.md#firewall).

## Printing

Open [Printers](settings.md#printers) in System settings to add a driverless network or USB printer. Choose the printer in the application's **Print** dialog. In Files, open the document in its app before printing.

## Previews in the file manager

Thunar shows previews of pictures, videos and PDF files. Pictures open in Ristretto.

## Your own shortcuts and monitor settings

[System settings](settings.md#shortcuts) changes Kazeni's shortcuts, adds your own and keeps your monitor settings, without code. For everything else, create the file `~/.config/kazeni/hyprland.lua`. Kazeni loads it after its own settings and after the [choices of System settings](settings.md#the-settings-file), so it has the last word. Updates never change it.

```lua
-- A new shortcut. The description appears in the list on Super+F1.
hl.bind("SUPER + B", hl.dsp.exec_cmd("firefox"), { description = "Browser" })

-- Replace a shortcut: remove the old one first.
hl.unbind("SUPER + E")
hl.bind("SUPER + E", hl.dsp.exec_cmd("foot yazi"), { description = "Files" })

-- A second monitor to the right of the first one.
hl.monitor({ output = "HDMI-A-1", mode = "1920x1080@60", position = "auto-right", scale = 1 })

-- The number keys have codes: 1 is code:10, 2 is code:11, and 9 is code:18.
hl.unbind("SUPER + code:10")
hl.bind("SUPER + code:10", hl.dsp.exec_cmd("foot"), { description = "Terminal" })
```

Search for **Reload Hyprland configuration** in the launcher to apply a change. `hyprctl monitors` lists the names of your monitors. The [Hyprland wiki](https://wiki.hypr.land/) describes all options.

Kazeni limits what a mistake in this file can do:

- When the file has an error, a message names the line. Everything from Kazeni keeps working.
- When no screen is left ten seconds after loading, Kazeni switches the file off and the screen comes back.
- When two sessions in a row end within ten seconds of loading the file, for whatever reason, Kazeni skips it at the next sign-in. So if the file sends you back to the sign-in screen, sign in again until the desktop stays.

A message then says that your own file is off. Change the file, or select **Try again** to load the same file once more. The message stays in the notification centre.

Kazeni only watches the first ten seconds. A file that ends the session later is not skipped. To repair it without the desktop, press **Ctrl+Alt+F3**, sign in with your name and password, and run `mv ~/.config/kazeni/hyprland.lua ~/hyprland-old.lua`. **Ctrl+Alt+F1** goes back to the sign-in screen. After a crash you first see the recovery screen of Hyprland. Press **Super+M** to leave it, then sign in again.

The file is not loaded in the desktops of agents.
