# Licensing and redistribution

[Documentation](README.md) · [Windows runner](windows.md) · [Distribution](distribution.md)

This page lists what a Kazeni release contains, what you must get yourself, and which terms apply. It is not legal advice.

## What Kazeni ships

| Part | In the source | In the ISO |
| --- | --- | --- |
| Kazeni's own code | Yes | Yes, in the packages `kazeni`, `kazeni-desktop` and `kazeni-live` |
| Arch Linux packages | No, only their names | Yes, unmodified |
| Quickshell | Build recipe only | Yes, rebuilt from its source |
| [Hyprland portal](../packaging/portal/PKGBUILD) | Build recipe and window sharing patch | Kazeni rebuild alongside the Arch package |
| Fonts and Kazeni's artwork | Yes | Yes |
| Device firmware | No | Arch firmware packages and Adaptec firmware in `kazeni-desktop` |
| AI models | No | No. `scripts/setup-model` downloads one to your computer if you run it |
| Windows, Visual Studio or virtio-win files | No | No |
| Tools that build a Windows image from your own media | Yes | Yes, since 0.49.0 |

The ISO contains a few EFI programs, such as the Linux kernel and systemd-boot. They use the same file format as Windows programs but are not from Windows. It also contains six small Windows launchers from the open-source distlib project. They are part of pip, which Arch ships inside its Python package. Kazeni does not use them.

### Adaptec SAS firmware

