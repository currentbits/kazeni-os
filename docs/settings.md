# System settings

On an installed Kazeni desktop, press **Super+Space** and open **System settings**. You can also open it from the **Control centre** with **Super+S**.

- **Wi-Fi** lists nearby access points and lets you scan again, connect, or turn the Wi-Fi radio on and off. **Connect** opens a terminal for NetworkManager to prompt for credentials. Use **Saved connections** to edit profiles, including hidden networks, wired connections and enterprise Wi-Fi.
- **Bluetooth** shows the adapter’s power state. **Manage Bluetooth devices** opens Blueman for discovery, pairing and connecting. The controls need a supported Bluetooth adapter.
- **Audio** controls default output volume and mute. **Audio devices and applications** opens the PipeWire audio mixer for device selection and per-application levels.
- **Display** sets the mode and scale of each active output. Accept the new settings within 15 seconds to keep them for the current Hyprland session. Reloading Hyprland or signing out restores the configured defaults. [Hyprland display configuration](https://wiki.hypr.land/configuring/core/monitors/modes/)

## Appearance

Choose **Wind**, **Orbit** or **Porcelain** to change the shell colors. Select a thumbnail to pin that wallpaper, or choose **Follow theme** from the **Wallpaper** menu. The highlighted thumbnail shows the active image. The page also controls Kitsu’s desktop visibility and reduces shell animations. Changes appear immediately and carry over to future sign-ins. **Restore appearance defaults** selects Wind, follows the theme wallpaper, shows Kitsu, enables shell animations and turns off [night light](daily-use.md#night-light).

These preferences are saved per user in `${XDG_STATE_HOME:-~/.local/state}/kazeni/shell.json`. The Control centre uses the same theme, Kitsu and motion preferences.

New accounts receive dark GTK 3 controls and the Manrope font. Mission Control, Setup, Store and System settings share dark menus, tooltips and dialogs. Native application colors stay consistent when changing the shell wallpaper and theme. Applications with their own styles may override these defaults.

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

## Hardware diagnostics

Settings begins a local check automatically on launch. Open **Hardware** to see graphics acceleration availability, missing kernel drivers, Wi-Fi and Bluetooth detection, the default PipeWire audio output and system disk space. Open the page again or choose **Check again** after plugging in a device or changing its settings.

The checks run with your desktop user’s permissions and make no device or system changes. The summary contains no network names, device addresses or serial numbers. It checks device availability without measuring performance or testing playback, pairing or internet access. Run `kazeni-hardware --diagnostics` for the same summary in JSON.

Select **Qualification report…** to review virtualization detection, UEFI, CPU, memory, graphics and drivers, KVM, storage, and network and audio capabilities. Use **Save JSON…** to write the report to a file you choose. To collect an equivalent report from the live ISO, or to run the physical test procedure, see [Hardware qualification](hardware.md).

## Updates and recovery

**Install updates** starts the guarded Kazeni updater in a terminal with an administrator prompt. It saves a bootable checkpoint, then runs the full package upgrade after you confirm the package transaction. **Create checkpoint** saves a recovery point independently of package mirrors. Both actions require the main system.

The **Kazeni OS** card shows the version of Kazeni, where its updates come from and which image virtual machines use. There is [no public source for Kazeni's own updates yet](package-source.md). A step of an update that failed is shown here too.

**Show boot entries** opens an administrator terminal to list the choices on the EFI partition. Save your work before choosing **Restart into boot menu**, then select **Kazeni recovery** for the relevant UTC timestamp. Choose **Kazeni** to return to the main system. Both systems use the same home directory. See the [recovery guide](recovery.md) for storage requirements and recovery behavior. The boot menu can also be opened by holding **Space** during boot. [systemd-boot menu](https://www.freedesktop.org/software/systemd/man/latest/systemd-boot.html)
