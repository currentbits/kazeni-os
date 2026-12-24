# Sign in, lock and recover the desktop

Kazeni opens on the Orbit landscape with Kitsu beside your account name. Type your password and press **Enter** or choose the arrow. To use a different local account, select **Switch user**, enter its name, then enter its password. **Esc** clears the field and returns to the original account. **Restart** and **Shut down** require a second click within five seconds. The first successful desktop login opens Kitsu setup.

The unprivileged greeter runs under Cage on tty1 and uses the [greetd protocol](https://man.archlinux.org/man/greetd-ipc.7.en). The only session command it requests is the installed Kazeni Hyprland session. The account field never supplies a shell command. The disk unlock prompt still appears separately before graphical login when encryption is enabled.

Press **Super+L** to lock the session. The desktop also locks after five minutes of inactivity unless an application has requested an idle inhibitor. The session requests the lock before suspend. Type your account password and press **Enter** to resume. Both sign-in and unlock use the system PAM configuration. The live installer and disposable agent desktops still start automatically.

## Recovery

Press **Ctrl+Alt+F2** for a console login and **Ctrl+Alt+F1** to return to the graphical seat. Sign in at the console with your installed account. Run `journalctl -b -t kazeni-desktop` for Hyprland logs and `sudo journalctl -b -u greetd` for the login service. Restarting greetd ends the graphical session and can discard unsaved work.

Run `kazeni-hardware` to see the vendor, PCI IDs, bound kernel drivers, available DRM cards and preferred rendering mode. Kazeni uses an accessible DRM render node with the stock Linux kernel, firmware and Mesa. This covers Intel i915 and Xe, AMD amdgpu and radeon, and supported NVIDIA devices through Nouveau. Driver and firmware availability vary by GPU generation. Without a usable render node, Kazeni starts in software mode. The `kazeni.graphics=software` kernel option forces software rendering for diagnosis. Software rendering still needs a working kernel display path. Physical GPU testing remains open.
