# Install Kazeni OS

[Documentation](README.md) · [Live image](live.md) · [Image history](image-history.md)

**The installer erases a whole disk. It has been tested in virtual machines only.** This is development media. Use a disposable VM and a fresh disk without data. The installer writes an entire disk. **LUKS2 encryption is selected by default** for the system and home directories. The EFI partition, including the kernel and initramfs, remains unencrypted. There is no dual boot, recovery of existing files, Secure Boot support or automatic recovery from an interrupted install. A disk without recognized signatures can still contain valuable data. Disconnect drives you want to keep. Never rely on the disk filter as a backup.

## Before you start

- [Build and verify the image](live.md) on a trusted machine. The development signing key is temporary. Keep the installation media connected until shutdown.
- Use x86-64 UEFI with Secure Boot off, keyboard and graphics, reliable power and a dedicated blank drive of at least 24 GiB. Specify a disk serial in your hypervisor. The installer recognizes SATA/SCSI, NVMe and virtio disk names and excludes removable, read-only, partitioned, mounted and signature-bearing disks. Boot the ISO directly as a DVD or raw image. File-based multiboot tools are unsupported.
- Installation needs no network. The desktop can work without virtualization. Agent VMs and CI jobs require KVM, including nested virtualization when running inside another VM.

## Install from the desktop

1. Open the launcher with **Super+Space**, search **Install Kazeni** and press Enter. Alternatively run `kazeni-setup` in a terminal.
2. Select **Get started** and choose your [keyboard](#keyboard-and-startup). Type to search and press Enter. The installer uses the layout from that moment. Try it in the text field before you go on.
3. Choose your time zone and formats. Setup suggests both from the keyboard. Formats set how dates, numbers and paper sizes look and which day starts the week. The interface stays in English.
4. Select **Find blank disks**. Choose the intended disk by path, capacity, model and serial number. Stop if anything is unclear.
5. Choose storage protection. For encryption use a separate disk passphrase of 16–128 characters. Setup lists the symbols that your keyboard cannot type at startup and refuses them. Record the eight groups of digits with the dashes somewhere private off the machine. Anyone with that recovery key can unlock the volume. There is no remote escrow. Going back to the protection step generates a new key when you continue. Turning encryption off leaves the entire system readable from the disk.
6. Choose an unused local username, hostname and a unique password. This user can administer the system through sudo. The live user has no installed login.
7. Review the disk and account. Type the exact confirmation shown and select **Erase disk and install**. The helper checks the compressed system checksum and disk identity again before partitioning. Keep the machine powered on. Failure after partitioning leaves a partial installation. Do not retry on a different disk unless you intend to erase that disk too.
8. When setup confirms completion, shut down, disconnect the installation media and select the target disk in firmware. Kazeni uses the fallback EFI boot path and leaves firmware boot order unchanged. For encrypted installations, unlock at the early boot prompt with the disk passphrase or the recovery key including dashes. Then [sign in graphically](session.md) with your account password. Pick a theme with Kitsu, choose motion and companion preferences, then continue to [add a browser](session.md#first-start). Search **Welcome to Kazeni** to revisit setup.

## Keyboard and startup

One choice covers the installer, the disk unlock prompt, text consoles, sign-in, the desktop and the lock screen. The desktop uses XKB layouts. The unlock prompt and the text consoles use console keymaps, which are a separate set. Kazeni pairs each layout with the console keymap that matches it best. It offers a layout only if letters, digits and the dash are on the same keys in both, so you can always type the recovery key. Symbols can differ. Setup compares both sets on your machine and accepts only passphrase characters that need the same keys at startup. The image build repeats the check for every offered layout. The installer also loads the keymap from inside the new boot image, and stops if it is not there.

- Use the number row for disk keys. Num Lock is usually off at the unlock prompt, so the keypad types nothing there. Setup does not accept keypad input for the disk passphrase.
- Some layouts, such as French AZERTY, need **Shift** for digits. Setup says so on the recovery page.
- Layouts without Latin letters, such as Greek or Russian, are added next to US English. Press **Alt+Shift** to switch. The unlock prompt and the text consoles stay on US English, and sign-in starts with it. [Sign-in](session.md#sign-in) shows the active layout. Setup asks for a login password in US English for these layouts.
- The kernel and initramfs are not encrypted. They contain the name of your keymap, but no keys.

You can change the keyboard, time zone and formats later in [System settings](settings.md#keyboard-and-region). Clock synchronisation over the network is on after installation.

## Disk recovery

The installer uses [cryptsetup](https://man.archlinux.org/man/cryptsetup-luksAddKey.8.en) with two LUKS2 key slots. Before copying the desktop it tests the recovery key and opens the volume using the disk passphrase. Both boot entries and subsequent checkpoints use the [systemd initramfs unlock prompt](https://man.archlinux.org/man/systemd-cryptsetup-generator.8.en). A checkpoint cannot reset disk keys. Changing your login password does not change either disk key. If you lose one unlock method, use the other to boot, back up your files and arrange replacement credentials. Losing both can make your data unrecoverable. Do not record, share or screenshot the recovery page.

## On the installed system

Open [System settings](settings.md) to manage devices, updates and recovery. Run `kazeni-hardware` for PCI and graphics details and `nmtui` for NetworkManager. Open **Kazeni Mission Control** from the launcher and choose a trusted Git worktree. The installed CLI is `kazeni`, so source examples beginning with `python3 -m kazeni` become `kazeni` followed by the same arguments. The host tools live under `/opt/kazeni` alongside a copy of the installer volume for isolated guests. Remote management and [CI dispatch](distributed.md) require separate owner setup. Tailscale, local model weights and third-party clients are optional and require their own installation.

The installer creates GPT, a 2 GiB FAT32 EFI partition at `/boot`, and Btrfs subvolumes for the system and home directories. [Create a checkpoint and update](recovery.md) before relying on the system. The updater handles the packages of Arch. It also updates Kazeni itself if you [add a package source](package-source.md). There is no public one yet. The image for virtual machines is [replaced separately](package-source.md#the-image-for-virtual-machines).

**From 0.50 or older:** these versions cannot update to 0.51, because their files do not belong to packages that can be replaced. Save your data and install 0.51 on a blank disk. Keep separate backups of personal data and credentials.

## Rehearse on a disposable disk

Run `make install-live-test` on a KVM host with QEMU, qemu-img, OVMF, Python Pillow and Tesseract English OCR. It creates a new 32 GiB sparse qcow2 disk in a temporary directory, boots the ISO with three virtual CPUs, 3 GiB of RAM and no network access, drives the setup screens with a French AZERTY keyboard and boots the installed disk with fresh firmware variables. It unlocks with a passphrase whose letters and symbols are on other keys than in US English, signs in, tests a rejected and accepted screen unlock, and creates a checkpoint. It then changes the keyboard to US English in System settings and unlocks the main system with it. Last, it boots the checkpoint, which kept the French layout, using the recovery key. Add `--keyboard us` to `scripts/install-test.py` to install with US English and change to French. Marker files verify system rollback and home persistence. The recovery key is read from a temporary frame in shared memory. Screenshots and logs remain in the private output directory. The harness has no option for an existing target disk. A visual change or slower host can cause a screen recognition timeout.