The [build script](../packaging/prepare-aic94xx-firmware) checks the archived Adaptec distribution and [licence](https://aur.archlinux.org/cgit/aur.git/plain/LICENSE.aic94xx?h=aic94xx-firmware) against the SHA-256 digests in the [Arch user recipe](https://aur.archlinux.org/cgit/aur.git/plain/PKGBUILD?h=aic94xx-firmware) for version 30-10. It checks the extracted `aic94xx-seq.fw` separately. Sections 1 and 2 allow redistribution in unmodified object form with the copyright notice. The desktop package includes the licence and notice in `/usr/share/licenses/kazeni-desktop/` and the vendor's PDF in `/usr/share/doc/kazeni-desktop/aic94xx/`.

If the Adaptec archive download fails, the script verifies the SHA-256 of the CentOS 7.9 source RPM and extracts only its copy of `aic94xx-seq-30-1.tar.gz`. That copy must match the same SHA-256 as the primary archive. [CentOS Vault source RPM](https://vault.centos.org/7.9.2009/os/Source/SPackages/aic94xx-firmware-30-6.el7.src.rpm)

### Western Digital SCSI firmware

The [WD719x driver documentation](https://docs.kernel.org/6.7/scsi/wd719x.html) describes extracting two files from a Windows driver. We have not established redistribution rights for those files. They are excluded from standard builds. The [private build option](live.md#build-with-local-firmware) also supports Renesas controllers.

### Renesas USB firmware

Standard builds leave out `renesas_usb_fw.mem`. On 28 December 2026 we checked the [upd72020x-fw recipe](https://aur.archlinux.org/cgit/aur.git/plain/PKGBUILD?h=upd72020x-fw) (1.1.0-3) and verified its [source archive](https://forgejo.glektarssza.com/glektarssza/aur-upd72020x-fw/releases/download/v1.0.0-3/uPD72020x-Firmware-1.0.0.tar.gz) against the recipe's SHA-512 digest. Section 2.5 of the enclosed `License.rtf` prohibits distributing the software to third parties. Reconsider bundling only if redistribution permission is established. The [hardware report](hardware.md#pci-driver-firmware) can still flag an affected controller.

## What you must get yourself

| For | You need | Source |
| --- | --- | --- |
| Windows CI jobs | Windows Server media and the right to use it | [Microsoft's evaluation page](https://www.microsoft.com/en-us/evalcenter/download-windows-server-2022), or your own licensed media |
| Windows CI jobs | The virtio-win driver ISO | [virtio-win project](https://github.com/virtio-win/virtio-win-pkg-scripts) |
| C++ and Rust jobs on Windows | The right to use Visual Studio Build Tools | [Microsoft's terms](https://visualstudio.microsoft.com/license-terms/) |

`kazeni ci images setup` [guides you through these steps](windows.md#build-an-image-with-the-guided-setup). It never downloads Windows. It starts only after you accept the terms yourself.

### Windows evaluation

Microsoft's download page says: "This evaluation edition expires in 180 days." Kazeni reads the expiry from the image and refuses new jobs after it. Microsoft documents how to [convert an evaluation to a licensed edition](https://learn.microsoft.com/en-us/windows-server/get-started/upgrade-conversion-options). Kazeni has not tested a converted image.

The download page does not print the licence terms. An installed evaluation keeps a licence notice in `C:\Windows\System32\license.rtf`, read on 23 December 2026. It says that you must accept the full terms at [aka.ms/useterms](https://aka.ms/useterms). Kazeni's unattended setup does not show this notice.

**Not confirmed:** the notice does not mention evaluation, and it is unclear which entry on Microsoft's terms page covers this edition. A [forum answer on Microsoft's site](https://learn.microsoft.com/en-us/answers/a/1950946) says that the evaluation is meant for evaluation only and is not licensed for production. It is not licence text. Whether regular CI for a project counts as evaluation is a question for you and Microsoft.

### Visual Studio Build Tools

The [terms for the 2026 Build Tools](https://visualstudio.microsoft.com/license-terms/vs2026-ga-diagnostic-buildtools/), last updated on 1 October 2025, were read on 23 December 2026. In short:

- "Use of the software requires a valid license to one of the Visual Studio Products." These are Community, Professional and Enterprise.
- Without such a licence, you may still use the tools to compile third-party C++ components under an open-source licence that your own application reasonably needs. You may not use them to develop those components, apart from minor changes needed to compile them. Microsoft [explained this exception in 2022](https://devblogs.microsoft.com/cppblog/updates-to-visual-studio-build-tools-license-for-c-and-cpp-open-source-projects/).
- Build devices, including virtual machines, must be your own, hosted for you on Azure, or run only for you by a provider that the terms allow. A rented server from another provider may not qualify.
- You may not "share, publish, rent, lease, or otherwise distribute the software".

Only you can tell whether your use is covered. Kazeni installs these tools only for `cpp` or `all`, and asks for a separate acceptance.

## What your Windows image contains

An image that you build contains a complete Windows installation, the virtio serial driver, the QEMU guest agent and the tools you selected. Its evaluation is activated for your installation.

Do not share or publish the image, copies of it, or a disk or backup that includes it. It holds Microsoft software. The Build Tools terms forbid distribution, and nothing found for the Windows evaluation permits it. Each other tool has its own licence. This also applies to the `tools` folder beside the image, which holds the downloaded installers. Kazeni does not upload the image, and does not copy it to other workers. Give another person these instructions instead, so that they build their own.

## Check a release

```sh
make release-check
```

This checks the working tree, every version of every file in the Git history, and the ISO named in the Makefile. It also fails if the ISO is not smaller than 2 GiB, the limit of GitHub for one file. It takes about 40 seconds, starts nothing in the ISO and needs no root access. It fails if it finds a disk or disc image, a Windows installer, program, library or driver, or a virtio-win or Visual Studio file. It also fails for a private key in text form, a public key with `TEST ONLY` in its name, a Windows answer file with a password, and 7z or RAR archives, which it cannot open. It looks for keys and passwords in the first 64 KiB of a file, and not for other secrets, such as tokens. Files are recognised by their contents as well as their names, also inside archives and the boot files. An archive inside another archive is judged by its name and type only.

[release-allowlist.json](../scripts/release-allowlist.json) lists each accepted file by package and exact path, with a reason. An entry applies only if that Arch package owns the file and the file matches the package's checksum.

| Command | Checks |
| --- | --- |
| `python3 scripts/release-check.py` | Source and history only |
| `python3 scripts/release-check.py --iso IMAGE.iso` | Source, history and an ISO |
| `python3 scripts/release-check.py --all-refs` | The history of every branch and tag in the clone |
| `--allow-test-key`, with any of these | The same, but it accepts the public key of a [package source for tests](package-source.md#build-an-image-that-has-a-source) |

It exits with 0 if nothing was found, 1 if something was found and 2 if the check could not finish. A shallow clone or a damaged ISO counts as unfinished.

On 25 December 2026 the source, its history and the 0.52.0 ISO passed. On 27 December 2026 the 0.53.0 and 0.54.0 images passed too. The 0.55.0 rebuild and 0.55.1 image passed on 28 December 2026.

### Licence inventory

`--inventory DIRECTORY` also writes `licences.json` and `licences.md`. They list every package in the ISO with its version, licence, website and origin, taken from the package database in the image. `make release-check` writes them to `out/licences`. For 0.52.0 they contain 587 packages: 583 from Arch, of which two are bundled for offline use and not installed, and four built by Kazeni. The 0.53.0 ISO contains 627 packages: 623 from Arch, again with two bundled and not installed, and four built by Kazeni. The 0.54.0 image has 655 packages. Of the 651 from Arch, two are bundled for offline use. Kazeni builds the other four.

| Mark | Packages in 0.52.0 | In 0.53.0 | In 0.54.0 | Examples |
| --- | --- | --- | --- | --- |
| Own licence text (`custom` or `LicenseRef`) | 73 | 74 | 75 | `libfdk-aac` (Fraunhofer), `sudo`, `krb5` |
| Commercial or limited terms named | 8 | 8 | 8 | Qt packages. They name the commercial licence next to GPL and LGPL |
| No licence stated | 2 | 2 | 2 | `iana-etc` and `licenses`, which state "none" |
| Older or unspecific licence names | 35 | 36 | 37 | `base` ("GPL"), `libogg` ("BSD") |
| Device firmware | 12 | 12 | 12 | The `linux-firmware` packages. Their `WHENCE` file lists the terms for each file |
| Copyleft | 308 | 331 | 350 | `linux`, `bash`, `systemd`, `qemu`, `ffmpeg` |

The [first 0.55.1 image](image-history.md#0551-development-image-28-december-2026) predates the portal rebuild. Its inventory lists 656 packages. Adding `linux-firmware-qlogic` brings the number of firmware packages to 13 and packages with their own licence text to 76. The other four counts are unchanged from 0.54.0.

The inventory links each Arch package to its build recipe for that version. The recipe names the upstream source. The links are generated from Arch's naming rules, and nothing checks that they work.

## Licence of Kazeni OS

Copyright © 2026 Grumpy Heron Studio.

- **Code and documentation** are under [GPL-3.0-or-later](../LICENSE). If you distribute a changed version, you must offer its source under the same licence. Running a changed version as an online service does not require that.
- **The Manrope font** is under the [SIL Open Font License](../design/assets/Manrope-OFL.txt).
- **The fox and the wallpapers** were made with an image generator. [The prompts are published](../design/artwork.md). To the extent that rights exist in them, they are under the same licence as the code.
- Each version in a [package source](package-source.md) has its complete source code beside it, and the upstream source of the Quickshell package.
- **PySide6**, which Kazeni uses but does not include in its source, is available under LGPL-3.0 and GPL-3.0.

## Names

Kazeni OS is an independent project based on Arch Linux. It is not affiliated with or endorsed by Arch Linux, Microsoft or any other project named in this documentation, and has no connection to the Kazeni data service at kazeni.eu. All trademarks belong to their owners.

The system names itself Kazeni OS, with `ID=kazeni` and `ID_LIKE=arch` in `/etc/os-release`. It says "based on Arch Linux" and does not use the Arch Linux logo, following [Arch's trademark policy](https://terms.archlinux.org/docs/trademark-policy/).

## If you publish an ISO

The project publishes source code and build scripts. It does not offer an ISO for download. If you publish one that you built, you distribute every package in it, and their terms apply to you:

- **Offer the source of copyleft packages.** Links to Arch may stop working when packages are updated. Archive the matching sources for each release and offer them beside the ISO.
- **Check firmware and codecs.** The device firmware packages have their own terms. Codecs such as `x264`, `x265` and `libfdk-aac` can raise patent questions, depending on where you publish.

### The apps in the ISO

Since 0.53 the ISO contains basic apps and fonts. These notes say what their packages state. They are not legal advice.

- **Chromium** is under BSD-3-Clause, and it contains many other projects with their own licences. Arch lists them in `/usr/share/licenses/chromium`, and Chromium shows them at `chrome://credits`. Arch builds Chromium from source with support for H.264 and AAC through FFmpeg. "Chromium" and its logo are names of their owner. Kazeni changes nothing in the package and adds no settings that send anything anywhere.
- **Codecs.** FFmpeg was in the ISO before. New is `openh264`, built by Arch from Cisco's source. Cisco says on [openh264.org](https://www.openh264.org/) that it pays the patent licence fees for H.264 only for the binaries that Cisco itself distributes. The ISO contains Arch's build, not Cisco's binary. mpv plays through FFmpeg too. As above, codecs can raise patent questions, depending on where you publish.
- **Fonts.** `noto-fonts`, `noto-fonts-cjk`, `noto-fonts-emoji` and `ttf-liberation` are under the SIL Open Font License 1.1. It allows bundling the fonts with software and passing them on. It does not allow selling the fonts by themselves. The `-no-RFN` variant of Noto has no reserved font name.
- **Copyleft apps.** mpv, Papers, Xournal++, Text Editor, Calculator and File Roller are under the GPL. Their source must be offered with the ISO like that of the other copyleft packages.

The apps of [Add your apps](session.md#first-start) are not in the ISO. Each computer downloads them from the Arch mirrors when its user chooses them, so whoever publishes the ISO does not pass them on. Obsidian is among them. Its package names its own licence, `LicenseRef-Obsidian`, and it is not open source. The page says so and does not tick it.
