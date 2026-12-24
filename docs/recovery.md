# System updates and recovery

On an installed Kazeni system, open a terminal and run:

```sh
sudo kazeni-update
```

The updater checks that you booted the main Btrfs system and mounted the EFI system partition at `/boot`. It checks for a running package transaction and free space, takes a writable snapshot of the system, copies the kernel and initramfs to the EFI partition, and publishes a dated systemd-boot recovery entry. It then runs the full interactive `pacman -Syu` upgrade after checking that every configured repository requires trusted package signatures. Reboot after a successful upgrade. This initial updater needs at least 2 GiB free on the Btrfs filesystem and space for the copied boot files and a boot partition reserve. Very large upgrades can still need more space.

## Boot the previous system

1. Reboot and choose **Kazeni recovery** for the relevant UTC timestamp in the systemd-boot menu. If the menu is hidden, hold **Space** during boot. [systemd-boot documentation](https://www.freedesktop.org/software/systemd/man/latest/systemd-boot.html)
2. The recovery kernel and initramfs load the matching system snapshot. The same `/home` is mounted, with changes made before and after the update. System configuration and packages reflect the checkpoint. Keep backups for home data and disk failure.
3. Choose that entry again to return to the recovery system on a later boot. Select **Kazeni** to return to the main system after repairs. Keep package upgrades and boot image regeneration on the main system. The recovery system and main system mount the same EFI partition at `/boot`.

Each run creates a dated recovery point. Recovery points retain changed filesystem blocks and a copy of the boot images. They are retained until an administrator removes them. Each point has a Btrfs top-level subvolume, an EFI image directory under `/boot/kazeni-recovery/`, and an entry under `/boot/loader/entries/`, all with the same base name. Only remove points you have finished using and are currently booted outside of. If power is lost during checkpoint creation, an unpublished snapshot or image directory can be left behind.

In a disposable installed VM, use `sudo kazeni-update --checkpoint-only` to exercise recovery independently of mirror availability. Create a file in `/etc` before the checkpoint and another afterward, then boot the recovery entry. Verify that only the first file exists and that `findmnt -no FSROOT /` identifies the selected recovery subvolume. Files created in `/home` after the checkpoint should still be present.

## Graphics and network diagnostics

Run `kazeni-hardware` to see the detected PCI graphics and network devices, kernel drivers, DRM cards, and network interface states. Run it as your desktop user to see the graphics mode that the login session will try. Installed desktops use the [graphical sign-in service](session.md). Choose **Kazeni OS (software rendering)** at boot if the accelerated session cannot start. Use **Ctrl+Alt+F2** for a text login. The live desktop tries a software session if accelerated Hyprland exits with an error. Software rendering still requires a working kernel display path.
