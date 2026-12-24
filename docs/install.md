# Install Kazeni OS

[Documentation](README.md) · [Live image](live.md) · [Image history](image-history.md)

**The installer erases a whole disk. It has been tested in virtual machines only.** This is development media. Use a disposable VM and a fresh disk without data. The installer writes an entire disk. **LUKS2 encryption is selected by default** for the system and home directories. The EFI partition, including the kernel and initramfs, remains unencrypted. There is no dual boot, recovery of existing files, Secure Boot support or automatic recovery from an interrupted install. A disk without recognized signatures can still contain valuable data. Disconnect drives you want to keep. Never rely on the disk filter as a backup.

## Before you start

- [Build and verify the image](live.md) on a trusted machine. The development signing key is temporary. Keep the installation media connected until shutdown.
- Use x86-64 UEFI with Secure Boot off, keyboard and graphics, reliable power and a dedicated blank drive of at least 24 GiB. Specify a disk serial in your hypervisor. The installer recognizes SATA/SCSI, NVMe and virtio disk names and excludes removable, read-only, partitioned, mounted and signature-bearing disks. Boot the ISO directly as a DVD or raw image. File-based multiboot tools are unsupported.
- Installation needs no network. The desktop can work without virtualization. Agent VMs and CI jobs require KVM, including nested virtualization when running inside another VM.

## Install from the desktop

1. Open the launcher with **Super+Space**, search **Install Kazeni** and press Enter. Alternatively run `kazeni-setup` in a terminal.
2. Select **Find blank disks**. Choose the intended disk by path, capacity, model and serial number. Stop if anything is unclear.
3. Choose storage protection. For encryption use a separate disk passphrase of 16–128 printable ASCII characters that you can type on a US keyboard at boot. Record the eight groups of digits with the dashes somewhere private off the machine. Anyone with that recovery key can unlock the volume. There is no remote escrow. Going back to the protection step generates a new key when you continue. Turning encryption off leaves the entire system readable from the disk.
4. Choose an unused local username, hostname and a unique password. This user can administer the system through sudo. The live user has no installed login.
5. Review the disk and account. Type the exact confirmation shown and select **Erase disk and install**. The helper checks the compressed system checksum and disk identity again before partitioning. Keep the machine powered on. Failure after partitioning leaves a partial installation. Do not retry on a different disk unless you intend to erase that disk too.
6. When setup confirms completion, shut down, disconnect the installation media and select the target disk in firmware. Kazeni uses the fallback EFI boot path and leaves firmware boot order unchanged. For encrypted installations, unlock at the early boot prompt with the disk passphrase or the recovery key including dashes. Then [sign in graphically](session.md) with your account password. Pick a theme with Kitsu, choose motion and companion preferences, then save. Search **Welcome to Kazeni** to revisit setup.

## Disk recovery

The installer uses [cryptsetup](https://man.archlinux.org/man/cryptsetup-luksAddKey.8.en) with two LUKS2 key slots. Before copying the desktop it tests the recovery key and opens the volume using the disk passphrase. Both boot entries and subsequent checkpoints use the [systemd initramfs unlock prompt](https://man.archlinux.org/man/systemd-cryptsetup-generator.8.en). A checkpoint cannot reset disk keys. Changing your login password does not change either disk key. If you lose one unlock method, use the other to boot, back up your files and arrange replacement credentials. Losing both can make your data unrecoverable. Do not record, share or screenshot the recovery page.

## On the installed system

Open [System settings](settings.md) to manage devices, updates and recovery. Run `kazeni-hardware` for PCI and graphics details and `nmtui` for NetworkManager. Open **Kazeni Mission Control** from the launcher and choose a trusted Git worktree. The installed CLI is `kazeni`, so source examples beginning with `python3 -m kazeni` become `kazeni` followed by the same arguments. The host tools live under `/opt/kazeni` alongside a copy of the installer volume for isolated guests. Remote management and [CI dispatch](distributed.md) require separate owner setup. Tailscale, local model weights and third-party clients are optional and require their own installation.

The installer creates GPT, a 2 GiB FAT32 EFI partition at `/boot`, and Btrfs subvolumes for the system and home directories. [Create a checkpoint and update](recovery.md) before relying on the system. The updater handles Arch packages. Kazeni-specific files and the guest ISO still require a new build to pick up project changes. Keep separate backups of personal data and credentials.

## Rehearse on a disposable disk

Run `make install-live-test` on a KVM host with QEMU, qemu-img, OVMF, Python Pillow and Tesseract English OCR. It creates a new 32 GiB sparse qcow2 disk in a temporary directory, boots the ISO with three virtual CPUs, 3 GiB of RAM and no network access, drives the setup screens and boots the installed disk with fresh firmware variables. It unlocks with the passphrase, signs in, tests a rejected and accepted screen unlock, and boots a checkpoint using the recovery key. Marker files verify system rollback and home persistence. The recovery key is read from a temporary frame in shared memory. Screenshots and logs remain in the private output directory. The harness has no option for an existing target disk. A visual change or slower host can cause a screen recognition timeout.
