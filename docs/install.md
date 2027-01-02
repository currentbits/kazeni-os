# Install Kazeni OS

[Documentation](README.md) · [Live image](live.md) · [Image history](image-history.md)

**The installer erases a whole disk. It has been tested in virtual machines only.** This is development media. Use a disposable VM or a disk whose data you do not need. The installer writes an entire disk. It can [erase a used disk](#erase-a-used-disk), for example one with Windows or Linux on it, after it shows you what is on it. **LUKS2 encryption is selected by default** for the system and home directories. The EFI partition, including the kernel and initramfs, remains unencrypted. There is no installation beside another system, recovery of erased files, Secure Boot support or automatic recovery from an interrupted install. A disk without recognized signatures can still contain valuable data. Disconnect drives you want to keep. Never rely on the disk filter as a backup.

## Before you start

- [Build and verify the image](live.md) on a trusted machine. The development signing key is temporary. Keep the installation media connected until shutdown.
- Use x86-64 UEFI with Secure Boot off, keyboard and graphics, reliable power and a disk of at least 24 GiB that Kazeni may have entirely. A new installation takes about 5 GiB. The apps offered at the first start add about 3 GiB more, and updates and recovery entries need room too. Specify a disk serial in your hypervisor. The installer recognizes SATA/SCSI, NVMe and virtio disk names. It [does not offer](#disks-that-are-not-offered) removable, read-only or mounted disks and members of a RAID or of a volume over several disks. Boot the ISO directly as a DVD or raw image. File-based multiboot tools are unsupported.
- Installation needs no network. The desktop can work without virtualization. Agent VMs and CI jobs require KVM, including nested virtualization when running inside another VM.

## Install from the desktop

1. Open the launcher with **Super+Space**, search for **Install Kazeni**, press **↓** to select it and press **Enter**. Alternatively run `kazeni-setup` in a terminal.
2. Select **Get started** and choose your [keyboard](#keyboard-and-startup). Type to search and press Enter. The installer uses the layout from that moment. Try it in the text field before you go on.
3. Choose your time zone and formats. Setup suggests both from the keyboard. Formats set how dates, numbers and paper sizes look and which day starts the week. The interface stays in English.
4. Select **Find disks**. Blank disks come first, then used disks. Nothing is selected for you. Choose the intended disk by path, capacity, model and serial number. Stop if anything is unclear. A disk that is missing from the list is shown below it with the reason. For a used disk, **Erase the whole disk** lists what will be lost. The [Windows preview](#preview-a-windows-layout) is a separate, read-only action. Continue only after you tick that you have a backup or need nothing on it.
5. Choose storage protection. For encryption use a separate disk passphrase of 16–128 characters. Setup lists the symbols that your keyboard cannot type at startup and refuses them. Record the eight groups of digits with the dashes somewhere private off the machine. Anyone with that recovery key can unlock the volume. There is no remote escrow. Going back to the protection step generates a new key when you continue. Turning encryption off leaves the entire system readable from the disk.
6. Choose an unused local username, hostname and a unique password. This user can administer the system through sudo. The live user has no installed login.
7. Review the disk and account. Type the exact confirmation shown and select **Erase disk and install**. For a blank disk it is `ERASE` and the path, for example `ERASE /dev/sda`. For a used disk it also names the serial number, for example `ERASE /dev/sda S4EWNX0R123456`. The helper checks the compressed system checksum and disk identity again before it erases anything. Keep the machine powered on. Failure after partitioning leaves a partial installation. Do not retry on a different disk unless you intend to erase that disk too.
8. When setup confirms completion, shut down, disconnect the installation media and select the target disk in firmware. Kazeni uses the fallback EFI boot path and leaves firmware boot order unchanged. If the disk held Windows before, see [old boot entries](#old-boot-entries). For encrypted installations, unlock at the early boot prompt with the disk passphrase or the recovery key including dashes. Then [sign in graphically](session.md) with your account password. Pick a theme with Kitsu, choose motion and companion preferences, then continue to [add your apps](session.md#first-start). Search **Welcome to Kazeni** to revisit setup, or **Add your apps** for the apps alone.

## Preview a Windows layout

The preview cannot install Kazeni. **Erase the whole disk** still destroys Windows, its boot files and its recovery partitions. Stop after the preview if you want to keep Windows.

1. Choose **Find disks** and check the path, capacity, model and serial number. On an eligible used disk choose **Install alongside Windows · Preview** to open the read-only preview.
2. Compare the current partitions with the proposed layout. **New** marks a separate 2 GiB Kazeni EFI partition and a Kazeni system partition using the remainder of the largest suitable gap. Toggling LUKS2 only changes the preview. There is no passphrase prompt or installation button.
3. **Back to disk selection** or Escape clears the selection. **Cancel** closes Setup. Scan again after any disk change. The preview describes the last scan and gives no permission to write.

The preview looks for matching primary and backup GPTs, a matching kernel partition map, a FAT EFI partition, a Microsoft reserved partition, one NTFS basic data partition and optionally one NTFS recovery partition. A single unallocated gap must contain at least 24 GiB after rounding inward to MiB boundaries. Free space inside a Windows volume does not count. Setup explains why it cannot propose a layout for unsupported disks, including BitLocker volumes. It never shrinks, decrypts or mounts a volume for this check.

Partition types and signatures alone cannot establish that Windows will boot. The preview changes neither the Windows boot files nor the firmware boot order. [Secure Boot](secure-boot.md) remains a proposal.

### Repeat the preview trial

On a KVM host with OVMF, xorriso, sgdisk and QEMU, use a trusted 0.61.0 ISO and the project's standalone 32 GiB [Windows CI image](windows.md). Give the trial a new output directory.

```sh
python3 scripts/alongside-test.py out/kazeni-0.61.0-x86_64.iso "$KAZENI_WINDOWS_IMAGE" out/preview-trial
```

The trial verifies that the installer helper and Setup window on the ISO match the source checkout. It runs those files directly from the live system. It runs the Qt interface offscreen as the live user on two separate boots. The first uses the original disk size. The second uses a temporary backing layer with 32 GiB added beyond the existing partitions and a relocated backup GPT. Each boot gets a fresh writable overlay. The test checks guest write and discard counters and looks for changes in the overlay after shutdown. It then boots Windows from the second result on another disposable layer and checks the guest agent. Only the serial logs remain.

## Erase a used disk

Setup reads what is on a disk without mounting or changing anything. For a used disk it shows the model, size and serial number, and for each partition its size, its label and what it is: Windows, Linux, EFI, Encrypted (BitLocker or LUKS), Data or Unknown. Labels come from the disk itself, so Setup shortens them to 40 characters and removes control and direction characters. Kazeni cannot look inside an encrypted partition. If it finds a partition table without partitions it can read, or data without any known signature, it says so and calls the disk used. It calls a disk blank only when it finds no partition table, no known signature and nothing but zeros in the first and last MiB. A blank disk can still hold data in the middle.

Everything on the disk you choose is lost and cannot be brought back. Kazeni writes only to this disk. If an encrypted or other volume on it also uses other disks, that volume stops working there too. Before Setup erases, it opens and locks the disk and scans it again. It stops if anything changed since you saw the list: a partition, a label, the partition table or the first or last MiB of the disk. The window cannot choose a used disk alone: the helper accepts a used disk only when the request says so and the confirmation names that disk and its serial number. Setup keeps the disk open until the new file systems exist. Before it formats a new partition, it checks through the kernel that the partition belongs to that disk and has the start and size that Setup just wrote.

Erasing removes every signature that the [libblkid](https://man.archlinux.org/man/wipefs.8.en) tools recognise on each old partition and on the disk. That includes both copies of the GPT, the protective MBR, file systems, BitLocker and LUKS headers and RAID labels. Then Setup zeroes the first and last MiB of the disk and of each old partition, and creates the new partitions. This keeps tools from finding the old system again. It is not a secure erase: most of the old data stays on the disk until it is overwritten. If the disk supports it, Setup first tells the disk that all blocks are free (TRIM or discard). On an SSD this usually makes the old data unreadable, and a thin virtual disk gives the space back. If the disk refuses or it takes longer than five minutes, the installation continues without it. If the disk then does not answer at all, Setup stops, because the disk may be failing.

You cannot close the Setup window during the installation. If it crashes or the desktop session ends, erasing still goes on until the new partition table is written, so the disk is never left halfway through that step. A power cut can still leave it there. If only the window is gone, the installation goes on to the end, but you no longer see its progress.

If the installation stops, the message says what happened to the old data:

- **Nothing on the disk was changed.** It stopped before erasing.
- **Erasing had started, so some old partitions may be erased.** Kazeni is not installed.
- **The old partitions are erased, and Kazeni is not installed.** Start the installer again. The disk now appears as used or blank.

After the last two, file recovery tools may still find some old files if nothing else is written to the disk. If the disk accepted TRIM, the message says so, and the old files are probably gone.

If a program still holds an old partition open, the kernel can keep the old partition table in use. Setup then stops before it formats anything and asks you to restart the computer and install again.

**Tried in virtual machines on 26 and 27 December 2026**, with throwaway disk images only. Nothing was tried on a physical computer.

- `scripts/install-test.py --used` passed with the 0.54.0 image. The second used disk kept the same SHA-256, no old signature was found, and the installed system unlocked and signed in.
- In the window, with twelve disks attached: the list showed ten disks at full size, blank ones first, and said why the other two were missing. Setup went through the loss page, disk protection and review. A short confirmation kept the button disabled. A partition label changed while review was open, and Setup stopped with nothing changed. Going back from review cleared the tick and the typed confirmation, also for another disk. An encrypted installation on a used Windows disk finished and left only the new signatures.
- The window was killed before erasing, during erasing and during the copy. Each time the installation went on and finished. Each disk held a complete installation.
- SIGHUP during erasing was ignored. SIGTERM during erasing stopped the installation after the new partition table was written, with the message that the old partitions are erased. Before erasing, SIGTERM stopped it with nothing changed.
- With a program holding an old partition open, sfdisk wrote the new table and reported success, but the kernel kept the old partitions. Setup found this and stopped before formatting, with the message to restart.
- The power was cut right before the first erase. The used disk and a second disk kept the same SHA-256.
- On 27 December we tried Ctrl+C and logout during erasure with both the 0.53.0 and 0.54.0 images. Each time the disk had a complete new partition table and a second used disk kept the same SHA-256. After Ctrl+C the message said that the old partitions are erased. An installation without encryption on the same disk then finished, started and signed in.
- An earlier trial with the 0.52 image and an earlier helper recognised Windows, BitLocker, Linux, LUKS, LVM, MBR, whole-disk, empty and damaged partition tables. It left out RAID, ZFS, Btrfs and LVM over two disks. A cut right after erasing left a disk without signatures.

### Disks that are not offered

The list explains each missing disk in one line. Setup never offers:

- the disk that Kazeni runs from, also when it starts from a partition, a file on a disk or through device mapper,
- read-only and removable disks, and used disks on USB, which are often backups,
- disks smaller than 24 GiB, and disks without a serial number that Setup could show you,
- two disks that report the same serial number or WWN, which happens with two paths to one disk (multipath), because Setup cannot tell them apart,
- disks with anything mounted or used as swap, or held by LUKS, LVM, RAID or device mapper,
- members of a RAID set, of a ZFS pool or of bcache, and Btrfs or LVM volumes over several disks. Erasing one member would break the others. A Btrfs or LVM volume on one disk is offered. Kazeni cannot tell how many disks a ZFS pool uses, so it never offers ZFS. It also never offers a Btrfs seed device, which other volumes may be built on,
- Windows dynamic disks and disks of a Windows storage pool (Storage Spaces). Their volumes may use other disks.

To install on such a disk anyway, remove the volume first in the system that made it, for example in Disk Management or Storage Spaces on Windows. The live system of Kazeni does not include tools for software RAID, LVM, ZFS, bcache or Windows volumes.

### Old boot entries

Setup leaves the firmware boot variables alone, as it always has. After Windows is erased, the firmware may still list **Windows Boot Manager**. That entry points to a partition that no longer exists, so it cannot start anything. Most firmware skips it and starts Kazeni through the fallback path of the disk. If the computer says that no system was found, or shows the firmware menu, open the boot menu (often F12, F11, F8 or Esc) and choose the disk. In the firmware setup you can then move the disk to the top or delete the old entry. The old entry does not keep Kazeni from starting.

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

The installer creates GPT, a 2 GiB FAT32 EFI partition at `/boot`, and Btrfs subvolumes for the system and home directories. [Create a checkpoint and update](recovery.md) before relying on the system. The updater handles the packages of Arch. If you [add a package source](package-source.md), it also updates Kazeni itself, and both move together to a tested set. There is no public source yet. The image for virtual machines is [replaced separately](package-source.md#the-image-for-virtual-machines).

**From 0.50 or older:** these versions cannot update to 0.51 or later, because their files do not belong to packages that can be replaced. Save your data and install 0.54. Keep separate backups of personal data and credentials.

## Rehearse on a disposable disk

Run `make install-live-test` on a KVM host with QEMU, qemu-img, OVMF, Python Pillow and Tesseract English OCR. It creates a new 32 GiB sparse qcow2 disk in a temporary directory, boots the ISO with three virtual CPUs, 3 GiB of RAM and no network access, drives the setup screens with a French AZERTY keyboard and boots the installed disk with fresh firmware variables. It unlocks with a passphrase whose letters and symbols are on other keys than in US English, signs in, tests a rejected and accepted screen unlock, and creates a checkpoint. It then changes the keyboard to US English in System settings and unlocks the main system with it. Last, it boots the checkpoint, which kept the French layout, using the recovery key. Add `--keyboard us` to `scripts/install-test.py` to install with US English and change to French. Marker files verify system rollback and home persistence. Add `--used` to install on a used disk instead: the target looks like an old Windows disk, with NTFS signatures written by the script, and a second used Linux disk is attached. The test checks that the second disk keeps the same SHA-256 and that the installed system finds no old signature. The recovery key is read from a temporary frame in shared memory. Screenshots and logs remain in the private output directory. The harness never uses an existing disk. It makes its own disk images. A visual change or slower host can cause a screen recognition timeout.
