# System updates and recovery

On an installed Kazeni system, open a terminal and run:

```sh
sudo kazeni-update
```

The updater first fetches the package lists beside the ones in use and checks them. If no updates are waiting, it stops there and makes no checkpoint. With a [package source](package-source.md), it also fetches and [checks](package-source.md#what-is-checked) the newest release and its packages. If one of these is refused or cannot be reached, it says why and changes nothing. Every configured repository must require trusted package signatures.

It then checks that you booted the main Btrfs system and mounted the EFI system partition at `/boot`. It checks for a running package transaction and free space, takes a writable snapshot of the system, copies the kernel and initramfs to the EFI partition, and publishes a dated systemd-boot recovery entry. It upgrades all packages in one pacman transaction. The 0.59 updater asks you to review [signed updates](package-source.md#add-the-source-to-an-installed-computer) before it creates the checkpoint. Reboot after a successful upgrade. The updater needs at least 2 GiB free on the Btrfs filesystem and space for the copied boot files and a boot partition reserve. Very large upgrades can still need more space.

Packages of Arch and [Kazeni's own packages](package-source.md) are upgraded together, in one transaction. **There is no public source for Kazeni's packages yet.** Without one, the updater says that Kazeni itself is not updated and upgrades the packages of Arch to the newest ones. You can [build a source yourself](package-source.md#build-a-source). With a source, both move to a [tested set](package-source.md#the-tested-set), and the first update can also go back to older packages of Arch. Review the proposed downgrades before confirming. Quickshell, which draws the desktop, depends on the exact version of Qt. [Quickshell and Qt](package-source.md#quickshell-and-qt) explains what the updater does about that.

```sh
kazeni-update status        # versions, package source and virtual machine image
kazeni-update check         # look for a new release now, without installing it
```

With a source, the desktop [tells you](package-source.md#the-notice) when a new release is ready.

If pacman changed no package, the updater says so and puts the package lists and servers back. If it changed only some, the new lists stay, and the Store installs nothing until an update has finished.

Some changes finish after the packages are installed or at your next sign-in. [Migrations](package-source.md#migrations) explains what happens if one fails.

## If an update is interrupted

You can press **Ctrl+C** or close the terminal. Pacman then finishes the package that it is working on and stops by itself. The updater never ends it by force. While packages change, Kazeni holds off sleep and shutdown.

An update can still stop halfway, for example after a power cut or if a step fails. The exit status of pacman does not always show this. So the updater reads in pacman's log what really happened, and checks the result:

- The changed packages are complete.
- Each installed kernel, its modules and its boot image belong together.
- No step after the installation failed or was skipped.
- Pacman left no lock behind.

If something is wrong, the updater names it, says what the repair will do and asks you.

> [!IMPORTANT]
> Do not restart the computer before the repair is finished. If the boot image does not fit the installed kernel, the main system may not start.

Answer **y** to repair it at once, or run `sudo kazeni-update` again later. You can repeat a repair that was declined, refused or interrupted. Until it worked, the Store installs nothing and no checkpoint of the incomplete system is made. Settings and `kazeni-update status` also say that the last change did not finish. Installing or removing an app in the Store is checked in the same way.

If the repair does not work, or if the main system does not start any more, choose the recovery entry that the updater named. From there you can [make the recovery system the main one](#make-a-recovery-system-the-main-one).

The table shows what the updater does in each state.

| State | What happens |
| --- | --- |
| You answered **n** to pacman, or pacman refused before it changed the first package | Nothing needs a repair. The updater says that no package was changed |
| The power failed while the updater itself held the lock of the package database | No package was being changed then. The next update or the Store removes this lock and does not ask |
| Pacman was killed before the first package | Its lock is removed after your consent. If the boot image is missing, it is made again |
| Pacman was stopped between two packages or inside one | The same packages are installed again, in the same version and from the same repository. The rest of the update follows |
| All packages are installed, but a last step failed or nobody saw its result | The packages are installed again, because that repeats the steps. If only the boot image failed, only that is made |
| The same step fails again | It is named and not tried a third time, so that later updates are not held back |
| A last step of a removal failed | It is named. Nothing can repeat it |
| All is complete, but some files differ from their package | A note, and no repair. A program of your own that changes these files can be the reason |
| The versions are no longer available | The package lists are fetched again, and the repair becomes a full update. With a package source, these are still the lists of its tested day |
| No package list has the package, for example one from the AUR | It is named, also if only some of its files may be damaged. [Install it again yourself](#a-package-that-no-list-has) |
| The boot image of the kernel `linux` cannot be made | The change stays unfinished. Do not restart |
| The boot image of another kernel cannot be made | It is named. Kazeni does not start this kernel by itself, so later updates are not held back |
| You declined the repair, or it was refused or killed | Nothing is forgotten. The next run offers it again |
| Another program is changing packages, also if it began while the question was open | The updater names the process, asks you to wait and leaves the lock alone |
| You booted a recovery entry | Nothing is changed. See [below](#boot-the-previous-system) |

During a repair pacman may replace only files that it had already begun to unpack. If another file is in the way, pacman names it and stops. Move that file elsewhere and repeat the repair.

A checkpoint needs the kernel package `linux`, because the boot entries of Kazeni start that kernel. If you removed it, the updater says so and changes nothing. The Store still works without a checkpoint.

> [!WARNING]
> Do not sign the kernel in `/boot` yourself, for example with `sbctl` for Secure Boot. The updater compares it with the kernel of the package. It then takes the signed one for a damaged file. It either replaces it with the unsigned one, or refuses all further changes. Secure Boot must stay off.

A repair does not need the [package source](package-source.md) of Kazeni, because its packages were copied to this computer before the update began. It can need the internet for packages of Arch. Until the repair has worked, you cannot add or remove a source. The packages that the repair needs would be gone.

There is one exception. If the signing key of the source ends before the repair, pacman refuses the packages of Kazeni. The updater then asks the source whether the key was renewed. If it was not, the repair stops and says so. Wait for the renewed key, or go back with the recovery entry.

### A package that no list has

If pacman is killed while it unpacks a package, the package loses its record. Kazeni repairs this if a package list has the package. It cannot do that for a package from the AUR or one that you built yourself. The updater then moves the incomplete record to `/var/lib/kazeni/records`, finishes everything else and reminds you at each update.

Install the package again from its file. Its old files are still there, so pacman refuses with `exists in filesystem`. Allow it to replace the paths that it names, for example:

```sh
sudo pacman -U --overwrite 'usr/share/example/*' example-1.0-1-x86_64.pkg.tar.zst
```

The next update removes the old record and stops reminding you.

If you no longer want the package, remove its record. Use the name and version from the reminder:

```sh
sudo find /var/lib/kazeni/records -mindepth 2 -maxdepth 2 -name 'example-1.0-1' -exec rm -r {} +
```

The files that the package left behind then belong to no package. Delete them yourself if you want.

## Boot the previous system

1. Reboot and choose **Kazeni recovery** for the relevant UTC timestamp in the systemd-boot menu. If the menu is hidden, hold **Space** during boot. [systemd-boot documentation](https://www.freedesktop.org/software/systemd/man/latest/systemd-boot.html)
2. The recovery kernel and initramfs load the matching system snapshot. The same `/home` is mounted, with changes made before and after the update. System configuration and packages reflect the checkpoint. Keep backups for home data and disk failure.
3. Choose that entry again to return to the recovery system on a later boot. Select **Kazeni** to return to the main system.

> [!WARNING]
> Change no packages in a recovery system. It uses the same `/boot` as the main system, but it has older packages. Its older kernel would replace the one that the main system needs, and the main system would not start any more.

The updater, its repair and the Store refuse to work in a recovery system. Kazeni does not stop `pacman` or `mkinitcpio` if you run them yourself, so do not do that there. If the main system still starts, copy what you need, restart, choose **Kazeni** and run `sudo kazeni-update`. If it does not start, follow the next section.

Each run creates a dated recovery point. Recovery points retain changed filesystem blocks and a copy of the boot images. Each point has a Btrfs top-level subvolume, an EFI image directory under `/boot/kazeni-recovery/`, and an entry under `/boot/loader/entries/`, all with the same base name. If power is lost during checkpoint creation, an unpublished snapshot or image directory can be left behind.

In a disposable installed VM, use `sudo kazeni-update --checkpoint-only` to exercise recovery independently of mirror availability. Create a file in `/etc` before the checkpoint and another afterward, then boot the recovery entry. Verify that only the first file exists and that `findmnt -no FSROOT /` identifies the selected recovery subvolume. Files created in `/home` after the checkpoint should still be present.

### Restore and undo in Settings

These controls are available on a system that already included them when its checkpoint was created. A checkpoint made before upgrading from 0.58 still runs the older desktop. Use the [manual instructions](#make-a-recovery-system-the-main-one) there.

1. Boot the dated **Kazeni recovery** entry and verify that the desktop works. To leave without restoring, restart and choose **Kazeni OS**.
2. Open **System settings → Updates & recovery → Check recovery status**. Authenticate as an administrator. Check the date and available space on both the system and EFI partitions.
3. Choose **Make this system permanent** and review the confirmation. Packages, system settings and files under `/var` will come from the running checkpoint. Files under `/home` stay current. Save your work, confirm and wait for completion.
4. Restart and select **Kazeni OS**. To return to the saved main system, check recovery status again and choose **Undo restore**. Confirm and restart once more.

Kazeni saves the previous system even if it detects an incomplete package change or mismatched boot files. In that case it withholds **Undo restore** and reports the need for repair. The checks cannot guarantee that every saved system will start. Keep a separate backup.

If a change stops partway through, check recovery status again. Follow the instruction to boot the named checkpoint if needed, then select **Finish interrupted restore** or **Finish interrupted undo**. Leave the recovery entry, saved roots and boot files in place. Do not mix the manual steps below with an unfinished operation.

The same helper works in a terminal. Run `sudo kazeni-recovery status` to see the available action. Pass the exact non-null value of `restore` to `sudo kazeni-recovery restore ID`, or of `undo` to `sudo kazeni-recovery undo ID`. These commands apply the change directly. A successful command still requires a restart.

The helper retains system subvolumes named `@kazeni-previous-…` or `@kazeni-restored-…` and keeps boot files and progress records under `/boot/kazeni-recovery-actions/`. Only the latest restore has an undo action. Older saved systems can still take space. The cleanup instructions for `@broken` apply only to the manual method.

### Manage checkpoints in Settings

On an installed system, open **Settings → Updates & recovery → List checkpoints** and enter your account password. Select a checkpoint to see its date, version when available, boot file size and any reason Kazeni protects it. The list also shows free space on the system and EFI partitions.

Btrfs snapshots share data. Adding up the files in a snapshot would overstate what you could recover. Kazeni uses existing [full quota accounting](https://btrfs.readthedocs.io/en/latest/btrfs-quota.html) when it reports consistent figures. It leaves quota settings alone. **Unavailable** means Kazeni has no reliable estimate of the space used exclusively by that checkpoint. The EFI figure covers its boot files. Actual free space can change after removal as Btrfs finishes freeing blocks.

1. Select an older checkpoint and choose **Review removal…**. Check the date and reference. **Cancel** is the default.
2. Choose **Remove checkpoint** and authenticate to permanently remove its boot menu entry, EFI files and Btrfs snapshot. This leaves `/home` and the systems saved by restore and undo in place.
3. Choose **List checkpoints** again to check the result. If removal stopped partway through, Kazeni offers to finish it only when the remaining files match the recorded operation. Leave unverifiable or incomplete checkpoints in place for inspection.

Kazeni protects the running checkpoint, the newest checkpoint that passes verification and the checkpoint needed for undo. Updates and unfinished recovery operations can also prevent removal. If the selection changed, review a fresh list before trying again.

In a terminal, `sudo kazeni-recovery list` returns JSON. Only rows with a non-null `token` are eligible. After reviewing the row, pass its exact `id` and `token` to `sudo kazeni-recovery remove ID TOKEN`. The command rechecks the selection and removes it without another prompt.

To rehearse with an image that includes these controls, use the [installation trial prerequisites](install.md#rehearse-on-a-disposable-disk) and run `python3 scripts/checkpoint-test.py IMAGE.iso --output out/checkpoint-trial` with a new output directory. The script installs to a disposable encrypted disk, tests a stale selection, simulates a failure after the menu entry is removed, restarts, finishes cleanup and boots the surviving checkpoint. Screenshots and reports stay in the output directory.

### Make a recovery system the main one

Use these manual steps on an older system if the main system does not start any more. The recovery system becomes a new main system. The old one stays on the disk under another name.

- `/home` stays as it is.
- Everything else goes back to the time of the recovery point: packages, settings in `/etc` and data in `/var`.

1. Start the recovery entry and sign in. Open a terminal and get a root shell. The other commands need it, because fish does not understand all of them:

   ```sh
   sudo -i
   ```

2. Check where you are. The answer must begin with `/kazeni-recovery-`. Otherwise stop here.

   ```sh
   findmnt -no FSROOT /
   ```

3. Copy these lines as one block. They set the old system aside, make a new main system from the running one, and put its kernel back into `/boot`. If one step fails, the following ones do not run.

   ```sh
   point=$(basename "$(findmnt -nro FSROOT /)")
   mount -o subvolid=5 "UUID=$(findmnt -nro UUID /)" /mnt &&
   mv -T /mnt/@ /mnt/@broken &&
   btrfs subvolume snapshot "/mnt/$point" /mnt/@ &&
   cp "/boot/kazeni-recovery/$point/"* /boot/ &&
   sync &&
   umount /mnt &&
   echo "Done. Restart and choose Kazeni."
   ```

4. If you see **Done**, restart, choose **Kazeni** and run `sudo kazeni-update`.

These steps do not change the recovery system itself. If something goes wrong, you can start it again. Run `umount /mnt` before you try the steps once more. If `mv` reports that `/mnt/@broken` is not empty, you did this once before. Then [remove the old system](#remove-what-you-no-longer-need) first.

### Remove what you no longer need

Use [Settings](#manage-checkpoints-in-settings) when available. The manual steps below are for older systems and bypass the checks for protected checkpoints. Never use them during an unfinished recovery operation.

Kazeni never removes a recovery point by itself. Each one takes space on `/boot`. When too little is left, the updater says so and changes nothing. Then remove the oldest points. Keep at least the newest one, and never remove the one that is running.

Start the main system and get a root shell with `sudo -i`. List the points:

```sh
ls /boot/kazeni-recovery
```

Set `point` to one of these names, and run the block:

```sh
point=kazeni-recovery-20261225T055424Z-7e012576
mount -o subvolid=5 "UUID=$(findmnt -nro UUID /)" /mnt &&
rm "/boot/loader/entries/${point:?}.conf" &&
btrfs subvolume delete --recursive "/mnt/${point:?}" &&
rm -r "/boot/kazeni-recovery/${point:?}"
umount /mnt
```

To remove an old main system that you set aside:

```sh
mount -o subvolid=5 "UUID=$(findmnt -nro UUID /)" /mnt &&
btrfs subvolume delete --recursive /mnt/@broken
umount /mnt
```

## After the keyring of pacman was made again

Some guides for package errors tell you to delete `/etc/pacman.d/gnupg` and to run `pacman-key --init` and `pacman-key --populate archlinux`. On a computer with a [package source](package-source.md), pacman then refuses its commands or asks `Import PGP key`. The list of Kazeni's packages was signed by a key that existed only in the old keyring.

1. Answer **n** to that question. With **y**, pacman sends the fingerprint of your computer's own old key to a public key server. Nobody has that key, so it does not help.
2. Run `sudo kazeni-update` once. It signs the list again and lets pacman accept the key of the source again before it does anything else, also if the source cannot be reached. Pacman and the Store work after that.

Until then, the Store cannot read the package lists. It says so and names this command. If you install or remove an app with `sudo kazeni-store-action` in a terminal, that program signs the list again itself. The key of the source still waits for the next update.

## Graphics and network diagnostics

Run `kazeni-hardware` to see the detected PCI graphics and network devices, kernel drivers, DRM cards, and network interface states. Run it as your desktop user to see the graphics mode that the login session will try. Installed desktops use the [graphical sign-in service](session.md). Choose **Kazeni OS (software rendering)** at boot if the accelerated session cannot start. Use **Ctrl+Alt+F2** for a text login. The live desktop tries a software session if accelerated Hyprland exits with an error. Software rendering still requires a working kernel display path.
