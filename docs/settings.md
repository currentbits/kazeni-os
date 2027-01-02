# System settings

On an installed Kazeni desktop, press **Super+Space** and open **System settings**. You can also open it from the **Control centre** with **Super+S**. To open one page directly, type its name in the same search, or what you want to change, such as "touchpad".

- **Wi-Fi** lists nearby access points and lets you scan again, connect, or turn the Wi-Fi radio on and off. **Connect** opens a terminal for NetworkManager to prompt for credentials. Use **Saved connections** to edit profiles, including hidden networks, wired connections and enterprise Wi-Fi.
- **Bluetooth** shows the adapter’s power state. **Manage Bluetooth devices** opens Blueman for discovery, pairing and connecting. The controls need a supported Bluetooth adapter.
- **Audio** controls default output volume and mute. **Audio devices and applications** opens the PipeWire audio mixer for device selection and per-application levels.
- **Display** sets the mode and scale of each active output, and with several monitors where each one goes. See [Displays](#displays).
- **Power** shows the active system power profile and lets you select a supported mode.
- **Agents** opens the [Agents panel](mission.md#agents-panel), [Kazeni Connect](connect.md) or [Usage](usage.md) after you choose a project.

The choices on the pages Shortcuts, Keyboard & pointer and Display, and the update check, are kept in [one readable file](#the-settings-file). Startup apps are kept in the [standard autostart folder](#startup-apps). Updates do not change either.

## Displays

Use the [display diagram](displays.md) to arrange outputs, mirror a monitor or save a layout as a profile. Open **Control centre** with **Super+S** to enable [presentation mode](daily-use.md#presentation-mode).

Choose a monitor, then its mode and scale, and choose **Apply display settings**. Choose **Yes** within 15 seconds to keep the new settings, or they go back. Kazeni keeps what you confirm. It knows the monitor by its make, model and serial number, so the settings stay when you plug it into another port. A monitor that does not report these is known by its port, such as `HDMI-A-1`.

With several monitors, **Position** places the chosen monitor left of, right of, above or below the others. Hyprland works out the exact place.

- A monitor that is not connected keeps its settings until it comes back. The page lists such monitors, and **Forget monitors that are not connected** removes them.
- Kazeni only asks a monitor for a mode that the monitor lists. When it does not list the saved mode, it uses its preferred mode and the page says so. The saved mode comes back when the monitor lists it again, for example after you plug it in again.
- Two monitors of the same make and model without serial numbers are told apart by their ports. When one of them is away, the other one keeps its own settings, and saving it keeps the settings of the one that is away.
- A mode without a rate, such as `1920x1080`, means the rate that the monitor lists for it, near 60 Hz.
- A rule in your own `hyprland.lua` for a monitor wins over the settings from this page. So does a rule that you set while the desktop runs, for example with `hyprctl eval`. Kazeni then leaves that monitor alone, and the page says so when you try to change it. A reload forgets the rules that you set while the desktop runs.
- Kazeni does not use a scale that leaves a desktop smaller than 640 by 360. It uses the automatic scale instead.
- **Use the monitor's own settings** forgets the saved settings of the chosen monitor.
- The page cannot turn a monitor off. Your own `hyprland.lua` can do both, with the [protection described there](daily-use.md#your-own-shortcuts-and-monitor-settings).

[Hyprland display configuration](https://wiki.hypr.land/configuring/core/monitors/modes/)

### External brightness

Select one connected external monitor, enable DDC/CI in the monitor’s own menu, then choose **Check selected display**. For a supported monitor, move the slider and choose **Set brightness**. Kazeni reads the result back from the monitor. Brightness changes take effect immediately and persist on the monitor itself.

This uses `ddcutil` as your signed-in account. It needs a DisplayPort, DVI or HDMI connector with a readable display identity and an accessible I²C bus. Some cables and docks do not pass through these commands. If identification fails or two graphics cards have the same connected port name, use the monitor buttons. The keyboard brightness controls still target the built-in panel.

## Power

Choose **Performance**, **Balanced** or **Battery saver** under **Power**. Settings shows the mode reported by the system power service, which can change it automatically. The page marks modes that the service does not offer, and shows when the service reports that Performance is limited. The service manages this system-wide choice. For a terminal check use `powerprofilesctl list` and `powerprofilesctl get`. [Power profiles service](https://upower.pages.freedesktop.org/power-profiles-daemon/gdbus-org.freedesktop.UPower.PowerProfiles.html)

With the Kazeni lid policy, logind alone handles lid-triggered suspend. Closing the lid requests suspend on an undocked laptop. When logind detects a docked session, such as a laptop driving an external monitor, closing the lid keeps the session awake. The desktop locks before suspend and reopening the lid relies on the laptop's wake support. [Logind lid policy](https://www.freedesktop.org/software/systemd/man/latest/logind.conf.html)

Logind honors the updater's sleep inhibitor while packages change or their repair runs. If the updater warns that it could not acquire the inhibitor, keep the lid open until it finishes. To check for the inhibitor during a test transaction, run `systemd-inhibit --list` in another terminal. Physical lid, dock and resume behavior still needs laptop qualification.

## Default apps and input

Choose your [default apps](default-apps.md) for links and files and for the regular terminal. **Keyboard & pointer** includes [three- and four-finger swipes](gestures.md). Under **Appearance**, choose whether [clipboard history](clipboard.md) includes images or clears at lock.

## Shortcuts

The page lists every shortcut by group, in the same words as the list on **Super+F1**. Type in the search field to find one. Select a shortcut to see what it does.

- **Change keys…** waits up to nine seconds for the new keys. Hold Super, Ctrl, Alt or Shift and press a letter from A to Z or another key. On a layout with another alphabet, such as Russian, a letter key counts as the letter at its place on a US English keyboard. Escape or **Cancel** stops. Meanwhile the desktop pauses its own shortcuts, so you can choose keys that are in use. The pause always ends by itself after ten seconds, also when the window closes.
- When the keys are already used, the page names the shortcut that uses them and asks before it takes them over. That shortcut then has no keys.
- **Turn off** removes the keys of a shortcut. **Reset** gives back Kazeni's keys, and **Reset all of Kazeni's shortcuts** does that for all of them. Your own shortcuts stay. When one of them uses the usual keys of a Kazeni shortcut, the page names it, so you can change it first.
- **Super+Space** opens the search, and from there all apps and settings. It can move to other keys but not be turned off. Turning off the keys for Terminal or the Control centre asks first.
- **Add your own shortcut** starts an installed app, also one that runs in Terminal, or runs a command. Type the command as in a terminal. It runs directly, without a shell, so pipes and `$HOME` do not work. For those, write `sh -c '...'`.
- Letters, F1 to F24, Enter, Space, Tab, Escape, Backspace, Delete, Insert, Home, End, Page Up, Page Down, Print Screen and Pause can be used. Letters and the keys that move or type need Super, Ctrl or Alt. Ctrl+Alt+F1 to F12 switch to a text console and cannot be used.
- Media keys, mouse buttons, the number row and the arrow keys cannot be changed on this page. They come in families or are printed on the keys. Shortcuts from your own `hyprland.lua` cannot be changed here either. The page shows them, and when you choose their keys it says that your own file uses them.

A change works at once. **Super+F1** shows the new keys.

## Keyboard and pointer

- **Repeat speed** and **Delay before a held key repeats** set how a held key types.
- **Turn Num Lock on at sign-in** for the number pad.
- **The Caps Lock key acts as** Caps Lock, another Ctrl key, Escape, a compose key for accents, or nothing. When the keyboard of the whole system already changes Caps Lock, the page says so. Another choice here changes it for your account.
- **Pointer speed** and **Faster pointer when the mouse moves faster** set how far the pointer moves. **Left-handed** swaps the buttons. **Natural scrolling** turns the direction of the wheel around.
- The **Touchpad** part appears only when the desktop finds a touchpad. It has **Tap to click**, natural scrolling and the scrolling speed.

Changes work at once. Try them in the field at the bottom. A click beside the handle of a slider moves it only a little toward the click, not to the place of the click. Drag the handle, or use the arrow keys, to set it exactly. **Restore keyboard and pointer defaults** removes all these choices.

The keyboard layout stays on [Keyboard & region](#keyboard-and-region), which the button on this page opens. The layout is for the whole system, the choices here are for your account. A Caps Lock choice replaces only the Caps Lock part of the layout's options. A layout that you try or apply on Keyboard & region keeps your Caps Lock choice.

## Startup apps

The page lists the apps in `~/.config/autostart` that start when you sign in. Apps that start by themselves put a file there too, so they appear on the page.

- **Add an app** chooses from the installed apps. It leaves out apps that would not start here, such as apps only for another desktop.
- **Turn off** keeps the entry but does not start it. **Turn on** starts it again at the next sign-in.
- **Remove** deletes the entry. The app stays installed.

Kazeni starts each entry once per session, only on an installed system, and not in the desktops of agents. It follows the [Autostart specification](https://specifications.freedesktop.org/autostart-spec/latest/): it skips entries with `Hidden=true`, entries that `OnlyShowIn` or `NotShowIn` exclude for Hyprland, and entries whose `TryExec` program is missing. `Exec` runs directly, without a shell. An app that fails to start does not stop the others. Each app runs in its own systemd scope that belongs to this sign-in, so an app that stops takes no other with it. Signing out stops the apps that are still running, so that they do not run twice after the next sign-in. An app that has not stopped after 5 seconds is ended, so it cannot hold up signing out. `journalctl --user -t kazeni-autostart` shows what started and why something did not. System-wide entries in `/etc/xdg/autostart` are not started.

## Appearance

Choose **Wind**, **Orbit** or **Porcelain** to change the shell colors. Select a thumbnail to pin that wallpaper, or choose **Follow theme** from the **Wallpaper** menu. The highlighted thumbnail shows the active image. The page also controls Kitsu’s desktop visibility and reduces shell animations. Changes appear immediately and carry over to future sign-ins. **Restore appearance defaults** selects Wind, follows the theme wallpaper, shows Kitsu, enables shell animations and turns off [night light](daily-use.md#night-light).

These preferences are saved per user in `${XDG_STATE_HOME:-~/.local/state}/kazeni/shell.json`. The Control centre uses the same theme, Kitsu and motion preferences. They are not part of the [settings file](#the-settings-file).

The theme also sets the colours of notifications, new Terminal windows, Text Editor and the [lock screen](session.md#sign-in). A pinned wallpaper changes the desktop background only. An open terminal keeps its colours and running commands, including when you hide and show the drop-down terminal.

You can keep your own settings.

- **Terminal.** Kazeni updates the stock Foot profile and profiles it generated. It leaves an edited or linked `~/.config/foot/foot.ini` alone.
- **Text Editor.** Choose a colour scheme outside the Kazeni set to keep it through theme changes. Choose a Kazeni scheme to follow the desktop again.
- **Lock screen.** Your own `~/.config/hypr/hyprlock.conf` takes precedence. The sign-in screen stays on Orbit.

New accounts receive dark GTK 3 controls and the Manrope font. Mission Control, Setup, Store and System settings keep their shared dark menus, tooltips and dialogs across themes.

### Desktop profiles

Open **Appearance → Theme gallery and bar…** to try Wind, Orbit, Porcelain or the Dusk example by Grumpy Heron Studio (GPL-3.0-or-later). Choose **Edit copy…** to change the surface and accent without changing the original. You can pick colours visually or enter six hex digits after `#`. The editor checks contrast. Custom colours apply to the shell and its notification popups. New terminals, Text Editor and the lock screen use the underlying stock theme. Personal terminal overrides and running terminals keep their colours.

Check the optional bar items you want. Select an item and use **Move up** or **Move down** to change the order. The clock and queue are selected by default. Job counts appear only after you [enable a signed widget and grant access](extensions.md). Approval alerts and active recording and sharing controls stay available.

Choose **Try for 15 seconds**. **Keep** saves the preview. **Revert**, a timeout or restarting the shell during a preview brings back the saved appearance. To start over, open Appearance from the launcher, tab to **Theme gallery and bar…**, then tab to **Restore defaults** and press Space. Try the draft and keep it to save Wind, its wallpaper, the default bar, visible Kitsu and standard motion.

#### Move a desktop profile

1. Under **Desktop profile**, choose **Export profile**. The JSON file includes the theme, optional custom colours, bundled wallpaper choice, Kitsu visibility, reduced motion, bar order and dock layout. Tick **Include custom keys for built-in shortcuts** only if you want to share your key bindings. You can read the file in Text Editor before sharing.
2. On the other desktop, choose **Import profile**. Compare the current and proposed choices. Review any conflicts or missing actions. **Apply built-in shortcuts** starts unchecked, even if the file includes keys. **Cancel** leaves the desktop as it was. **Apply profile** saves the changes and one undo point.
3. Choose **Undo import** to restore imported choices that still match the imported values. Theme and custom colours travel together. If you pinned a different wallpaper after importing, undo keeps it. A later successful import replaces the undo point.

Pinned apps, clipboard preferences and history, night light, account information, agent connections and extension permissions stay private. A profile cannot name an external image, start commands or install extensions. Settings accepts the original version 1 appearance files and version 2 profiles. It checks all fields and colour contrast and rejects files over 4 KiB. Choose an ordinary file outside symlinked directories.

If the desktop changed during review, Settings reloads the current values. Check the changes again before retrying. Reopen Appearance after an interrupted import so Settings can check the saved recovery record. After updating from an older version, sign out and back in to load the new shell.

#### Interface language

Under **Appearance → Interface language**, choose **English** or **Nederlands**, select **Save language** and reopen Settings. The pilot covers the gallery, bar editor, profile controls and Extensions. Missing translations fall back to English. The setting leaves regional formats and keyboard layouts alone.

## Keyboard and region

**Keyboard & region** changes the three choices from [installation](install.md#keyboard-and-startup) on one page. Type to search, use the arrow keys to move and press **Enter** to choose. Then type your account password and choose **Apply**.

- **Keyboard layout** switches this session at once, so you can try it. It goes back if you leave the page without **Apply**. The page forgets the passwords that you typed when the layout changes, so you type them again with the new one. Applying it also changes sign-in, the lock screen, text consoles and the boot image with the disk unlock prompt. This takes about a minute.
- On an encrypted system you must type the disk passphrase with the new layout first. Kazeni checks it against the disk and refuses a layout that cannot type it at startup. The passphrase itself does not change.
- The recovery key works too, but then Kazeni **cannot check your passphrase**. The page lists the symbols that the new layout cannot type at startup and asks you to choose **Apply** a second time. If your passphrase has one of them, only the recovery key unlocks the disk after that.
- A layout that cannot type your account password is refused. Choose another one, or change the password first with `passwd` in Terminal.
- **Time zone** applies at once.
- **Formats** set dates, numbers, paper size and the first day of the week through the standard locale. They apply after you sign in again. The interface stays in English.
- A value that somebody set by hand and that is not in a list, such as `US/Eastern`, is shown and stays until you choose another one.

A [recovery checkpoint](recovery.md) keeps the keyboard that it had when it was made, including at its unlock prompt. These settings can be changed only in the main system.

The page uses `kazeni-region`, a small helper that runs through `sudo` with the password that you typed. The password and the disk passphrase go to it through a pipe and are not stored. As in other places, three wrong account passwords lock the account for ten minutes. It accepts only values from the lists of the system.

The keyboard is changed last. The helper loads the keymap from inside the new boot image before that image replaces the old one. If it is missing, or if the image cannot be built, the old image and keyboard stay. When a change fails halfway, the page shows what changed and what did not. A keyboard change that was cut off, for example by a power failure, is finished or undone at the next start by `kazeni-region-repair.service`. The page offers the same.

## Firewall

Open **Firewall** in System settings. It is on after a new installation. An update from an older version leaves it off to preserve access such as SSH. A notice opens the page so you can turn it on when ready.

Choose **Add an exception** to allow a port or port range over TCP or UDP. The SSH and Mission Control peer presets fill in their usual ports. Check the port your program uses. **This network** allows addresses in a subnet directly connected to the incoming interface, as set up by NetworkManager. **Tailscale only** allows connections through the standard Tailscale interface. **Everyone** includes any network that can reach the computer. Changing the firewall requires a local administrator password.

The firewall checks incoming connections to this computer. Local connections and replies to outgoing traffic still work. Other firewalls can also block a connection. If Kazeni cannot read its firewall settings, it applies its default policy with no exceptions. Choose **Restore default rules** to replace the damaged settings.

## Printers

Open **Printers** in System settings. For a modern USB printer, plug it in and choose **Find printers**. For a modern network printer, connect it to the same network and choose **Find printers**. Choose the printer, give it a name and select **Add**. Use **Make default** or **Print test page** on the installed printer. The page shows waiting jobs and lets you cancel one. Managing queues requires a local printing administrator. You can cancel your own jobs. USB printing still needs a physical trial.

With the [firewall](#firewall) on, choose **Allow printer discovery** on its page before looking for a network printer. This opens local multicast DNS on UDP port 5353. Keep it on for printers added through discovery. CUPS keeps the printer's advertised hostname and looks it up when it connects. The printer can get another IP address on that network as long as it keeps the same hostname. Discovery relies on multicast reaching both devices. It does not go through Tailscale or normally cross routers or guest Wi-Fi networks.

Choose **Add by address** to print without enabling discovery. Enter the printer's hostname, IP address or full IPP address. A queue using a numeric address needs to be added again when that address changes. Use a reserved address or a hostname that stays current in your network's DNS if you prefer manual setup.

CUPS listens on a local socket. It starts when an app asks for a printer or sends a job. **Gutenprint in Store** and **HP drivers in Store** open the official packages for older models. After installing a driver, use `lpinfo -m` to find the model and [CUPS printer administration](https://openprinting.github.io/cups/doc/admin.html) to add its queue.

## Hardware diagnostics

Settings begins a local check automatically on launch. Open **Hardware** to see graphics acceleration availability, missing kernel drivers, PCI firmware evidence, Wi-Fi and Bluetooth detection, the default PipeWire audio output and system disk space. Open the page again or choose **Check again** after plugging in a device or changing its settings.

The checks run with your desktop user’s permissions and make no device or system changes. The summary contains no network names, device addresses or serial numbers. It checks device availability without measuring performance or testing playback, pairing or internet access. Run `kazeni-hardware --diagnostics` for the same summary in JSON.

The PCI firmware check looks for detected devices that match the drivers named in the image build warnings. It distinguishes a firmware load attempt that failed during this boot from a possibly missing file, a bound driver and an unknown result. A failed attempt can precede a successful retry or fallback. See [PCI driver firmware](hardware.md#pci-driver-firmware) for the status details.

Select **Qualification report…** to review virtualization detection, UEFI, CPU, memory, graphics and drivers, PCI firmware, KVM, storage, and network and audio capabilities. Use **Save JSON…** to write the report to a file you choose. To collect an equivalent report from the live ISO, or to run the physical test procedure, see [Hardware qualification](hardware.md).

## Updates and recovery

Choose **Check recovery status** for free space and available actions. From a booted checkpoint, **Make this system permanent** saves the previous system. After restarting, **Undo restore** is available if the saved system passes the recovery checks. See [restore and undo](recovery.md#restore-and-undo-in-settings) for the effects on files, interrupted changes and older checkpoints.

**List checkpoints** shows the available recovery points and their boot file sizes. Select a point to see why it is protected or choose **Review removal…** to [manage checkpoints](recovery.md#manage-checkpoints-in-settings).

**Install updates** starts the guarded Kazeni updater in a terminal with an administrator prompt. It saves a bootable checkpoint, then runs the full package upgrade after you confirm the package transaction. **Create checkpoint** saves a recovery point independently of package mirrors. Both actions require the main system.

The **Kazeni OS** card shows the version of Kazeni, where its updates come from and which image virtual machines use. There is [no public source for Kazeni's own updates yet](package-source.md). With a source, the card also shows whether a new release is ready, its day of Arch, whether it is urgent, and the result of the last check. **Check now** looks again and installs nothing. A [small arrow in the bar](package-source.md#the-notice) leads to this page when a release is ready. A step of an update that failed is shown here too, and so is [news about the key of the source](package-source.md#the-notice) or a release that has become old.

**Check for updates every day** lets Kazeni look for a new release by itself, if a package source is set. It only tells you when one is ready, with one notification and the arrow in the bar. Nothing is installed by itself. The switch is on unless you turn it off. Then there is no daily check and no notice, also not about the key of the source. **Check now** still works, and this page shows what it found. Your choice is kept as `updates.check` in the [settings file](#the-settings-file).

**Show boot entries** opens an administrator terminal to list the choices on the EFI partition. Save your work before choosing **Restart into boot menu**, then select **Kazeni recovery** for the relevant UTC timestamp. Choose **Kazeni** to return to the main system. Both systems use the same home directory. See the [recovery guide](recovery.md) for storage requirements and recovery behavior. The boot menu can also be opened by holding **Space** during boot. [systemd-boot menu](https://www.freedesktop.org/software/systemd/man/latest/systemd-boot.html)

## The settings file

System settings keeps your choices in `~/.config/kazeni/settings.json`, or in `$XDG_CONFIG_HOME/kazeni/settings.json` when that variable is set. If you set it, do so in `/etc/environment`, because the desktop and the daily check for updates both read that file. It is plain JSON that you can read, edit and copy. Updates never change it. Kazeni does not include a text editor yet, so install one first to edit the file, for example with `sudo pacman -S nano`.

The file holds only what differs from Kazeni's defaults. So when a later version of Kazeni improves a default, you get it, unless you chose something else. Values that Kazeni does not know stay in the file when System settings changes it.

```json
{
  "version": 1,
  "keyboard": { "repeat_rate": 40, "repeat_delay": 250, "numlock": true, "caps_lock": "ctrl" },
  "pointer": {
    "speed": -0.25, "acceleration": false, "left_handed": false, "natural_scroll": false,
    "touchpad": { "tap_to_click": true, "natural_scroll": true, "scroll_speed": 0.5 }
  },
  "displays": [
    { "description": "Dell Inc. DELL U2720Q ABC123", "connector": "DP-1",
      "mode": "3840x2160@60.00", "scale": 1.5, "position": "auto-left" }
  ],
  "shortcuts": { "files": "SUPER + T", "lock": "" },
  "commands": [
    { "name": "Browser", "keys": "SUPER + B", "app": "firefox.desktop" },
    { "name": "Processes", "keys": "CTRL + ALT + P", "command": ["foot", "-e", "htop"] }
  ],
  "updates": { "check": true }
}
```

| Key | Values | Default |
| --- | --- | --- |
| `version` | `1` | `1` |
| `keyboard.repeat_rate` | whole number from 1 to 100, characters per second | 25 |
| `keyboard.repeat_delay` | whole number from 100 to 2000, milliseconds | 600 |
| `keyboard.numlock` | `true` or `false` | `false` |
| `keyboard.caps_lock` | `caps`, `ctrl`, `escape`, `compose` or `off` | `caps` |
| `pointer.speed` | number from -1 to 1 | 0 |
| `pointer.acceleration`, `pointer.left_handed`, `pointer.natural_scroll` | `true` or `false` | `true`, `false`, `false` |
| `pointer.touchpad.tap_to_click`, `pointer.touchpad.natural_scroll` | `true` or `false` | `true`, `false` |
| `pointer.touchpad.scroll_speed` | number from 0.1 to 5 | 1 |
| `displays` | a list of monitors, up to 16 | none |
| `shortcuts` | an object of shortcut names and keys, `""` for off | none |
| `commands` | a list of your own shortcuts, up to 50 | none |
| `updates.check` | `true` or `false` | `true` |

- **A monitor** has a `description` (make, model and serial number as `hyprctl monitors` shows them, without commas, matched whole), a `connector` (such as `DP-1`), or both. With a description the monitor keeps its settings on any port. `mode` is `preferred` or a mode such as `1920x1080@60`. `scale` is from 0.5 to 4, and without it Hyprland chooses. `position` is `auto`, `auto-left`, `auto-right`, `auto-up` or `auto-down`.
- **Keys** are written as modifiers and one key, such as `SUPER + SHIFT + E`. The modifiers are `SUPER`, `CTRL`, `ALT` and `SHIFT`. The keys are those listed under [Shortcuts](#shortcuts), with Hyprland's names: `Return`, `Space`, `Tab`, `BackSpace`, `Escape`, `Delete`, `Insert`, `Home`, `End`, `Prior` (Page Up), `Next` (Page Down), `Print`, `Pause`, `F1` to `F24` and the letters.
- **Shortcut names** are in [`desktop/hypr/shortcuts.lua`](../desktop/hypr/shortcuts.lua), for example `terminal`, `files`, `launcher` and `close`. They stay the same when the words in the list change. `launcher` cannot be `""`.
- **Your own shortcut** has a `name` of up to 40 characters, `keys`, and either `app`, the file name of an installed app such as `firefox.desktop`, or `command`, a list of words. The command runs without a shell.
- When two entries use the same keys, the first one wins: Kazeni's shortcuts in the order of their names, then your own shortcuts. A Kazeni shortcut whose keys another entry takes has no keys. Nothing may take the keys of `launcher`.

### What happens with a mistake

Kazeni checks every value. A wrong value, such as a misspelled key, is skipped. Everything else in the file still works, and one notice lists what was skipped. An empty file holds no settings. A file that is not valid JSON, or holds something other than one object, changes nothing: Kazeni uses its defaults and says so. System settings shows the problem on its pages and never overwrites such a file unless you choose to. Then it keeps a copy named `settings.json.broken-` with the date and time.

The desktop reloads when the file changes, so a change by hand works as soon as you save it. While System settings is open, it shows the new values and keeps your change when you change something on its pages. When you save by hand while System settings saves the file, it reads your version again before it writes.

The file may be a link, for example to a folder of your own configuration files. System settings then writes the file that the link points to, and the link stays. The copy of a file that cannot be read is kept next to the link. When you point the link to another file, the desktop reads that file within 5 seconds.

### Your own hyprland.lua has the last word

Kazeni loads its own settings first, then `settings.json`, and then your own [`~/.config/kazeni/hyprland.lua`](daily-use.md#your-own-shortcuts-and-monitor-settings). So the Lua file can change anything that the settings file sets. Use the settings file for the choices that System settings offers, and the Lua file for everything else. A shortcut in the Lua file on the same keys as one in the settings file adds a second action to those keys, so change one of them.

### Copy your settings to another computer

Copy `~/.config/kazeni/settings.json` to the same place on the other computer. Copy `~/.config/autostart` for the startup apps, `~/.config/kazeni/hyprland.lua` for your own Hyprland settings and `~/.local/state/kazeni/shell.json` for the appearance. Monitors that the other computer does not have are ignored. Own shortcuts that start an app that is missing there do nothing.

### Repair the file without the desktop

Press **Ctrl+Alt+F3** and sign in with your name and password. Then:

```sh
python3 /usr/share/kazeni/user_settings.py check     # list the problems
python3 /usr/share/kazeni/user_settings.py reset shortcuts   # forget one part
python3 /usr/share/kazeni/user_settings.py reset     # or keep a copy and start again
```

`show` prints all values in use, including the defaults. With a text editor installed you can also repair the file by hand. `reset` without a part keeps a copy of a file that cannot be read and starts again. For a file that can be read it forgets all choices of Kazeni and keeps values that Kazeni does not know. **Ctrl+Alt+F1** goes back to the sign-in screen.

The file is not used in the desktops of agents.
