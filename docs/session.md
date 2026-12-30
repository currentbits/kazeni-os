# Sign in, lock and recover the desktop

Kazeni opens on the Orbit landscape with Kitsu beside your account name. Type your password and press **Enter** or choose the arrow. To use a different local account, select **Switch user**, enter its name, then enter its password. **Esc** clears the field and returns to the original account. **Restart** and **Shut down** require a second click within five seconds. The first successful desktop login opens Kitsu setup.

## First start

Kitsu setup has two steps. Choose a theme, whether Kitsu shows, and how much the desktop moves. The shortcut card shows how to open the command menu, a terminal and the full list of shortcuts. On a small screen, scroll the page while **Skip setup** and **Continue** stay in view.

Use the arrow keys to choose a theme and **Tab** to move between controls. Press **Enter** on **Continue** to save your choices and open **Add your apps**. **Skip setup** skips both steps. You can reopen **Welcome to Kazeni** from the command menu.

Kazeni already has the basics: [Chromium as the browser, mpv, Papers, Xournal++, Text Editor, Calculator, File Roller, btop and fonts](daily-use.md#apps-and-default-programs). The page offers more, in groups with a short description. These are ticked: LibreOffice, Thunderbird, GIMP, Kdenlive, OBS Studio, Signal, KeePassXC, Neovim and lazygit. Obsidian is offered but not ticked, because it is not open source. Apps that are already installed are named and cannot be ticked. An app that your package lists do not have is shown, but cannot be ticked.

Below the apps, the page shows the download and the disk space for your choice, from pacman's own data. It refuses to start if the disk does not have enough free space. **Install** installs nothing until you click it. Everything comes from the signed Arch packages in one transaction through the guarded helper of the [Store](store.md), with one recovery entry. Terminal opens, asks for your password once, shows the list of packages and the download progress. Pacman may ask which of two packages should provide something, such as a sound backend for Qt. Press **Enter** for its default. Terminal stays open when pacman has finished, so that you can read the result. Close it to return to the page. If you close it earlier, pacman still finishes its work, and the page waits for it. **Skip** installs nothing.

- Without a network the page says so and offers the Wi-Fi settings. **Install** waits for a network. You can still skip.
- If the download stops, pacman installs nothing. The page names the apps that are missing. Choose **Install** again. If the mirror has moved on, it offers to install the system updates first.
- If system updates are waiting, the page says so and offers them, because the Store never makes a partial upgrade.
- A new installation has the package lists of the date of its image. When they are more than three days old, the mirror has usually replaced some packages, and their old versions cannot be downloaded. The page then suggests to install the system updates first. You can still choose **Install**.

The setup is complete when you finish or skip this step. If you close it before that, for example to connect to a network, it opens again at the next sign-in. Search **Add your apps** in the launcher, or choose it on the Discover page of the Store, to open the page again later.

### After an update from 0.52

An update adds no apps, and it never brings back an app that you removed. At the first sign-in after the update, an account sees **Add your apps** once. The basics of a new installation that the computer does not have are listed there too, but not ticked, because you may have removed them on purpose. Skip or closing the window answers the offer for good. The launcher and the Store still open it.

The live system and the desktops of agents never show this page.

New and existing accounts get the folders Documents, Downloads, Music, Pictures and Videos. They are recorded with [xdg-user-dirs](https://www.freedesktop.org/wiki/Software/xdg-user-dirs/), so applications agree on them.

## Sign-in

The unprivileged greeter runs under Cage on tty1 and uses the [greetd protocol](https://man.archlinux.org/man/greetd-ipc.7.en). The only session command it requests is the installed Kazeni Hyprland session. The account field never supplies a shell command. The active keyboard layout is shown below the password field. With two layouts, **Alt+Shift** or a click on the name changes it. A click restarts the sign-in screen, so the password field is empty afterwards. The disk unlock prompt still appears separately before graphical login when encryption is enabled.

Press **Super+L** to lock the session. The desktop also locks after five minutes of inactivity unless an application has requested an idle inhibitor. The session requests the lock before suspend. Type your account password and press **Enter** to resume. The lock screen shows the active keyboard layout below the field. Both sign-in and unlock use the system PAM configuration. The live installer and disposable agent desktops still start automatically.

## Wake in QEMU

On an installed QEMU/KVM guest with one active VirtIO VGA display, the screen can stay blank after suspend even though the session is locked. Kazeni briefly switches to another available resolution and restores the original display settings. Wait for the lock screen before typing your password. This recovery needs a second usable resolution and leaves the guest's sleep mode unchanged.

## Recovery

Press **Ctrl+Alt+F2** for a console login and **Ctrl+Alt+F1** to return to the graphical seat. Sign in at the console with your installed account. Run `journalctl -b -t kazeni-desktop` for Hyprland logs and `sudo journalctl -b -u greetd` for the login service. Restarting greetd ends the graphical session and can discard unsaved work.

Run `kazeni-hardware` to see the vendor, PCI IDs, bound kernel drivers, available DRM cards and preferred rendering mode. Kazeni uses an accessible DRM render node with the stock Linux kernel, firmware and Mesa. This covers Intel i915 and Xe, AMD amdgpu and radeon, and supported NVIDIA devices through Nouveau. Driver and firmware availability vary by GPU generation. Without a usable render node, Kazeni starts in software mode. The `kazeni.graphics=software` kernel option forces software rendering for diagnosis. Software rendering still needs a working kernel display path. Physical GPU testing remains open.
