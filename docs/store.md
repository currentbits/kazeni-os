# Kazeni Store

[Documentation](README.md) · [System settings](settings.md) · [Updates and recovery](recovery.md) · [Store direction](distribution.md#store-and-extensions)

On an installed Kazeni desktop, press **Super+Space** and open **Kazeni Store**. The store installs and removes stock packages from the signed Arch **core** and **extra** repositories. It does not run in the live image or inside an agent guest.

## Sections

- **Discover** opens with **Today’s pick**, a banner for one catalogue entry. The pick changes daily. Below the banner is a grid of 49 well-maintained applications for the internet, office, development, graphics, media, utilities and fonts. It includes every app of the [first start](session.md#first-start). **Add your apps…** above it opens that page again, with its groups and one transaction for all of them. The shelf ships with the store and works offline. Kazeni checks each entry against your local package lists. Missing entries are marked **Unavailable**. A fresh installation starts with a snapshot of the builder’s official package indexes. The first download may need a full update if the mirror has moved on.
- **Search** looks up names and descriptions across all of core and extra with `pacman -Ss`. It reads the package lists already on disk, so it works offline and never contacts a mirror.
- **Installed** lists packages that you or Kazeni installed explicitly. Dependencies are left to pacman.
- **Updates** shows how many upgrades the local lists contain and when the lists were last refreshed. **Install updates** opens the guarded [Kazeni updater](recovery.md). It saves a bootable checkpoint and upgrades all packages in one transaction. A separate **Kazeni OS** section shows the version of Kazeni, whether a newer one is waiting and where its packages come from. There is [no public source for them yet](package-source.md), and the section says so.
- **Development** offers optional [Python, Rust and JavaScript presets](#development-presets).

Select a package to see its repository, version, download and installed size, licence and website.

The apps that a new installation has, such as Chromium and mpv, are ordinary packages. The Store lists them under **Installed** and can remove each of them. Nothing of Kazeni depends on them, so an update does not bring them back.

## Development presets

Open **Development** in the Store or press **Ctrl+5**. Each preset installs its tools in one transaction from the official Arch repositories.

| Preset | Requested packages |
| --- | --- |
| Python | `python` and `python-pip`. The interpreter already ships with Kazeni. |
| Rust | `rust`, which provides the compiler, Cargo and rustfmt. |
| JavaScript | `nodejs` and `npm`. |

Choose **Review…** to see what would be added, including dependency names, versions and the total download estimate. Pacman skips packages that are already up to date. Choose **Install in Terminal…** to proceed. Enter your administrator password and approve pacman’s final package list to begin the install. **Cancel** in the review dialog or answer **n** at the pacman prompt to leave the packages as they are.

Review uses the local package lists and works offline. If the required packages are already cached, pacman can install them offline. Otherwise a working connection to the configured Arch source is needed. If a download fails, read the error in Terminal, close it and retry after reconnecting. Use **Updates** if the local lists are missing, have pending updates or point to packages the source no longer has. If an install was interrupted after package changes began, follow the [normal recovery steps](recovery.md#if-an-update-is-interrupted) before retrying.

## Icons and screenshots

Since 0.49.1 Kazeni ships no icons or screenshots of other projects, because permission to redistribute them was not recorded. Each package shows a tile with its first letter. The store does not download pictures.

You can add your own pictures on an installed Kazeni. Packages with screenshots are then preferred for **Today’s pick**, followed by those with icons.

```text
/usr/share/kazeni/store/<pkgname>/icon.png   square icon, at least 128 px recommended
/usr/share/kazeni/store/<pkgname>/1.png      first screenshot, 16:10 recommended
/usr/share/kazeni/store/<pkgname>/2.png      … up to 8.png
```

`<pkgname>` is the exact Arch package name, for example `libreoffice-fresh`. Screenshots are optional. Numbering starts at 1 and stops at the first missing number. Packages without screenshots show no gallery. Artwork for packages outside the curated shelf also appears in Search and Installed.

The store treats artwork as untrusted input:

- Only PNG files are read. Each file must have the PNG signature and be a regular file. Icons are limited to 2 MiB and screenshots to 12 MiB. Neither side may exceed 4096 pixels, which is checked before decoding.
- The package name must be a valid Arch name. Symbolic links are allowed only if their target is inside `/usr/share/kazeni/store`.
- Files are read without blocking, so a FIFO cannot stall the window. A file that fails any check is treated as missing.

Images are loaded when needed and cached in memory. **Ctrl+R** or **F5** reloads artwork together with the package state.

### Screenshot gallery

The selected package’s screenshots appear below its description. A row of thumbnails is shown when there is more than one.

| Key | In the details panel | In the enlarged viewer |
| --- | --- | --- |
| **Tab** | Focus the screenshot | — |
| **←** **→** | Previous or next screenshot | Previous or next screenshot |
| **Enter**, **Space** or click | Enlarge | Space shows the next screenshot |
| **Home** **End** | — | First or last screenshot |
| **Esc** | — | Close and return to the same screenshot |

The enlarged viewer fills most of the store window. The banner hides when the window is shorter than 640 pixels, and the details panel scrolls when there is not enough height. The layout is tested at 1280 × 740, 1024 × 600 and 800 × 520.

| Status | Meaning | Store action |
| --- | --- | --- |
| Available | In core or extra and not installed | Install |
| Installed | Explicitly installed from core or extra | Remove |
| Dependency | Pulled in by another package | None. Pacman removes it when unused |
| Update waiting | A newer version is in the local lists | Install updates |
| Kazeni core | Needed to boot, unlock, sign in or run the desktop | None |
| External | Installed from the AUR, a local build or another repository | Manage it in Terminal |
| Unavailable | Not in your local copy of core or extra | Install updates to refresh the lists |

## Installing and removing

1. Choose **Install…** or **Remove…**, or press **Enter** on a selected package.
2. The store asks `kazeni-store-action plan` for the exact transaction. A dialog lists every package that would be added or removed, with dependencies and the total size. Removal dialogs focus **Cancel** and offer a **recovery checkpoint**, which is selected by default.
3. Confirm. A Terminal window opens. `sudo` asks for your password. The helper repeats every check as root, then pacman shows its own list and asks you to confirm again. Nothing changes until you accept in Terminal.
4. Close Terminal when pacman finishes. The store reloads package state. Other changes stay disabled while a transaction window is open.

## Guardrails

- **No partial upgrades.** The store never runs `pacman -Sy`. It installs from the lists that the last full upgrade fetched. If those lists contain pending upgrades, installation is refused until you run **Install updates**. Arch [does not support partial upgrades](https://wiki.archlinux.org/title/System_maintenance#Partial_upgrades_are_unsupported). Lists older than 14 days are flagged on the Updates page. After an update that did not finish, installation is refused until the updater has finished it.
- **The tested set.** With a [package source](package-source.md#the-tested-set), apps come from the same day of Arch as the rest of the system. Their versions can be some weeks old, and an app that Arch added later is not there yet. The Updates page names the day.
- **Official packages only.** Every requested package and dependency must come from core or extra. Groups, virtual names, the AUR and third-party repositories are refused. As root, the helper checks that pacman requires trusted signatures for both repositories.
- **Protected system packages.** The helper refuses to remove the kernel, firmware, bootloader and storage tools, sudo, pacman, the network, Hyprland, Quickshell, the greeter, PipeWire, Python and PySide6, `kazeni` or any `kazeni-*` package. These checks also cover indirect removals and declared conflicts during installation.
- **Bounded input.** Package names must be valid Arch names. A transaction is limited to 32 packages, enough for every app that the first start offers. Search accepts letters, numbers and `. _ + - @`. These are escaped before pacman sees them.
- **One transaction at a time.** The helper shares the Kazeni updater's lock. Pacman holds its own database lock.
- **Checked afterwards.** The updater runs pacman for the Store too, so an interrupted installation is [noticed and repaired](recovery.md#if-an-update-is-interrupted) in the same way. Until then the Store installs nothing. It reports success only if the app is really there, or really gone.
- **No hidden questions.** If pacman refuses its package lists, for example because [its keyring was made again](recovery.md#after-the-keyring-of-pacman-was-made-again), the Store names the command that repairs it. It does not wait for an answer to a question that you cannot see.
- **Only in the main system.** The Store refuses to change packages after you booted a [recovery entry](recovery.md#boot-the-previous-system).

You can also plan or request changes from a terminal.

```sh
kazeni-store-action plan install mpv          # JSON preview, no changes, no root
sudo kazeni-store-action install mpv
sudo kazeni-store-action remove --checkpoint mpv
```

Checkpoints use the [recovery mechanism](recovery.md). They need the main Btrfs root and free space on `/boot`.

## Limitations

- The catalogue is static, written by hand and English only. It has no ratings or reviews. Icons and screenshots appear only for packages whose artwork is installed under `/usr/share/kazeni/store`.
- Search and package facts reflect the lists on disk. To see newer software, run **Install updates** first.
- Individual package actions handle one package at a time. Development presets can install several at once. The helper accepts up to 32 packages from the command line and from [Add your apps](session.md#first-start).
- Conflict checks cover only declared conflicts with protected packages. Pacman still prompts for any other conflicts and replacements, and it defaults to **No**.
- Checks are repeated as root immediately before pacman runs. Pacman's final prompt is the authoritative list of changes.
- Future work includes guest installs through the store, Flatpak, isolated AUR builds, models, agents, MCP servers, themes and signed Kazeni extensions. These follow the [store direction](distribution.md#store-and-extensions) and are not implemented.
