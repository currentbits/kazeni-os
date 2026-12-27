# Everyday keys and tools

[Documentation](README.md) · [Desktop shell](../desktop/quickshell/README.md) · [System settings](settings.md)

Press **Super+F1** for a list of all shortcuts. Super is the Windows key, or Command on a Mac keyboard. Type to search the list. Select a shortcut of Kazeni and press **Enter** to run it. Your own shortcuts and groups of keys, such as the arrow keys, are listed but do not run from there. You can also open the list from the launcher with **Super+Space**.

The list is read from the running desktop. It always shows the keys that work now, including [your own](#your-own-shortcuts-and-monitor-settings).

## Shortcuts

| Keys | Action |
| --- | --- |
| Super+Space | Search and launch |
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

Hold Super and drag with the left mouse button to move a window, or with the right button to resize it. The number keys work in every keyboard layout. The bar shows workspaces 1 to 4, and higher ones when you use them.

## Screenshots

| Keys | Picture |
| --- | --- |
| Print Screen or Super+Shift+S | Draw an area, or click a window. A click on the empty desktop takes the whole monitor. **Esc** cancels |
| Super+Print Screen | The active window. Alt+Print Screen works too on some keyboards, but Linux often takes it for itself |
| Shift+Print Screen | The whole monitor |

The picture is saved in `Pictures/Screenshots` and copied, so that you can paste it. A message offers **Open** and **Show in folder**. The buttons stay in the notification centre for ten minutes. All three are also in the launcher. In a terminal, `kazeni-screenshot screen --delay 5` waits five seconds first.

## Volume, brightness and media keys

The volume, mute, microphone, brightness and media keys show a small indicator at the bottom of the screen. They also work while the screen is locked, but the lock screen hides the indicator. The volume stops at 100%. The brightness keys control the built-in display. The lowest step is about 1% of its light, so the picture stays visible. The media keys control the player that is playing, or else the one that you used last.

The **Control centre** has the same controls. It shows brightness, the microphone and the media player only when the computer has them. Brightness of external monitors is not supported.

## Clipboard history

Press **Super+Shift+V** to see the last 50 texts that you copied. Type to search, press **Enter** to copy an entry again, then paste it. Pictures and texts above 64 KiB are left out.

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
