# Kazeni OS live desktop 0.55.1

[Documentation](README.md) · [Install](install.md) · [Image history](image-history.md)

This development image starts a local, unprivileged `live` session automatically. Use a disposable x86-64 UEFI VM with Secure Boot off. Booting alone leaves disks untouched. The optional [graphical installer](install.md) can erase a disk after explicit confirmation. Changes in the guest disappear when it closes. The image forwards the journal to a serial port for debugging, so keep secrets out of the session and its logs.

## Build

Run `make doctor` first. It says what is missing and names the packages for your system. You need a trusted Linux x86-64 machine with Git, Make, Python 3.11 or later, Docker, network access and about 12 GiB of free disk space. The build uses a **privileged Docker container** because Archiso performs mounts and uses loop devices. The image is built from the **last commit**. The build refuses to start with changed files, or if Git cannot read the repository, and names new files that are not committed and so not in the image. An unpacked source archive has no repository and is built as it is. To try changes before you commit them, run `scripts/build-iso --changed`. Such an image has every file of the checkout, so do not give it to others. Inspect the checkout first. Use a dedicated builder and keep this step out of untrusted pull request automation.

```sh
make iso
(cd out && sha256sum -c SHA256SUMS)
```

The [builder](../scripts/build-iso) pins the Arch container by digest. It brings that container to the [day of Arch](package-source.md#the-tested-set) in [packaging/arch-date](../packaging/arch-date), forward or back, builds [Kazeni's packages](package-source.md#the-packages) and Quickshell as an unprivileged user, creates a signed local package repository and runs Archiso with the [live profile](../iso/profiledef.sh). A build of 0.51.0 took 9 minutes with 10 CPU threads and used up to 9.1 GiB of disk space for a while. Each build replaces the development artifacts in `out/`. The files there belong to root. Copy any previous build you want to keep elsewhere first.

| Output | Contents |
| --- | --- |
| `kazeni-0.55.1-x86_64.iso` | Read-only boot media |
| `packages.txt` | Versions of all installed packages |
| `SHA256SUMS` | Checksums for the ISO and package list |
| `SHA256SUMS.sig`, `build-key.asc` | Detached signature and public development key |

Each builder generates a short-lived signing key. The private key stays in the disposable builder. To check that the files match this build, run the following in a subshell with GnuPG installed.

```sh
(
  set -eu
  cd out
  export GNUPGHOME="$(mktemp -d)"
  trap 'gpgconf --kill gpg-agent || true; rm -rf "$GNUPGHOME"' EXIT
  gpg --import build-key.asc
  gpg --verify SHA256SUMS.sig SHA256SUMS
  sha256sum -c SHA256SUMS
)
```

The build prints the fingerprint of its key at the end. You need it to [replace the image for virtual machines](package-source.md#the-image-for-virtual-machines) on an installed system.

A key delivered alongside the image cannot establish who published it. There is [no production signing identity yet](release-key.md). The [reference manifest](../iso/manifest.x86_64) lists the expected 0.55.1 packages, including the QLogic firmware. Compare it with `diff -u iso/manifest.x86_64 out/packages.txt`. Two builds of the same day have the same packages of Arch, because they come from its archive. The images themselves still differ, for example in their build time.

The desktop package build also downloads the archived [Adaptec firmware and licence](licensing.md#adaptec-sas-firmware). A failed download or SHA-256 mismatch stops the build.

### Build with local firmware

Most machines need no extra files. If [Hardware](hardware.md#pci-driver-firmware) identifies a controller that needs external firmware, put trusted files you have permission to use in a directory outside the checkout. Use regular, nonempty files with these exact names. The builder ignores other names and rejects symbolic links for the selected files.

- Renesas USB 3 needs `renesas_usb_fw.mem` on cards without usable onboard firmware.
- Western Digital WD719x needs both `wd719x-risc.bin` and `wd719x-wcs.bin`.

```sh
scripts/build-iso --local-firmware /path/to/firmware
(cd out/local-firmware && sha256sum -c SHA256SUMS)
```

**Keep this ISO private.** The builder writes the image and its verification files to `out/local-firmware/`. It checks that the live filesystem and early boot image contain exact copies of the supplied files. It cannot verify that the files work with your controller. The installer copies them to `/usr/lib/firmware/` as local files outside the package manager. You are responsible for keeping them up to date.

## Boot and use

`make doctor` checks these requirements too. You need Python 3.11 or later, QEMU 7.1 or later for x86-64, and OVMF firmware, which is a matching pair of a code file and a variables file. The launcher looks in `/usr/share/OVMF`, `/usr/share/edk2/x64`, `/usr/share/edk2-ovmf/x64` and `out/firmware` for `OVMF_CODE.fd` with `OVMF_VARS.fd`, or the same names with `_4M` or `.4m` before `.fd`. For other locations, export `OVMF_CODE` and `OVMF_VARS` with the paths to those two files. KVM access is recommended. Without it, QEMU emulates the processor, which is very slow.

- `make live` opens a window on a graphical host. This needs QEMU's GTK support, which can be a separate package. Close the window to end the session.
- `make boot-test` runs without a host display and ends by itself. It waits for the desktop, opens the launcher, two applications, the overview and the agent commands, and checks that the screen changes each time. It saves eleven pictures and two logs in a new `out/boot-*/` directory. That took one minute on a computer with 10 CPU threads. The pictures are PPM files, which most image viewers open. For a slow computer, run `python3 scripts/boot-test.py out/kazeni-0.55.1-x86_64.iso --output out/slow-test --timeout 600` with a fresh output directory.

Both modes use a private copy of the firmware variables, 3 GiB of RAM, two virtual CPUs, virtio graphics, a read-only CD-ROM, no network adapter and no writable guest disk. The 3 GiB allocation covers this desktop check only. The planned 16 GB reference system still needs testing with concurrent agents.

| Shortcut | Action |
| --- | --- |
| Super+F1 | List of [all shortcuts](daily-use.md) |
| Super+Space | Search applications, settings and themes. Select with arrows and Enter, dismiss with Esc |
| Super+A | [Agent commands](commands.md) |
| Super+Tab | [Desktop overview](overview.md) |
| Super+N | Notifications and Do not disturb |
| Super+Return / Super+E | Open foot with Fish / Thunar |
| Super+S / Super+K | Open the control centre / Kitsu panel |
| Super+1–9 | Focus a workspace. Add Shift to move the window |
| Super+arrow | Focus a neighbour. Add Shift to move the window |
| Super+Q / F / V / J | Close, maximise, toggle floating or change split direction |
| Print Screen | [Screenshot](daily-use.md#screenshots) of an area or window |

## Checks and boundaries

`make test` runs the unit and integration tests. They need no root rights and no virtual machine. Some are skipped when optional programs such as `jq`, `age` or Node.js are missing. [Contributing](../CONTRIBUTING.md#test) has more about tests. The separate VM test, `make boot-test`, rejects Hyprland configuration errors and waits for the bar, wallpaper and Kitsu Wayland surfaces. It sends keyboard events over a private QEMU socket, opens Kitsu on Wind, searches for Orbit, displays a directory listing in foot, tiles Thunar beside it, switches workspaces through the overview, returns to the tiles and opens agent commands. It checks for substantial frame changes and writes PPM captures plus serial and QEMU logs under `out/boot-*/`. Inspect the frames to confirm the intended content. Frame differences alone cannot identify applications.

The builder compiles [Quickshell](../packaging/quickshell/PKGBUILD) from a pinned commit, using the Qt development packages of the tested day. This step uses three concurrent compiler jobs. With `scripts/build-iso --source DIRECTORY --key KEY`, the build takes the package from a [package source](package-source.md#build-a-source) that already has it for the same Qt. It does so only if this key has signed the package. The public key must be in your GnuPG keyring. The build checks that the ISO contains this rebuild and matching qt6-base and qt6-declarative package versions. The boot test rejects a Quickshell Qt mismatch warning. Recheck compatibility after system upgrades.

The image and package source builders also compile [Kazeni’s portal backend](../packaging/portal/PKGBUILD) from Hyprland portal 1.5.0. The recipe checks the source, protocol and patch hashes. The [window sharing patch](../packaging/portal/window-capture.patch) adapts the upstream fixes for [retrying failed captures](https://github.com/hyprwm/xdg-desktop-portal-hyprland/pull/470) and [renegotiating buffers](https://github.com/hyprwm/xdg-desktop-portal-hyprland/pull/478). When changing the snapshot or patch, check the linked libraries, update the portal package release and repeat the [installed sharing trial](hardware.md#desktop-follow-ups-on-the-installed-system). The live boot test cannot exercise sharing.

The [local controller and MCP server](tasks.md) run on the host. The installer places the controller and a guest ISO on the target disk. The guest task helper starts only when a read-only Kazeni task disk is present. The host supplies separate virtio ports for [coding sessions](coding.md). The offline tree and ripgrep archives are bundled outside the installed package manifest. Ordinary live boots run the desktop alone. A shared model service remains planned. The [interactive design study](../design/README.md) shows proposed workflows. Physical GPUs, multi-monitor setups, audio devices and suspend still need qualification.
