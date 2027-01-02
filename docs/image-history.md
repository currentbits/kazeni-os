# Image history

[Documentation](README.md) · [Install](install.md) · [Changelog](../CHANGELOG.md)

Each entry records one development image of Kazeni OS: its checksum, what was tried with it and what was not. The images were not offered for download, so the checksums are a record and not something you can compare your own build with. A later build contains newer Arch packages. Build your own image with the [live image guide](live.md).

**Devices without checked firmware.** Every build from 0.26 to 0.55.0 reported possible missing firmware for aic94xx, bfa, qed, qla1280, qla2xxx, wd719x and xhci_pci_renesas. These are drivers for storage, network and USB controllers. They have not been tested on physical hardware.

Some entries end with test commands. They describe the versions of that time. Use the current guides instead.

## 0.62.0 development image, 2 January 2027

We built the x86-64 image from `933c8a6` with the Arch archive of 10 December 2026. Its 2,139,197,440 bytes have SHA-256 `a883ebd6cf6cbf9ef06a2d1cc4473cefd9fabcf71fd0984c634827041cb9dbea`. We verified the test signatures, checksums, signed package source and 658-package [manifest](../iso/manifest.x86_64). All 774 entries across the four shared packages matched the staged payloads. We checked 49 live package entries separately. The release scanner reported no problems in the source, Git history or 102,861 image files. The licence inventory still has two missing declarations.

The Adaptec download was rate limited. The builder verified the fallback archive, licence and firmware. The optional wd719x and Renesas files were absent. Glycin reported that Bubblewrap was unavailable in the build container. The QEMU live desktop booted via UEFI and passed the launcher, theme and tiling checks. The desktop portal logged startup warnings. No physical hardware was tested.

On an encrypted 0.61 installation, declining the signed update preserved the system state. Installing it and rebooting brought up 0.62. The old widget stopped reporting counts. Installing the new example required fresh consent and revoking access stopped the feed. A checkpoint boot restored the original 0.61 package set and preserved a newer document, locale and keyboard settings.

A fresh encrypted installation also booted and created a recovery checkpoint. In two [deliberate overruns](desktop-pressure.md#062-overrun), only the oversized worker was killed. One run recorded a 3.12-second launcher delay. We transferred a desktop profile to a second account, rebooted and verified undo. The signed queue widget reported one running job and one queued job, rejected the clipboard permission request, rolled back and stopped after revocation. Both jobs completed. Mission Control passed a live session.

[Ten consecutive coding desktops and three paired trials](reliability.md#062-desktop-trials) passed on retry under a 16 GiB limit. The first paired trial missed the typing target and timed out waiting for a queued report. The first launcher opening took 7.33 seconds on that attempt and 2.92 seconds on the next, before the coding and Linux CI jobs started.

The first disk space check for the Windows workflow timed out before either VM started. On retry, Windows Server 2022 streamed a live log, built and ran a C# program and exported the executable. The dependent Linux job ran in a clean checkout. Both guests shut down and the host checkout stayed unchanged.

The [compute pool trial](pool-trial.md) used the same controller code with the test harness from `286324b`. Two peer identities on one Linux host used pinned TLS, a Python client, real VMs and scripted inference. After a lost reply and a submitting process exit, the worker recorded one claim and one VM boot. We verified the returned patch, cancellation and cleanup after a 300-second lease expired. An incompatible worker, a mismatched commit, a revoked grant and an expired queue entry produced no VM starts. With the worker paused, a queued task started locally after a slot became available. Both checkouts and indexes stayed clean. The [trial report](pool-trial-0.62.json) records the expected failed task for lease expiry. A T3 Code trial on independent Linux machines remains open.

## 0.61.0 development image, 1 January 2027

We built the x86-64 image from `2841398` with the Arch archive of 10 December 2026. Its 2,139,193,344 bytes have SHA-256 `a8b0945fe01328c47c69ffbf69d029d8f845b9ba895f7ca472abbe9871dbf8ed`. The image and package source used private test keys. We verified the signed checksum list, both file hashes, the 658-package [manifest](../iso/manifest.x86_64) and the staged repository inventory. The release check covered the source, Git history and 102,860 files on the image. The licence inventory still lists iana-etc and licenses without licence declarations.

Fakeroot reported payload errors during the build. We compared 773 entries in the four shared packages with the signed repository and 49 live package entries with the packaging rules and offline inputs. All matched, including contents, link targets, file types, ownership and permission bits. The comparisons exclude package metadata and signatures.

The Adaptec download returned HTTP 429. The builder checked the archive, licence and firmware hashes from the fallback source RPM. The optional wd719x and Renesas files were absent. Glycin reported that Bubblewrap was unavailable in the build container.

The live image booted under UEFI in QEMU. We captured the desktop, launcher, theme and tiling changes. The session logged startup warnings about UPower, portal registration and the UDisks2 volume monitor. We have no physical hardware results.

We also tested the signed update on an encrypted 0.60.0 installation. Declining left the system unchanged. Accepting installed 0.61.0 and made a complete checkpoint. After reboot we checked the kernel files and new desktop helpers, edited a document and booted the checkpoint. The original 0.60.0 package set returned. The latest document, locale and console keyboard settings survived.

A fresh encrypted installation booted Linux 7.3.7-arch1-1, connected over wired networking and created a complete recovery checkpoint. During the [deliberate overrun](desktop-pressure.md#061-overrun), the kernel stopped the oversized worker and the desktop remained usable.

Windows Server 2022 built and ran a C# program, streamed its log and exported the executable. The dependent Linux job ran in a clean checkout. Both guests shut down and the host checkout stayed unchanged.

Mission Control completed a live session. In the [compute pool](compute-pool.md) rehearsal, two registered peers on one host used real coding VMs and scripted inference. After an acceptance reply was dropped, replaying the request produced a single worker claim and one VM boot. We checked the patch and cleanup, cancelled a second worker task and confirmed local execution after a slot became available. Both checkouts and indexes stayed clean. The separate Linux host and T3 Code trial remains open.

On the rebuilt image, [transferring a profile between two accounts](reliability.md#transfer-between-two-accounts) preserved the option to undo after reboot. We also verified [ten isolated coding desktops and three paired trials](reliability.md#061-desktop-trials) under a 16 GiB limit on 2 January.

The earlier trial image from `818feea` had SHA-256 `171a51554ad04b6eb7d1ee93a68089f7829a0418a66b38f8cb519a1b04405a05`. Signing in again restored the imported appearance but hid the undo point. The saved file still contained both layouts. The rebuilt shell reads the nested bar lists from the JSON file before validating undo history. On the earlier image, one ten-desktop trial stopped at the third desktop after a long wait for CPU capacity. A full repeat passed.

## 0.60.0 development image, 1 January 2027

We built the x86-64 image from `81c5469` with the Arch archive of 10 December 2026. Its 2,139,148,288 bytes have SHA-256 `9f7a4776e7992b73cabec044e047ebef4fa5c1e6774f4b09075922b9e61764c5`. The image and package source used private test keys. We verified the signed checksum list, both file hashes, the 658-package [manifest](../iso/manifest.x86_64) and the staged repository inventory. The release check covered the source, Git history and 102,846 files on the image. The licence inventory still lists iana-etc and licenses without licence declarations.

Fakeroot reported a payload error during both the portal and live builds. All 758 entries in the four shared packages matched the signed repository. We also compared all 49 live package entries with the source files, packaging rules and offline build inputs. The comparisons covered paths, file contents, types, link targets, ownership and permission bits, excluding package metadata and signatures.

The Adaptec download returned HTTP 429. The builder verified the archive, licence and firmware hashes from the fallback source RPM. The optional wd719x and Renesas files were absent. Glycin reported that Bubblewrap was unavailable in the build container.

The live image booted under UEFI and we captured the desktop, launcher, theme and tiling changes. The thumbnail service again logged a UDisks2 volume monitor warning. A fresh encrypted installation booted Linux 7.3.7-arch1-1, connected over wired networking and created a complete checkpoint. The [worker overrun trial](desktop-pressure.md#060-overrun) confirmed that an oversized job could be killed while the desktop survived.

We repeated the [compute pool rehearsal](compute-pool.md) with the 0.60.0 image after an initial pass with the 0.59.0 image. Two registered peers on one host used TLS, real coding VMs and scripted inference. We dropped the acceptance reply and reopened the controller. Replaying the same request produced one worker claim, one worker VM boot and no controller launch. The patch passed its check in a separate clone. A second worker task was cancelled and cleaned up. After freeing a local slot we saw one local boot and a verified patch. Both checkouts and indexes remained clean.

A separate MCP test closed the client while a request waited on CPU pressure. The deadline expired without a launch and the stored prompt was removed. These tests did not use a real model provider, two independent machines or a signed-in T3 Code client. We did not test physical hardware.

On a fresh encrypted 0.59.0 installation, declining the signed update left the package state, lists, source settings and checkpoint count unchanged. Accepting installed 0.60.0 and made one complete checkpoint. After reboot, we checked the kernel files and compute pool module, changed a document and booted the checkpoint. The original 0.59.0 package set returned. The latest document, locale and console keyboard settings survived.

Manual dispatch skipped a paused worker, preserved a local draft and passed export, cleanup and revocation checks. The remote fleet answered an owner question and passed a verified patch to a second VM. Local Mission Control returned a reviewable patch without changing the host checkout. Windows Server 2022 and Linux completed one CI workflow. [Ten consecutive desktops and three paired load trials](reliability.md#060-desktop-trials--1-january-2027) passed.

## 0.59.0 development image, 1 January 2027

### Rebuilt candidate

The rebuilt x86-64 image came from `664f05a`. Its 2,139,123,712 bytes have SHA-256 `bc29df90514b978969da578c78720cb61a11c0e23700f80cb0a8a37de1e41376`. Both images have the same package names and versions. Use the ISO digest to distinguish them. We verified the signature, both checksums, the package manifest, the private staging inventory and the source, history and image checks. The licence inventory still flags iana-etc and licenses as missing licence declarations. The image and package source are private trial builds.

The first candidate tried to inherit a systemd user slice from the login session. That produced an invalid slice name and stopped compute children from launching there. The rebuild inherits only a real slice below the user manager. We tested the change on an overlay of the first installation before rebuilding. The separate job limits took effect, and a deliberately undersized memory threshold slowed allocation enough to time out that trial.

The portal build reported a fakeroot error during packaging. We compared the four shared packages with the independent signed build. All 751 payload entries matched, including contents, link targets, types, ownership and permission bits. Package metadata and signatures were excluded from that comparison.

The rebuilt live image booted under UEFI. A fresh encrypted installation unlocked and booted independently. The [hardware report](hardware.md#0590-virtual-hardware) records the kernel, network, checkpoint and installed desktop settings.

We stopped QEMU during a pacman post-install script on a disposable encrypted disk. We booted the checkpoint and made it permanent in Settings. After restart the system marker had its earlier value and the document still held the latest changes. Settings identified the incomplete previous system and withheld Undo.

On a healthy copy, Settings restored the checkpoint and offered Undo after restart. We chose Undo and restarted again. The newer system marker returned and the latest document survived both changes. The first attempts at these two tests on the earlier candidate stopped when the test helper could not identify the encrypted disk's parent. We corrected the helper and repeated both tests on the rebuild.

Mission Control returned a reviewable patch without changing the owner's uncommitted file. Windows Server 2022 and Linux completed a CI workflow. [Ten consecutive desktops and three paired trials](reliability.md#candidate-trials--1-january-2027) passed. Under load every keystroke appeared, typing p95 stayed below 150 ms in all three runs and queued work resumed automatically. The [separate memory overrun](desktop-pressure.md#overrunning-one-worker) killed the oversized worker while the desktop survived.

### First candidate

The first x86-64 candidate came from `5be6b10` and the Arch archive of 10 December 2026. Its 2,139,123,712 bytes have SHA-256 `6e76209be7c5ac420354fd5b20b86573f8eba3ee5163e06c527202b4032eb0c0`. We verified the signed checksum list and both file hashes. The 658-package [manifest](../iso/manifest.x86_64) changes the versions of the three Kazeni packages and adds power-profiles-daemon 0.30-1. The source, history and image checks passed, including 102,839 files on the image. The signing identities were disposable test keys.

The Adaptec download returned HTTP 429. The builder used the fallback source RPM and verified the archive, licence and firmware hashes. The optional wd719x and Renesas files were absent. During the build, Glycin reported that Bubblewrap was unavailable in the container. This warning concerns image creation. The build used the pinned dependencies and copied to RAM without pv.

The matching private test repository passed signature and inventory checks, including source archives. Staging refused a wrong key, a repeated release, an incomplete upload and a corrupted source archive. A later test release revoked the previous signing subkey. Replaying the old release then failed. We also rehearsed missed key rotation with `scripts/rehearse-release-key.py`. No package source was published.

The live UEFI boot trial captured the desktop, launcher, applications and tiling changes. Live mode left the installed-system pressure settings off. A fresh encrypted installation completed in QEMU. The [hardware report](hardware.md#0590-virtual-hardware) covers power, displays and the Windows layout preview.

On a separate fresh encrypted 0.58.0 installation, an unavailable source left all package versions, lists and server settings unchanged, with zero checkpoints. The signed update to 0.59.0 created one checkpoint. After reboot, declining a test-only urgent update left those same checks unchanged with one checkpoint. Accepting it installed 0.59.1-1 with the 11 December Arch set, including Linux 7.3.8.arch1-1. Pacman learned the old signing key's revocation. After restart the package comparison passed, no further updates were offered and both checkpoints were present. Every original package name was still installed.

Booting the 0.59.0 checkpoint recovered the original 0.59 package set. On independent overlays of the upgraded disk we made that checkpoint permanent in Settings and restored the pre-upgrade 0.58.0 checkpoint using the manual steps. Both restarted on the main root with the expected version, the latest document and matching language and console keyboard settings. Early attempts stopped before the restore because the test connection closed. We repeated them with a working report channel.

On the encrypted installation, the running kernel matched the boot files, wired networking connected and the updater made a complete checkpoint. The desktop opened and closed five Files windows, recorded a window, shared a window through Chromium, locked, suspended, resumed to the lock screen and unlocked. No crash, kernel memory kill or failed system service was reported in that session. The live desktop skipped the installed-only pressure settings.

We interrupted restore and undo on separate overlays after the first root rename. Each time the default boot entry reached the recovery system, the interrupted action resumed, and the expected main system and latest document survived restart. These were controlled QEMU stops after a sync, not physical power cuts.

We separately reduced free space below 256 MiB on the EFI partition and below 2 GiB on the system volume. Each restore refused to start, kept the checkpoint intact and left no pending operation. Both retries succeeded after we removed the temporary files.

Removal refused the newest checkpoint and a selection that had changed since review. We stopped QEMU immediately after the older checkpoint's boot menu entry disappeared. After reboot, retrying removal reclaimed 37,384,192 bytes on the EFI partition. The surviving checkpoint booted with the latest document.

All 38 container trials passed together after the tests were updated for the new confirmation point. These used real pacman with small fixture packages. The suite covered interrupted transactions, refusal of conflicting Store changes, repair, an interrupted repair, corrupt sources, signing-key changes and a declined downgrade followed by an interrupted downgrade and repair.

## 0.58.0 development image, 31 December 2026

The x86-64 image and signed test packages came from `da441d1`. The image is 2,139,041,792 bytes. Its SHA-256 is `64b323728fe9d9b725dd6b4985698da13d29b4e40052d6b88dba69a80a89d5f9`. Both checksums, the test signature, the [657-package manifest](../iso/manifest.x86_64) and the release checks passed. The Adaptec archive returned HTTP 429. The builder verified the fallback archive, firmware and licence.

The first UEFI boot test reached the desktop but repeated a letter while typing a path in the terminal. The unchanged rerun passed, as did the live Mission Control trial. On a fresh encrypted installation, Files opened five times and the window recorder saved H.264 video. Chromium shared one window through three sizes and ended the stream when the window closed. The guest resumed from suspend to the lock screen and unlocked successfully. We found no failed services, core dumps or kernel reports of low-memory kills.

On that installation, the screenshot editor copied a full 1920 × 1080 PNG on the 200% display alongside a 100% display. We exported 2.000 to 9.078 seconds of the covered-window demo. FFmpeg decoded H.264 video and AAC audio. The original file kept its checksum.

We blocked guest network output except for loopback and the test controller. Push-to-talk produced a draft from synthetic speech. Direct insertion left a browser password field and a terminal untouched. Manual paste put 40 characters into the browser message field and none into its password field. Start and stop dictation produced another draft that we confirmed in Text Editor. Removing the virtual microphone produced a warning.

An encrypted 0.57.0 installation in QEMU accepted the signed 0.58.0 update. All 656 compared packages matched. Files opened with the custom shortcut, the Orbit theme and keyboard settings survived, and the Agents panel and drop-down console opened. We booted the recovery entry, made it permanent and restarted. The original package list returned, the test system change disappeared and a document kept the line written after the upgrade. No services failed.

Before building the image we tested the desktop changes on an encrypted 0.57.0 guest. A scrolling screenshot copied through Wayland contained one header and lines 01 through 14 in order. A virtual microphone and the tiny.en model produced an editable draft. The model misheard some words. Text Editor received the draft only after confirmation. Locking stopped both the microphone process and dictation.

Ten consecutive [disposable desktops](reliability.md) passed under a 16 GiB memory limit with temporary swap on the host. Each returned an applicable patch. The agent screenshot tool still worked. Owner screenshot review, recording controls, video editing and dictation refused direct requests in each guest. The guests had no camera or microphone device, owner recordings directory or dictation socket. Median cleanup took 5.75 seconds and the slowest took 6.28 seconds.

The camera and disconnect tests used synthetic frames. Physical cameras, microphones, displays and hardware encoders remain untested.

## 0.57.0 development image, 31 December 2026

The x86-64 image and signed test packages came from `3dcfa57`. The image is 2,139,009,024 bytes. Its SHA-256 is `85f87aec57593eb6d70ba1f847e04fc467cbb72e28452a17bd0acaba3853f501`. Both checksums, the temporary signature, the 657-package manifest and the release checks passed. The only installed file that changed since the previous build was `OverviewWorkspaceTools.qml`. It releases keyboard focus when renaming ends.

UEFI boot, Mission Control and a fresh encrypted installation passed in QEMU. Files opened five times. The recorder saved H.264 video. Chromium followed a shared window through three sizes and stopped sharing when the window closed. The guest resumed from suspend to the lock screen and unlocked successfully.

We renamed workspace 4 to **studio**, switched between scrolling, floating and dwindle with windows open, then used the keyboard to put it before workspace 3. We moved a terminal to workspace 3 and back. Locking cleared both the text and the image from clipboard history. The notification test passed in a separate D-Bus session on the installed system.

Two virtual displays at 100% and 200% scale each had a bar and dock. We moved Mission Control to the second screen and brought the same drop-down console across and back. An unconfirmed mirror reverted after 15 seconds. We then confirmed mirroring and extending in System Settings. Each choice persisted past the deadline. Removing the second display moved its windows to the first. We connected and removed another virtual display successfully.

Ten consecutive [disposable desktops](reliability.md) passed under a 16 GiB memory limit with temporary swap on the host. Each returned an applicable patch and kept the owner’s clipboard history and dock unavailable. The slowest cleanup took 5.54 seconds.

The [encrypted upgrade and recovery trial](#0570-first-image-30-december-2026) used the first 0.57.0 packages. Testing on a physical computer, including external brightness control and touchpad gestures, remains open.

## 0.57.0 workspace order trial, 31 December 2026

The x86-64 image came from `375afdd`. Its size is 2,139,009,024 bytes and its SHA-256 is `b768fe0ba8db1245b488db846c07a460a8a594b507f34bdcc91a70bec55583ea`. Both checksums, the temporary signature, the [657-package manifest](../iso/manifest.x86_64) and the release checks passed. The only installed file that changed since the previous build was `OverviewModel.qml`.

The first boot check sampled a theme change before the wallpaper settled. The unchanged retry passed. Mission Control, a fresh encrypted installation and ten disposable desktops also passed. System Settings saved both mirroring and extending, and the settings persisted beyond the 15-second deadline. Workspace cards opened in numerical order, but the hidden name editor still handled some shortcuts. A separate notification check ran before quiet hours had loaded. We reproduced both failures and tested the corrections in the running guest before rebuilding.

## 0.57.0 desktop fixes, 31 December 2026

The rebuilt x86-64 image came from `d6fe2e4`. Its size is 2,139,009,024 bytes and its SHA-256 is `904762715b52f95a5a4a4c03fe51885013469fa11b2d2c189dae0ac7d36ece19`. The two checksums, test signature, 657-package manifest and release checks passed. We repeated the UEFI boot and Mission Control trials successfully.

Ten disposable desktops passed. On a fresh encrypted installation, Files, recording, window sharing and suspend passed. Saving a workspace name kept the overview open. Qt displayed unsorted cards in a different order from the bar. We reproduced the problem in Qt's JavaScript engine and fixed it in the next build. The display test stopped because it requested another preview before saving the previous one.

The [upgrade and recovery trial](#0570-first-image-30-december-2026) used the first 0.57.0 packages. We compared the installed files in both sets of signed packages. Only four Quickshell files changed, covering dock settings, notification focus, workspace renaming and label sizing.

## 0.57.0 first image, 30 December 2026

The x86-64 image and signed test packages came from commit `f3190cc`. The image is 2,139,009,024 bytes. Its SHA-256 is `840b7ef92958749b742b8e7a7acff584df7508cce25fa8ec1bf2a0d7a3773838`. Both checksums, the temporary build signature and the source, Git history and ISO release checks passed. The [657-package manifest](../iso/manifest.x86_64) adds `ddcutil` and `i2c-tools` and updates the three Kazeni packages. The primary Adaptec download returned HTTP 429 and the builder verified the fallback copy.

The UEFI image booted in QEMU. The smoke test exercised the launcher, theme changes, tiling, workspace switching, the overview and the command menu.

Mission Control verified all four client configurations against a running coding VM and a separate read-only CI server. We refused one package request and granted another, used keyboard input, edited and tested a file, and checked that the review patch applied while the host edit stayed intact.

Ten consecutive [disposable desktops](reliability.md) passed in a 16 GiB systemd scope. Each guest refused to open clipboard history, had no clipboard watcher or dock and returned an applicable patch. The slowest cleanup took 5.77 seconds. These trials used temporary swap on the shared host.

An encrypted 0.56.0 installation accepted the signed update. All 656 installed packages matched the test source. On the next sign-in, the named workspace reopened with its scrolling layout and saved order. The dock, Orbit theme, reduced motion and custom shortcuts persisted. Booting and restoring the checkpoint returned the original 0.56 package list and kept the document edited after the upgrade. The restored system had no failed services.

On virtual displays at 100% and 200% scale, each screen showed its own bar and dock. We moved Mission Control to the second screen and brought the same drop-down console across and back. Previewing a mirror moved the windows to the source display. The unconfirmed setting reverted after 15 seconds. We switched three open windows between scrolling, floating and dwindle. Text and an image disappeared from clipboard history after locking.

Files opened five times. The recorder saved an H.264 video. Chromium received a shared window at 370 × 250, 540 × 364 and 290 × 190. Closing the window ended the stream. With Hypridle running, the VM resumed to the lock screen and unlocked successfully.

No physical PC was available. External brightness control through DDC/CI, physical monitor connections and touchpad gestures still need hardware testing.

## 0.56.0 development image, 30 December 2026

The x86-64 image and signed test packages came from commit `c004e4c`. The image is 2,137,788,416 bytes. Its SHA-256 is `1902a8884f85272e13a4749163008f697aa7e513769693a4e18cd2beb18eaca3`. Both checksums, the temporary signature and the source, history and ISO release checks passed. The 655-package list differs from 0.55.1 only in the three Kazeni package versions. The Adaptec download returned HTTP 429 and the builder verified the fallback archive and firmware.

The UEFI smoke test in QEMU reached the desktop, opened applications, changed themes and exercised the overview and command menu. We also loaded the MCP server from the unpacked package in a separate project and read the index and all ten help topics. Codex CLI listed both exported servers offline. Claude Code identified both and requested approval. These checks used private trial directories and no signed-in model sessions.

On the new ISO, Mission Control checked the exports for all four clients against a running coding VM and a separate read-only CI server. The trial exercised keyboard input, package approval and refusal, a guest edit and test, patch review, and cleanup. The uncommitted host edit survived. The first attempt timed out in the memory queue. The successful retry used temporary host swap.

The cached Qwen bundle answered an offline request. A separate offline trial installed it into a private directory, verified the files, blocked removal while in use, reinstalled the pinned version and removed the test copy. The shared-model revocation tests used local identities and a test backend. Provider limit tests used simulated responses. Physical machines remain untested.

Ten consecutive agent desktops passed the isolation, input, screenshot, patch and cleanup checks. The local Qwen model created and checked a file in a disposable VM and returned a patch that applied cleanly. The installed project console opened and closed with **Super+Shift+A**.

An encrypted 0.55.1 installation accepted the signed 0.56.0 test update and kept the desktop preferences. Restoring the checkpoint brought back the original package list, preserved an edited document and left no failed services. On a fresh encrypted installation, Files opened five times, the recorder saved H.264 video and Chromium followed a shared window through three sizes. With Hypridle running, the guest resumed from suspend to the lock screen and accepted only the correct password.

## 0.55.1 combined image, 30 December 2026

The x86-64 ISO and the signed test package source came from `def5634`. The image is 2,137,726,976 bytes, 9.30 MiB below the 2 GiB limit. Its SHA-256 is `5cb97eb3fbd8d3481a948f582297003b70c4b8afbf31359ceb5069094e094cd3`. Both checksums, the temporary signature, the 655-package manifest, the release check and the UEFI desktop boot passed.

### Firmware in the combined image

The primary Adaptec download returned HTTP 429. Both builders used the [verified CentOS copy](licensing.md#adaptec-sas-firmware). The Adaptec file and the 14 QLogic and Brocade firmware files matched byte for byte between the live filesystem and the initramfs. All 976 kernel modules in the initramfs matched the 29 December image. The build identified the three [local firmware files](live.md#build-with-local-firmware) omitted for WD719x and Renesas controllers. No physical controllers were available to test.

### Installation and update in QEMU

A fresh encrypted installation booted with 2 GiB of RAM and no swap. We also upgraded a separate encrypted 0.54.0 installation from the signed test source. The Adaptec firmware and licence checksums matched on both systems. All 654 installed packages checked against the update matched. The custom theme and shortcuts survived. We booted the checkpoint and restored 0.54.0 with its original package list, the edited document and no failed services.

On the fresh installation, Chromium received frames at 370 × 250, 540 × 364 and 290 × 190. Closing the window ended the stream. The update test helper stops the idle service, so we restarted it with its installed configuration before suspending. The VirtIO display woke at 1280 × 800. The lock screen rejected the wrong password and accepted the right one. A USB drive attached during suspend stayed unmounted until opened. Its test file matched and safe removal succeeded.

All 160 launches in the [eight Files cases](#files-launch-tests) opened two folders within 3.153 seconds. The intentionally stalled decoder exited while Files remained open. D-Bus activation produced a fresh 128 × 128 thumbnail. The [eight-hour run](#eight-hours-on-the-encrypted-installation) was on the previous image. Comparing the four signed packages showed that the only new files were the Adaptec firmware, licence, notice and PDF. All previously installed files in those packages had identical contents.

## 0.55.1 stability trial, 29 December 2026

The x86-64 image and signed test package source came from `6373a77`. The ISO is 2,137,688,064 bytes, 9.34 MiB below the 2 GiB limit. Its SHA-256 is `fee755449285d330e6ec27167b1f41331da4a67ce82e59d97c960bd193d51282`. The temporary signature, checksums, 655-package manifest, embedded fallback pixels, release check and QEMU desktop boot passed. This build predates the Adaptec firmware and [private firmware option](live.md#build-with-local-firmware). It still reported possible missing firmware for aic94xx, wd719x and xhci_pci_renesas.

### Files launch tests

The original six-minute stall did not recur on demand. A deliberately blocked decoder reproduced the delay on both unguarded launches. We tested the [decoder fixes](#files-decoder-timeout-on-0551) on an encrypted installation with the rebuilt desktop package in a 2 GiB guest without swap. Chromium, Calculator and Text Editor stayed open.

With Kazeni icons we tried normal, slow, missing and stalled decoders, then normal decoders with 338–349 MiB and 261–268 MiB available. We repeated the missing and stalled cases with Adwaita. All 20 launches in each of the eight cases opened two folders and exited cleanly. The slowest took 3.197 seconds from launch to the second folder. We found no crashes or stranded helpers. D-Bus activation and a fresh thumbnail also passed.

### Eight hours on the encrypted installation

We installed the new image in a 2 GiB QEMU guest without swap. The VirtIO display woke at 1280 × 800. The lock screen rejected a wrong password and accepted the right one. A USB drive attached during suspend stayed unmounted until we opened it. We read the expected file and removed the drive safely. The first sharing attempt timed out during selection. After both prompts were answered, Chromium received three matching frames at each of 370 × 250, 540 × 364 and 290 × 190. Closing the window ended the stream.

We restarted the trial twice. The host ran out of memory during the first attempt and two guest services hit watchdog timeouts. For the retry we locked guest memory on demand and temporarily enabled 4 GiB of compressed swap on the host. One edit appeared in Text Editor but remained unsaved after the automated shortcut. We saved it, checked the file, separated typing from saving and restarted the full clock in the same session.

Over the next eight hours, all 160 launches of Files opened two folders within 2.205 seconds. GTK logged image warnings on 22 launches as memory ran low. No helper remained after exit. Chromium, Calculator, Text Editor and the desktop kept their original processes. All 40 new edits and 160 samples matched the expected files. Git verified the full history. The guest recorded no crashes, out-of-memory kills or failed services. We shut it down cleanly and removed the temporary host swap.

### Update from 0.54.0 and rollback

On a separate encrypted VM we updated from 0.54.0 using the signed test source. All 654 installed packages checked against the release matched. The kernel and boot files matched too. The Orbit theme, keyboard repeat rate, custom shortcuts and update preferences survived. We booted the checkpoint, verified that it refused further updates and restored 0.54.0. The original package list returned, the document edited after the update survived and no system services failed.

## 0.55.1 development image, 28 December 2026

The x86-64 image from `6c05f87` is 2,137,339,904 bytes with SHA-256 `530dad163f8375b8c2021ef136378d2ca29b55c5cb18b1eef5df4a79e4396157`. The checksums, temporary development signature, package manifest at that commit, release check and QEMU desktop boot test passed. The [current manifest](../iso/manifest.x86_64) also includes the portal package tested below. The desktop opened the launcher, applications and overview and switched workspaces. The thumbnail service still logged a warning about the UDisks2 volume monitor, as in 0.55.0.

The four QLogic and Brocade drivers declare 14 firmware files. We read the driver metadata and found all 14 in both the initramfs and the live filesystem. We also compared the hardware check, Settings, recorder and window capture helper in the image with their source files. The remaining warnings concern `aic94xx`, `wd719x` and [Renesas USB](licensing.md#renesas-usb-firmware). The [physical trials](roadmap.md#0551--hardware-and-stability) remain open.

### Upgrade and recovery in QEMU

We installed 0.54.0 on a fresh encrypted disk, customised it and updated it from a [signed test source](package-source.md#try-the-whole-path) built from `4665fe7`. After a restart both Kazeni packages were at 0.55.1-1. All 653 packages compared against the release matched. The kernel matched the installed version and the initramfs matched the kernel. The desktop included `linux-firmware-qlogic` 20261124-1. Both Hardware diagnostics and the qualification report found no matching controller on this virtual machine.

- Super+T still opened Files despite the new drop-down terminal default. Notifications stayed on Super+Alt+N. The keyboard repeat rate stayed at 40, automatic update checks stayed off and the desktop kept Orbit, reduced motion and a hidden Kitsu.
- We wrote a new system file and appended a line to a home document, then booted the checkpoint with the recovery key. The new system file was gone and both lines of the document remained. The updater refused to change the recovery system.
- We followed the [restore instructions](recovery.md#make-a-recovery-system-the-main-one) and booted the main system again. The installed package list matched the original 0.54.0 list, the document and preferences survived, the boot files matched and no system services had failed.

### USB after suspend in QEMU

On a disposable copy of the upgraded installation we started a mount monitor, suspended to RAM and attached a 64 MiB ext4 USB drive to the virtual xHCI controller. QEMU reported the machine suspended both before and after the plug. We woke it separately. Linux reported one successful suspend and zero failures.

With standard VGA we saw the lock screen and unlocked it. The drive appeared in `kazeni-drives list` with no mount point. The monitor recorded no mount until we ran the **Open** action with `kazeni-drives open`. Files opened and the known text file matched. The **Remove safely** action unmounted the drive. The monitor recorded exactly one mount and one unmount.

With VirtIO VGA the virtual screen stayed blank after wake on two attempts. In the second attempt the guest reported a running lock screen and an unmounted drive. In this trial we could verify unlock and removal only with standard VGA.

### VirtIO VGA wake on installed 0.55.1

On 29 December we reproduced the blank screen on a fresh encrypted installation in QEMU 10.0.13 with KVM, 2 GiB of RAM and VirtIO VGA (`1af4:1050`). After deep sleep, Linux reported a successful wake, Hyprlock was running and the monitor was enabled. QEMU showed “Display output is not active.” The kernel logged VirtIO GPU errors with response `0x1203` (invalid resource ID). Reloading the renderer, turning display power off and on and reloading the configuration all left the screen blank. Switching resolution and then switching back restored the lock screen.

We installed the rebuilt desktop package and its portal dependency and rebooted. The [wake helper](../desktop/session/restore-virtio-display) restored the lock screen after two deep sleep cycles in the same session. The first returned to 1280×800 at 100% scale and the second to 1600×900 at 125%. The refresh rates matched their values before suspend. The lock rejected a wrong password and accepted the account password. Linux counted two successful suspends and zero failures. The driver still logged errors during wake.

On the second cycle we attached the USB drive while QEMU was suspended. It stayed unmounted through unlock. **Open** started Files and we read the expected contents. The monitor recorded one mount and one unmount on safe removal.

The original ISO predates the fix. Physical suspend and recovery with multiple active displays remain untested.

### Window sharing in QEMU

Two trials on the live ISO used a temporary override to start the installed-only ScreenCast backend and a test picker restricted to one terminal. Chromium received the window through the Hyprland portal and PipeWire. At 100% scale the covered terminal changed colour in the stream. None of the 325 frames presented by Chromium showed pixels from the red covering window. In one run the stream froze during the move to 200% scale. In the other it showed eight frames of the new colour there before freezing. Neither run verified updates under cover at 200%. Ten seconds after closing the terminal both browser tracks were still live and the PipeWire nodes were still running.

We repeated the trial on the upgraded installation with the packaged portal and Kazeni picker unchanged. Chromium asked us to select the terminal for the preview and again for the stream. We chose the same terminal both times. The desktop ran Hyprland 0.57.2-4, xdg-desktop-portal-hyprland 1.5.0-3 and Chromium 159.0.8154.58-1. The portal logged a fallback to shared memory after DMA-BUF allocation failed.

- At 100% scale the completely covered terminal turned blue in 39 frames at 380 × 280. We moved it to a 200% virtual display and covered it again. It turned yellow in 46 frames at 760 × 560. We checked all 282 frames presented by Chromium and found no red pixels from the covering windows.
- Resizing the terminal to 490 × 325 logical pixels froze the stream. Chromium received no frames of the next colour. Ten seconds after we closed the terminal, the track was still live and PipeWire still reported the stream running. Stopping the track in the browser removed the video nodes and cleared **Screen shared** from the bar.
- This trial used the [screen sharing portal](daily-use.md#screen-sharing). The [window recorder](roadmap.md#055--everyday-desktop) uses a separate capture path and passed its resize and close checks.

### Resize regression trial on installed 0.55.1

We installed the image from `6c05f87` on a fresh encrypted QEMU disk. We used separate copies of that disk for each run. In Chromium we picked the same test terminal for the preview and the stream. We changed its background colour while it was covered by a red window, moved it from 100% to 200% scale, covered it again, enlarged it, shrank it, sent 24 rapid resize requests, moved it back and closed it.

With the original backend and verbose logging enabled, the portal reported `hlOnFailed` during rapid resizing. Chromium still reported a live track nearly 28 seconds after the last picture. It missed the green change after resizing, before we moved the terminal back. Ten seconds after the terminal closed, the stream was still running. Stopping in Chromium released it.

We installed the rebuilt `kazeni` and `kazeni-desktop` packages and `kazeni-portal-hyprland` 1.5.0-1 together, then rebooted. This tests the packages on an installed system. The original ISO predates the fix.

- In the first runs our test moved the terminal back to its old coordinates, which were outside both displays after the layout changed. We corrected the test to read the new origin and check coverage on return.
- In the corrected run Chromium received changes under cover at both scales, after enlarging and shrinking, after the 24 rapid resizes and again under cover on the first display. We checked all 549 frames presented by Chromium and found no red pixels from the covers. Closing the terminal ended the track, removed the PipeWire video nodes and cleared **Screen shared** without a manual stop or portal restart.
- We then used the desktop portal to share two separate terminals. Each had its own picker decision, session and PipeWire node. Closing the first ended only its session and removed only its node. Closing the second left no video nodes. The same portal process handled both tests.

These trials used virtual displays and shared memory. [Physical displays and hardware buffers](hardware.md#desktop-follow-ups-on-the-installed-system) still need testing.

### Files crash investigation on 0.55.1

Both 0.55.0 crashes reached the [same assertion in GTK 3.24.52](https://github.com/GNOME/gtk/blob/3.24.52/gtk/gtkiconhelper.c#L484-L498). GTK had failed to load an icon and then failed to decode its own `image-missing` fallback. One `glycin-svg` process aborted on an allocation failure shortly before the second crash. The saved traces do not identify the original icon or prove what stopped decoding in each case.

We reproduced the assertion with Thunar 4.20.10-1 on the image's Arch package versions by pointing `GLYCIN_DATA_DIR` at an empty directory for that process. The default Kazeni icon theme inherits Adwaita and keeps the pixels for just the regular and symbolic missing-image icons in the GTK cache. This lets Files draw a placeholder even when no decoder can start. Choosing another icon theme can bypass this fallback.

**Installed package trial, 29 December 2026.** On a fresh encrypted 0.55.1 installation in a 2 GiB QEMU guest without swap, opening a project folder with no image loaders aborted Thunar. We installed rebuilt Kazeni packages and the sharing portal on the same guest. GTK picked up the new default without changing the existing account's settings file. The same test opened the folder and exited cleanly. With Chromium, Calculator and Text Editor running, all 12 further launches opened the project and home folders and exited cleanly. Six ran with normal decoders and six with none. The [later image trial](#0551-stability-trial-29-december-2026) covers the full workday.

**Separate low-memory stall in the first package trial.** With normal decoders and about 345 MiB available, three launches passed. Starting at 264 MiB available, one launch passed and the next stalled for over six minutes. A `glycin-image-rs` process had a 17 MiB address-space limit. Stopping that decoder in the test guest let the same Thunar process display the folder. No further Thunar crash was recorded. The fallback handles decoding errors, but it cannot make a stuck decoder return.

On a disposable desktop with the defaults, run [the GTK regression check](../scripts/gtk-fallback-test.py) as the signed-in user. It checks that normal decoding fails in the test process, asks for both fallback variants at 1× and 2× and measures GTK image widgets. A warning about loading an icon is expected.

### Files decoder timeout on 0.55.1

The Kazeni launcher and the Thunar user service load a small library into Files. It uses [Glycin’s cancellable](https://github.com/GNOME/glycin/blob/2.2.6/glycin-core/src/gobject/loader.rs#L23-L40) to request cancellation after two seconds in either synchronous image loading or frame retrieval. For five seconds after a timeout, new image loads in that process fail immediately so that opening a folder does not wait on every icon. Some images may show placeholders until the folder is refreshed. The sandbox and its memory limits stay in effect.

A forced startup stall showed that cancellation could leave a decoder waiting even after Files had closed its end of the connection. For an unfinished handshake, the library checks for a Bubblewrap child of Glycin’s loader thread sharing the decoder socket with Files. It keeps a Linux process descriptor for that sandbox. Only if the peer disconnects during cancellation does it stop that sandbox. If it cannot verify ownership it leaves the process alone.

At about 264 MiB available without swap, all 20 Files launches succeeded but two SVG decoders aborted. Files now defers new synchronous image loads while available memory plus free swap is below 300 MiB. That leaves an estimated 80 MiB of [sandbox address space](https://github.com/GNOME/glycin/blob/2.2.6/glycin-core/src/sandbox.rs#L544-L611). It checks again on the next load. This is a conservative threshold for this package set. Allocation failures remain possible.

The journal showed that some helpers aborted after memory returned, even with a 208 MiB address-space limit. Two glibc arenas reserved about 128 MiB of virtual memory while the decoder used under 20 MiB of physical memory. Files now runs the same SVG decoder with one glibc arena inside its sandbox. Its loader configuration is derived from the packaged Glycin configuration and keeps the original font and file access settings. Other applications retain their normal search paths.

The library removes itself from the environment before Files starts other programs. Calling Arch’s `/usr/bin/thunar` directly bypasses the launcher. Check the interception points again when upgrading Glycin, GdkPixbuf or GTK. Cancellation depends on the decoder stack responding and does not guarantee a maximum launch time.

The first timeout prototype exposed another failure with Adwaita selected. GTK tried to decode its own SVG fallback during the five-second pause and aborted. Files now draws a cross if a regular or symbolic missing-image icon stream cannot be decoded. It leaves the user’s theme and the errors for ordinary images alone.

## 0.55.0 development image, 28 December 2026

The x86-64 rebuild from `6586d0c` includes isolated window recording. It is 2,119,616,512 bytes with SHA-256 `346b8c680e067f57641005102a796f5dc22b54d41b549d75244c3341017e696a`. The checksums, temporary development signature, release check and QEMU desktop boot test passed. The [window isolation and audio trial](roadmap.md#055--everyday-desktop) used a disposable installed system with the recorder changes. Physical hardware remains untested.

### Earlier 0.55.0 image and upgrade trial

On 28–29 December we tested the x86-64 image built on 27 December from `3880614`, before the window recorder changes. Its SHA-256 is `2ad1df8cf57b21d505305ccb1e7a656ec9a5b2097ad92117db651d3d98b6dbb9`. We checked the temporary build signatures and checksums for both this image and 0.54.0.

**Upgrade and recovery passed in QEMU.** On encrypted 0.54.0 we assigned Super+T to Files and Super+Alt+N to notifications, changed the key repeat rate, disabled update checks, chose Orbit, hid Kitsu and reduced motion. We updated from a local signed test source built from `1c971bf`. The two commits differ only in documentation. After a restart all 652 packages compared with the release lists matched. The settings survived. Super+T still opened Files despite the new default shortcut for the drop-down terminal.

We unlocked the recovery entry with the recovery key. It ran 0.54.0, refused package changes and kept edits in the home directory from both versions. We followed the [restore instructions](recovery.md#make-a-recovery-system-the-main-one) and booted the main system again. Its package list matched the original 0.54.0 list, its kernel and boot image matched, and no system services had failed.

**Desktop stability remains open.** On a separate fresh encrypted installation, 197 automated work cycles totalled 8 hours 2 minutes across six sessions. We used the desktop without editing configuration files. We edited and saved text, browsed files, opened Calculator and a local Chromium web app, tested Scratchpad and the clipboard, and checked a Git project. We also exercised lock and unlock, screenshots, themes and a command that finished while the drop-down terminal was hidden.

- Files (Thunar 4.20.10-1) aborted twice in the 2 GiB guest. Both traces showed an assertion failure at the same location in GTK 3. Two `glycin-svg` processes also aborted just before the second crash. See the [Files crash investigation](#files-crash-investigation-on-0551). The final 96-minute session completed with 3 GiB.
- Control centre stayed open once after Escape. Later attempts closed it. Some automated keystrokes went to the wrong window under load.
- After the test harness abruptly stopped the VM, a Git object in the disposable project was empty. We recovered all 141 commits through the last verified cycle into a separate directory and checked the history with `git fsck --full`. The total counts completed cycles only. It excludes time waiting for the host.

## 0.54.0 development image, 27 December 2026

The x86-64 preview has SHA-256 `e65a416f08ac97f5c132031e37bbe48ce60264c4bbbcde19041e0e78919e9fea` and 2,119,596,032 bytes. It uses the Arch packages of 10 December 2026. The [release check](licensing.md#check-a-release) covered the source, its history and the image.

We tried the image in QEMU.

- The desktop booted twice without a host display.
- A [coding task](tasks.md) exported the expected patch, left the host checkout alone and removed its virtual machine.
- [All parts of the update trial](package-source.md#try-the-whole-path) passed. They included an interrupted kernel update, using a recovery copy as the main system, and renewing a signing key.
- Encrypted installations on a blank disk and on a [used disk](install.md#erase-a-used-disk) passed the keyboard, recovery key, locking and rollback checks. The installer left a second used disk unchanged.
- Ctrl+C and logout during erasure left a complete partition table. We then installed without encryption and signed in on the same disk.
- The firewall loaded before NetworkManager with no exceptions. Printer discovery was off. The local print socket was ready and CUPS was idle.

We also [updated](package-source.md#try-the-whole-path) installed copies of 0.52.0 and 0.53.0 to 0.54.0 with a signed test source. Both kept the keyboard and update preferences we had set. Both showed the notice about turning on the firewall.

For individual features we used a virtual machine with 0.53 and the changes for 0.54. We tried IPv4 and IPv6 firewall rules, a simulated network printer, USB storage including an encrypted drive, and sharing a window, an area and a monitor in Chromium. We played recordings in Chromium and mpv. Both sound choices produced an audio track. Locking the desktop stopped recording.

Chromium, Papers and Text Editor sent PDFs to the simulated printer.

We returned to the installed 0.54.0 image in QEMU for four follow-ups.

- A virtual NTFS drive appeared with its label, size, **Open** and **Remove safely**. It stayed unmounted until we ran the Open action. Files showed the test file and its SHA-256 matched the original. Safe removal unmounted the drive and removed it from the list.
- We recorded each of two virtual displays in turn. The silent H.264 recordings matched the selected display at 1280 × 800 with 100% scaling and 1600 × 1000 with 200% scaling.
- We selected a PDF in Files, opened it in Papers and printed it to an emulated IPP printer. The printer received one page with the original text and document number. Papers could not open the sample from CUPS, so we used a separate test document.
- The update trial waited for the guest to confirm an administrator shell. We verified the effective user before returning to the desktop account.

Physical hardware, USB printers, microphone quality, hardware video encoding and sharing across displays still need trials. We used no public package source, real Tailscale network or live coding model. We did not run Linux or Windows CI jobs inside this image.

## 0.53.0 development image, 27 December 2026

The x86-64 preview has SHA-256 `3d2366be70ba7bbda60f2713f567b024d2775cabadbc618c3c0a5192da5f709c` and 2,103,382,016 bytes. It has the Arch packages of 10 December 2026. The [release check](licensing.md#check-a-release) of the source, its history and this image found no problems.

These trials passed on this image, in QEMU:

- the headless desktop boot, twice
- a complete practice installation on a blank disk with the recovery key, a checkpoint rollback and the automatic lock
- the same installation on a [used disk](install.md#erase-a-used-disk) that looked like an old Windows disk, with a second used disk beside it that did not change
- the installer stopped with Ctrl+C and by a logout while it erased a used disk, and then an installation without encryption on that disk
- on that system, the first `pacman -Sy` fetched new package lists, and the Store accepted all ten apps of [Add your apps](session.md#first-start) together. They were not installed in this trial
- an installed 0.51.0 system that was updated to 0.53.0 and then moved to the tested set, with a restart in between. Add your apps opened once
- [all parts of the update trial](package-source.md#try-the-whole-path), after two corrections of the trial itself

These trials passed on 26 December 2026 with trial images of 0.53, before the last corrections: opening files in the basic apps, video, emoji and Japanese text, a small and the full selection of Add your apps, a selection without network, with a full disk and with a stopped download, and the [other trials of used disks](install.md#erase-a-used-disk).

Not tried: physical hardware, a real power cut, several monitors, CI and Windows jobs with this image as the virtual machine, a coding model of a provider, and a public package source.

## 0.52.0 development image, 25 December 2026

The x86-64 preview has SHA-256 `ac2415633767dea8336787d630ebdd642b8eb325f5c2add2086276b147346c5e`. It has the Arch packages of 10 December 2026. The [release check](licensing.md#check-a-release) of the source, its history and this image found no problems.

These trials passed on this image, in QEMU:

- the headless desktop boot, twice
- a complete practice installation with the recovery key, a checkpoint rollback and the automatic lock
- [all parts of the update trial](package-source.md#try-the-whole-path) in one run, from the first notice to a signing key that ends and is renewed
- an installed 0.51.0 system that was updated to 0.52.0 and then moved to the tested set, with a restart in between
- on that system, a [settings file](settings.md#the-settings-file) written by hand: changed shortcuts, an own shortcut, the keyboard, the switch for the daily check, and a damaged file. The launcher opened the pages for shortcuts, keyboard and pointer, startup apps and displays
- a task with a virtual machine and a scripted coding session

Not tried: physical hardware, a real power cut, several monitors on this image, CI and Windows jobs, a coding model of a provider, and a public package source.

## 0.51.0 development image, 25 December 2026

The x86-64 preview has SHA-256 `ded8c4c8be8242ad73dca490c003500daf702d3369a41a98fa19009d7d3d6901`. The [release check](licensing.md#check-a-release) of the source, its history and this image found no problems.

These trials passed on this image:

- the headless desktop boot, three times
- a complete practice installation with the recovery key, a checkpoint rollback and the automatic lock
- an [update of Kazeni itself](package-source.md) to a pretend next version from a package source made for the trial, the refusal of bad sources, and a start from the recovery entry
- an update stopped with Ctrl+C while the boot image was made, and its [repair](recovery.md#if-an-update-is-interrupted)
- a destroyed system, replaced by its [recovery system](recovery.md#make-a-recovery-system-the-main-one)
- the [first start](session.md#first-start) with Firefox installed over the network
- a task with a virtual machine and a scripted coding session
- CI jobs on Linux and Windows with values, conditions, options and files passed between jobs, shared caches, service containers, jobs in a container, and workflow imports
- a scripted repair that was checked in a new virtual machine, recovery of an interrupted session, dispatch to two loopback workers on one host, and an objective with a Windows check and one repair

The container trial found a fault that 0.50 has as well: a job could fail with "Invalid cache helper response" after its last step. The source code of 0.51 has the correction. This image was built just before it. The trial passed when it was repeated with the corrected code and this image as the virtual machine. Other CI trials first ran out of time or disk space on the busy test computer and passed when they were repeated.

Not tried: physical hardware, a real power cut, a coding model of a provider, and a restore on a disk without encryption.

## 0.50.0 development image, 24 December 2026

The x86-64 preview has SHA-256 `845462b21ab78b8c57227de797bb1e180f64dee7506d64f865009e8952d6dc66`. The temporary signature, ISO checksum and package list verified. The bundled application, installer and desktop files matched the source, and the [release check](licensing.md#check-a-release) found no problems. This image brings systemd 263.

These trials passed on this image:

- the headless desktop boot, without the "started without start-hyprland" banner of earlier images
- Linux and Windows CI jobs, matrices, service containers, shared caches and the Windows build tools
- [jobs in a container](workflows.md#run-the-steps-in-a-container), including images that do not run as root, time limits, refusals and a patch check
- [values and conditions](workflows.md#use-expressions) on both platforms
- workflow imports, for the first time with a translated `container` job, which used `postgres:17-alpine` and passed an output to a second job
- a scripted coding session, repair checks, and objectives with one repair on Linux and on Windows
- dispatch to two loopback workers on one host, the objective backlog and the browser workbench
- a complete practice installation with a checkpoint rollback

The first practice installation stopped because the test could not read the recovery key from the screen, although the installer showed it correctly. The test joined digits that stand close together. It read all 14 further keys after a correction, and a second full run passed.

Whole objectives, remote dispatch and the HTTP interface have not been tried with container jobs or run-time conditions.

## 0.49.1 development image, 24 December 2026

The x86-64 preview has SHA-256 `9d3202f3c86c4a50826a902419b3ea6329212a9680ed0b09d487dcc9ce0c43aa`. The headless desktop boot passed on it.

## 0.49.0 development image, 23 December 2026

The x86-64 preview has SHA-256 `fcc0ff5f456b1fe74f0a10ff7b84446871790ab067af23e15d63571b9b303048`. The temporary signature, ISO checksum and package list verified. The bundled application, installer and guest scripts matched the source by hash, and the [release check](licensing.md#check-a-release) found no problems.

These trials passed on this image: the headless desktop boot, Linux and Windows CI jobs, PostgreSQL and Redis services, shared caches on both platforms, workflow imports, dispatch to two loopback workers on one host, repair checks and objectives with Windows jobs, a browser-driven objective with one repair, the objective backlog, the browser workbench, and a complete practice installation with a checkpoint rollback. The first practice installation stopped at the rollback screen because the test's text reader added a space to a path, although the rollback had worked. The test now allows for that, and a second full run passed.

`kazeni ci images setup` built a Windows image from a source checkout. It has not been tried from an installed Kazeni.

## 0.48.0 development image, 23 December 2026

The x86-64 preview has SHA-256 `1c7d8c4364a0a6e4713c708e15d88df63c01c17d7afceef34ff189749b25b50e`. The temporary signature, ISO checksum and package list verified. The bundled application and installer matched the source by hash. The headless desktop boot passed, as did a Linux CI run and a browser-driven objective with one repair.

The installer rehearsal, Windows jobs, workflow imports and dispatch to two loopback workers on one host passed on a build from earlier the same day. This image differs from that build only in the connection queues of three local servers.

## 0.47.0 development image, 22 December 2026

The x86-64 preview has SHA-256 `0a2a6428fdf93c2ace54ef1b5d0c74afa4731fc0597f0d3c7ba71b6c4dd35cb7`. The temporary signature, ISO checksum and package list verified. The bundled application, shell and installer matched the source by hash. The headless desktop boot and the notification test inside the image passed.

The builder now removes its compile tree, package cache and work directory as it goes, so a build needs less free disk space.

## 0.46.1 development image, 22 December 2026

The x86-64 preview has SHA-256 `befeeb705b30eda652684f6f89fc90c21005cd1b5b48fd139988a04f5f3008ad`. The temporary signature, ISO checksum, package list and extracted sources verified. The notification test passed inside the Arch image. This patch retries a delayed QEMU migration status read during suspension or restore. It keeps the original transfer, progress checks, cancellation and timeout limits.

## 0.46 development image, 22 December 2026

The x86-64 preview has SHA-256 `672d05bf8c1ec056fe9521718b10976e4d8483d581518be6ff48ba70ab308b51`. The temporary signature, ISO checksum and package list verified. The extracted shell, application sources, objective service, launcher and installer matched the build checkout. This build reused a local Quickshell package after checking the Qt versions and passed the notification test in the Arch image. The Tailscale client and daemon are bundled. The service is disabled by default.

[Objectives](objectives.md) lets a Remote Studio user approve a team and an optional local Linux CI workflow. Each guest receives the approved base revision and the relevant prior exports. The optional objective service honors persistent backlog priorities and pause state. The owner can review an interrupted coordinator and set project and per-agent spending limits. An objective can request one repair and a local branch on green CI. Publishing to GitHub or Forgejo requires separate approval.

On a Linux KVM host use `make mission-setup` and follow the [Chromium test instructions](remote-studio.md#test-without-publishing) for `make objective-live-test`. The trial uses private sockets, a temporary Git repository, a scripted model and a simulated Tailscale identity. Run `make boot-test` to check the Hyprland desktop separately.

## 0.45 development image, 22 December 2026

The x86-64 preview has SHA-256 `f295357422bcaf418c55132233ce4236ee40192dd37cadc2db3de1e0b139ec43`. The temporary signature, ISO checksum and package list verified. The extracted shell, application sources, objective service, launcher and installer matched the build checkout. This build reused a local Quickshell package after checking the Qt versions and passed the notification test in the Arch image. The Tailscale client and daemon are bundled. The service is disabled by default.

[Objectives](objectives.md) lets a Remote Studio user approve a team and an optional local Linux CI workflow. Each guest receives the approved base revision and the relevant prior exports. The optional objective service can resume pending approvals. An objective can request one repair and a local branch on green CI. Publishing to GitHub or Forgejo requires separate approval.

On a Linux KVM host use `make mission-setup` and follow the [Chromium test instructions](remote-studio.md#test-without-publishing) for `make objective-live-test`. The trial uses private sockets, a temporary Git repository, a scripted model and a simulated Tailscale identity. Run `make boot-test` to check the Hyprland desktop separately.

## 0.44 development image, 22 December 2026

The x86-64 preview has SHA-256 `719640f7e4d30dcf95e14dbd7e672e10ed1b882fe46e0fcc24c9f1b462f0f1c2`. The temporary signature, ISO checksum and package list verified. The extracted shell, application sources, launcher and installer matched the build checkout. This build reused a local Quickshell package after checking the Qt versions and passed the notification test in the Arch image. The Tailscale client and daemon are bundled. The service is disabled by default.

[Objectives](objectives.md) lets a Remote Studio user approve a team and an optional local Linux CI workflow. Each guest receives the approved base revision and the relevant prior exports. The user can review the combined patch and copy a pull request draft.

On a Linux KVM host use `make mission-setup` and follow the [Chromium test instructions](remote-studio.md#test-without-publishing) for `make objective-live-test`. The trial uses private sockets, a temporary Git repository, a scripted model and a simulated Tailscale identity. Run `make boot-test` to check the Hyprland desktop separately.

## 0.43 development image, 22 December 2026

The x86-64 preview has SHA-256 `9b9a10cbb7d94efab64bd77af7e8ce5a6c9ec7a7dcd12ca0d6535fe0b5246790`. The temporary signature, ISO checksum and package list verified. The extracted shell, application sources, launcher and installer matched the build checkout. This build reused a local Quickshell package after checking the Qt versions and passed the notification test in the Arch image. The Tailscale client and daemon are bundled. The service is disabled by default.

[Remote Studio](remote-studio.md) can remember a trusted browser, display sessions across invited projects and review Git changes on the worker. Hosted model launches require an owner-selected model and a vault key. Remote access stays disabled until the owner sets up the gateway.

On a Linux KVM host use `make mission-setup` and follow the [Chromium test instructions](remote-studio.md#test-without-publishing) for `make studio-workbench-live-test` and `KAZENI_TEST_BROWSER=1 make remote-live-test`. These tests use private sockets, temporary Git repositories and a simulated Tailscale identity. Run `make boot-test` to check the Hyprland desktop separately.

## 0.42 development image, 22 December 2026

The x86-64 preview has SHA-256 `9f181f5a6be7a8ee0ee61554c5dbb82358f9135f437f98d5a64d2bb2ce989c0d`. The temporary signature, ISO checksum and package list verified. The extracted shell, application sources, launcher and installer matched the build checkout. This build reused a local Quickshell package after checking the Qt versions and passed the notification test in the Arch image. The Tailscale client and daemon are bundled. The service is disabled by default.

See [Remote Studio](remote-studio.md#work-from-a-browser) for invitations to launch agents, edit tracked files, inspect and apply patches or open a separate terminal in a manual coding VM. Use the updated guest image for the separate shell. Tailscale Serve and the gateway require explicit setup.

On a Linux KVM host use `make mission-setup` and follow the [Chromium test instructions](remote-studio.md#test-without-publishing) for `make studio-workbench-live-test` and `KAZENI_TEST_BROWSER=1 make remote-live-test`. These tests use private sockets, temporary Git repositories and a simulated Tailscale identity. Run `make boot-test` to check the Hyprland desktop separately.

## 0.41 development image, 22 December 2026

The x86-64 preview has SHA-256 `b846456b0fde25e0a67dce4c93b72a3837852f7a142ea10f257ddb0209b5c0d7`. The temporary signature, ISO checksum and package list verified. The extracted shell, application sources, launcher and installer matched the build checkout. This build reused a local Quickshell package after checking the Qt versions and passed the notification test in the Arch image. The Tailscale client and daemon are bundled. The service is disabled by default.

To connect from a Mac, follow the [Remote Studio guide](remote-studio.md). The browser can reconnect to conversations, manage manual sessions and operate an isolated guest with the permissions on its invitation. Tailscale Serve and the gateway require explicit setup.

On a Linux KVM host use `make mission-setup` and `make studio-ops-live-test` to check a disposable coding session through the desktop, CLI, HTTP and MCP. Enable the optional Chromium trial to exercise the browser through a test gateway with a simulated login. Use `make boot-test` for the separate Hyprland smoke test.

## 0.40 development image, 22 December 2026

The x86-64 preview has SHA-256 `112b4dc242fb20d1b9b69ff76b3fc72279e24f43b0ca29ce0ba031a918bba54d`. The temporary signature, ISO checksum and package list verified. The extracted shell, application sources, launcher and installer matched the build checkout. This build reused a local Quickshell package after checking the Qt versions and passed the notification test in the Arch image. The Tailscale client and daemon are bundled. The service is disabled by default.

Open [Agent Studio](agent-studio.md) from the desktop launcher and select a trusted Git project. The Studio trial checks streamed text through the standalone window, CLI, HTTP and MCP before the first tool runs. It follows the guest through both desktop panes and tests release on leaving the interactive view. To run two independent guest desktops at once, use `make studio-split-live-test` on a KVM host with capacity for two concurrent VMs.

On a Linux KVM host run `make mission-setup` before using `make studio-ops-live-test`. This trial starts a single isolated VM with a scripted loopback model, opens Studio and checks the CLI, HTTP and MCP interfaces against the same session. It also checks exclusive input, a bundled package decision, status events and a controller on loopback with a separate identity and a grant for one session. It applies the reviewed export only in a temporary project. Use `make boot-test` to check the Hyprland desktop separately.

## 0.39 development image, 22 December 2026

The x86-64 preview has SHA-256 `fa2e90cb158e236b037a594fe0bc17ae69156f0cdef0ad9d45b1bb415e5f522a`. The temporary signature, ISO checksum and package list verified. The extracted shell, application sources, launcher and installer matched the build checkout. This build reused a local Quickshell package after checking the Qt versions and passed the notification test in the Arch image. The Tailscale client and daemon are bundled. The service is disabled by default.

Open [Agent Studio](agent-studio.md) from the desktop launcher. The KVM trial checks draft persistence through the local interfaces, confirms desktop takeover and checks that switching to Teams releases control. It then opens [Agent Command Centre](agent-command-centre.md). The live test checks its local conversation, live desktop, approval review and remote view through a grant for one session. It also compares the private overview across the CLI, HTTP and MCP interfaces.

On a Linux KVM host run `make mission-setup` before using `make studio-ops-live-test`. This trial starts a single isolated VM with a scripted loopback model, opens Studio and checks the CLI, HTTP and MCP interfaces against the same session. It also checks exclusive input, a bundled package decision, status events and a controller on loopback with a separate identity and a grant for one session. It applies the reviewed export only in a temporary project. Use `make boot-test` to check the Hyprland desktop separately.

## 0.38 development image, 22 December 2026

The x86-64 preview has SHA-256 `82fe2840f6fd5e9f7c6cf0392ab664437a3b100bc5affdc7dd066101fbd2e24c`. The temporary signature, ISO checksum and package list verified. The extracted shell, application sources, launcher and installer matched the build checkout. This build reused a local Quickshell package after checking the Qt versions and passed the notification test in the Arch image. The Tailscale client and daemon are bundled. The service is disabled by default.

Open [Agent Command Centre](agent-command-centre.md) from Agent commands. The live test checks its local conversation, live desktop, approval review and remote view through a grant for one session. It also compares the private overview across the CLI, HTTP and MCP interfaces.

On a Linux KVM host run `make mission-setup` before using `make studio-ops-live-test`. This trial starts a single isolated VM with a scripted loopback model, opens Studio and checks the CLI, HTTP and MCP interfaces against the same session. It also checks exclusive input, a bundled package decision, status events and a controller on loopback with a separate identity and a grant for one session. It applies the reviewed export only in a temporary project. Use `make boot-test` to check the Hyprland desktop separately.

## 0.37 development image, 22 December 2026

The x86-64 preview has SHA-256 `1ac46cbdce4865e6ca8cad3337954ff4d64eea95d7d4f51140fe901087950202`. The temporary signature, ISO checksum and package list verified. The extracted shell, application sources, launcher and installer matched the build checkout. This build reused a local Quickshell package after checking the Qt versions and passed the notification test in the Arch image. The Tailscale client and daemon are bundled. The service is disabled by default.

Open **Kazeni Connect** from Agent commands to manage project devices, follow activity and test client profiles. Run `make connect-live-test` after `make mission-setup` to check two project identities, both MCP configurations and revocation on loopback. This trial uses temporary state without editing an installed client's settings.

On a Linux KVM host run `make mission-setup` before using `make studio-ops-live-test`. This trial starts a single isolated VM with a scripted loopback model, opens Studio and checks the CLI, HTTP and MCP interfaces against the same session. It also checks exclusive input, a bundled package decision, status events and a controller on loopback with a separate identity and a grant for one session. It applies the reviewed export only in a temporary project. Use `make boot-test` to check the Hyprland desktop separately.

## 0.36 development image, 22 December 2026

The x86-64 preview has SHA-256 `4d038f269b99fc8b55142150344bb42e5b5aa905656dfcbb5cd0ad054f1a2a30`. The temporary signature, ISO checksum and package list verified. The extracted shell, application sources, launcher and installer matched the build checkout. This build reused a local Quickshell package after checking the Qt versions and passed the notification test in the Arch image. The Tailscale client and daemon are bundled. The service is disabled by default.

On a Linux KVM host run `make mission-setup` before using `make studio-ops-live-test`. This trial starts a single isolated VM with a scripted loopback model, opens Studio and checks the CLI, HTTP and MCP interfaces against the same session. It also checks exclusive input, a bundled package decision, status events and a controller on loopback with a separate identity and a grant for one session. It applies the reviewed export only in a temporary project. Use `make boot-test` to check the Hyprland desktop separately.

## 0.35 development image, 22 December 2026

The x86-64 preview has SHA-256 `659768d9eac28481d2fa642ee6e6c6affce202c3042f8e846420b4edeb27932f`. The temporary signature, ISO checksum and package list verified. The extracted shell, application sources, launcher and installer matched the build checkout. This build reused a local Quickshell package after checking the Qt versions and passed the notification test in the Arch image. The Tailscale client and daemon are bundled. The service is disabled by default.

On a Linux KVM host run `make mission-setup` before using `make studio-ops-live-test`. This trial starts a single isolated VM with a scripted loopback model, opens Studio and checks the CLI, HTTP and MCP interfaces against the same session. It applies the reviewed export only in a temporary project. Use `make boot-test` to check the Hyprland desktop separately.

## 0.34 development image, 22 December 2026

The x86-64 preview has SHA-256 `e0994c8ea6b773588843a8c86adbc997857c1e4abeb9e03ae466700559fdb1f6`. The temporary signature, ISO checksum and package list verified. The extracted shell, application sources, launcher and installer matched the build checkout. This build reused a local Quickshell package after checking the Qt versions and passed the notification test in the Arch image. The Tailscale client and daemon are bundled. The service is disabled by default.

On a Linux KVM host run `make mission-setup` before using the live checks. Use `make remote-workflow-live-test` for coordinator recovery, transfer approval, the fleet controls and cleanup, `make shared-model-live-test` for a reviewed workspace pull, memory pins and peer inference and `make boot-test` for the desktop. The peer trials use loopback listeners and the model responses are scripted.

## 0.33 development image, 22 December 2026

The x86-64 preview has SHA-256 `47e4fee1e622cd639f8efb3deec1e464221e54c80bceca22ef38bbb2318e800f`. The temporary signature, ISO checksum and package list verified. The extracted shell, application sources, launcher and installer matched the build checkout. This build reused a local Quickshell package after checking the Qt versions and passed the notification test in the Arch image. The Tailscale client and daemon are bundled. The service is disabled by default.

On a Linux KVM host run `make mission-setup` before using the live checks. Use `make remote-workflow-live-test` for two sequential stages, transfer approval, timeline and cleanup, `make shared-model-live-test` for a local guest with reviewed peer inference and `make boot-test` for the desktop. The peer trials use loopback listeners and the model responses are scripted.

## 0.32 development image, 22 December 2026

The x86-64 preview has SHA-256 `364985747a1090ad04a9a9cea6aa4656c8418dedc77a79c19b2e91e26cda2847`. The temporary signature, ISO checksum and package list verified. The extracted shell, application sources, launcher and installer matched the build checkout. This build reused a local Quickshell package after checking the Qt versions and passed the notification test in the Arch image. The Tailscale client and daemon are bundled. The service is disabled by default.

On a Linux KVM host run `make mission-setup` before using the live checks. Use `make remote-fleet-live-test` for placement, chat, worker health and a cross-worker handoff, `make shared-model-live-test` for a local guest with peer inference and `make boot-test` for the desktop. The peer trials use loopback listeners and the model responses are scripted.

## 0.31 development image, 21 December 2026

The x86-64 preview has SHA-256 `0e14b32378f8e61de843bb8b6326368ea75db014354eca360c6d3ab9f426cc83`. The temporary signature, ISO checksum and package list verified. The extracted shell, application sources, launcher and installer matched the build checkout. This build reused a local Quickshell package after checking the Qt versions and passed the notification test in the Arch image.

On a Linux KVM host run `make mission-setup` before using the live checks. Use `make remote-fleet-live-test` for placement, chat and worker health, `make shared-model-live-test` for a local guest with peer inference and `make boot-test` for the desktop. The peer trials use loopback listeners and the model responses are scripted.

## 0.30 development image, 21 December 2026

The x86-64 preview has SHA-256 `6c4a509f83cff5313695bdb7a2e81bf6104001e8c8898641f43e20d426d165f0`. The temporary signature, ISO checksum and package list verified. The extracted shell, application sources, launcher and installer matched the build checkout. This build reused a local Quickshell package after checking the Qt versions and passed the notification test in the Arch image.

On a Linux KVM host run `make mission-setup` before using the live checks. Use `make agent-dispatch-live-test` for the worker pool, `make verification-live-test` for an opted-in repair check, `make dispatch-live-test` for remote artifact reuse and `make boot-test` for the desktop. The peer trials use loopback listeners and the model responses are scripted.

## 0.29 development image, 21 December 2026

The x86-64 preview has SHA-256 `2eb5c245e180ba6de9f65a86ec6b0e8fa0aa459b261cbad448c205f166d7e084`. The temporary signature, ISO checksum and package list verified. The extracted shell, application sources, launcher and installer matched the build checkout. This build reused a local Quickshell package after checking the Qt versions and passed the notification test in the Arch image.

To exercise [project quotas](scheduling.md) and [CI repair proposals](ci-repair.md) in disposable VMs, run `make mission-setup` and `make repair-live-test` on a Linux KVM host. Use `make boot-test` for the desktop, tiling and launcher checks.

## 0.28 development image, 21 December 2026

The x86-64 preview has SHA-256 `aad18c27050ae7cec1e1a5fcb162b0d7bc462a6ac7b1e67ec46841eb6275a965`. The ISO and package list use a temporary build key. The build reused a local Quickshell package after checking the Qt versions. The notification test passed inside the Arch image. The checksums and temporary signature verified, and the packaged application sources, shell and installer matched the checkout.

The KVM boot test exercised Kitsu, the launcher, wallpaper switching, tiling and workspace navigation. Separate recovery and handoff trials verified that automatic worktrees preserved the starting revision and host drafts. Studio resolved a conflict against a newer commit and published the original reviewed agent export to a disposable Forgejo 17.0.4 server. The published Git tree matched the reviewed tree.

To rehearse the new workflows with disposable projects, run `make mission-setup` on a Linux KVM host. Use `make agent-recovery-live-test` to check automatic worktree preparation after VM recovery. Use `make studio-agent-live-test FORGEJO=/path/to/forgejo` to test handoff, conflict resolution and an agent pull request on a temporary loopback Forgejo instance. The trials use a scripted model endpoint.

## 0.27 development image, 21 December 2026

The x86-64 preview has SHA-256 `417ed985b2ac34d803e5ab51656605c0113c49b513c9e871a31788db116ad6c2`. The ISO and package list verified against the temporary build key. The extracted Studio sources, shell, launcher and installer matched this checkout. The build reused a local Quickshell package after checking the Qt versions, and the notification test passed inside the Arch image.

On a Linux KVM host, run `make mission-setup` first. Use `make agent-recovery-live-test` to test recovery on a branch ahead of or behind the primary checkout. Use `make fleet-workflow-test` to check a targeted message alongside team broadcasts. Run `make studio-agent-live-test FORGEJO=/path/to/forgejo` to exercise review comments, a handoff and two worktrees in a disposable local repository.

## 0.26 development image, 21 December 2026

The x86-64 preview has SHA-256 `f388b2d642950ef14594907ec8d0c95ce245911f10b3d2773c67afeeda004220`. The ISO and package list verified against the temporary build key. Extracting the ISO confirmed that Studio, the desktop shell, launcher and installer matched this checkout. The build reused a local Quickshell package after checking both Qt versions. Its notification test passed inside the Arch image.

Run `make agent-recovery-live-test` to interrupt a disposable guest during a model request and check the replacement's patch. Run `make remote-live-test` to exercise editing two files alongside a running guest shell. Use `make fleet-planner-test` to check memory sharing and cancellation with six queued assignments and their lead.

## 0.25 development image, 21 December 2026

The x86-64 preview has SHA-256 `1e20debe070b6acfb6faa9c0763eb1691a9b17b6da9a2bd16e8524ea7eb72905`. The ISO and package list verified against the temporary build key. Extracting the ISO confirmed that Studio, the desktop shell, launcher and installer matched this checkout. The build reused a local Quickshell package after checking both Qt versions. Its notification test passed inside the Arch image.

Run `make fleet-planner-test` to check a model draft, six queued assignments, the lead and cancellation with a single reserved VM slot. Run `make studio-publish-live-test FORGEJO=/path/to/forgejo` for both pull request sources on a temporary Forgejo server. The separate `make studio-agent-live-test FORGEJO=/path/to/forgejo` trial uses KVM, a scripted model, an agent profile, conversation estimates and a reviewed patch handoff.

## 0.24 development image, 21 December 2026

The x86-64 preview has SHA-256 `1de1f912b08c25cf6e8724dc3b5003e021047ab7099bbcc066953c2992aba526`. The ISO and package manifest verified against the temporary build key. Extracting the image confirmed the Studio code, guest terminal bridge, shell, launcher and installer matched this checkout. The build reused a local Quickshell package after checking both Qt versions. Its notification test passed inside the Arch image.

To rehearse the Studio features with temporary projects and local services, run `make fleet-workflow-test` for team notes and patch dependencies, `make studio-agent-live-test FORGEJO=/path/to/forgejo` for a reviewed handoff and `make remote-live-test` for interactive Bash and VM control. The agent tests use scripted loopback models. Interactive shells require a guest with the 0.24 terminal protocol.

## 0.23 development image, 21 December 2026

The x86-64 preview has SHA-256 `9ff2838e804735d0cbe0726df9c23e8794ed7b8ea4eba9f9131ebf08f1da09a7`. The ISO and package manifest verified against the temporary build key. Extracting the ISO confirmed that the application, Quickshell source, Studio launcher and installer matched this checkout. The build used the existing local Quickshell package after checking both Qt versions. The notification test passed in the built Arch filesystem.

For the Studio rehearsals, run `make studio-agent-live-test FORGEJO=/path/to/forgejo` and `make remote-live-test` on a KVM host. Both use disposable local repositories and loopback services. The first uses a scripted model for a repeatable [Forgejo conversation and patch review](studio-forgejo.md). The second exercises [terminal commands](studio-terminal.md) and remote control of a manual VM.

## 0.22 development image, 21 December 2026

The x86-64 preview has SHA-256 `0f7eb9c714a7ead1dfb952cbd8c42b79376022e321d8f9945c606fb694b98a6d`. The image and package manifest verified against the temporary build key. Extracting the image confirmed that the application code, shell, Studio launcher and installer matched this checkout. The build reused the local Quickshell package after checking the matching Qt versions. The notification test passed inside the Arch image filesystem.

## 0.21 development image, 21 December 2026

The verified x86-64 preview has SHA-256 `86e767ee70f9f9c449de3276f1d555d23ff53afede3887f32ffd01fe4f985e24`. The built image matched the package manifest and the checkout’s application, shell, hardware tools and installer. Its temporary signing key verifies this build only. This image uses QEMU 11.2.0. Finish or resume existing suspended work with the original host binaries and ISO before upgrading.

A [two-boot recovery rehearsal](suspend.md#verification) used two fresh Linux KVM hosts booted from the packaged kernel and initramfs. The first host suspended a standalone coding VM and powered off. The second had a different host boot ID. The guest retained its boot ID, a file in its own `/tmp` and the original lease expiry, then exported and closed successfully. The trial used `--share-iso --scratch-dir /dev/shm` on a machine with sufficient memory. It tested a virtual host restart with the same CPU and media. Physical power loss and a host software upgrade remain untested.

The managed KVM trial refused a wrong key, kept the encrypted state and resumed with the correct key and the original deadline. The remote trial used a pinned loopback worker to test native and browser input ownership, package decisions, remote launch and cancellation. [Physical qualification](hardware.md) and a multi-host tailnet trial remain open.

## 0.20 development image, 21 December 2026

The final x86-64 ISO has SHA-256 `d48a8327f5f597d89e59f398f7e91c9935a4efec01996608b2feb7a886d2d080`. Its package manifest, application sources, shell, checksums and temporary build signature verified. The image includes the QEMU virtio video modules required to start a guest on Arch. The builder checks that the packaged QEMU can load the video device. A nested KVM trial on an earlier build with the same modules loaded the guest kernel but timed out during startup. The final image loaded the nested guest through graphics initialization before the outer VM was killed. Neither trial verified a suspended desktop across two host boots.

The installer completed an offline LUKS2 installation in a Q35 KVM guest on a new virtio disk. With the installation media removed and the UEFI variables reset, the new system accepted the disk passphrase and showed graphical login. Both login and lock rejected an incorrect password before accepting the correct one. The trial exercised the hardware report, Orbit wallpaper, Store and creation of a bootable checkpoint. A recovery boot restored the earlier root files, preserved a later home file and retained Orbit. During that trial the full-screen OCR reading of the recovery key failed to unlock the volume. The passphrase worked, and a dropped keystroke required repeating the preferences query. The test now compares the individual characters with the installer font in memory. On a fresh installation the resulting recovery key unlocked the checkpoint boot and reached graphical login.

This virtual host used software graphics. It had no physical Wi-Fi, Bluetooth or audio devices to qualify. Physical installation, GPU acceleration and a 16 GB reference-host run remain open.

## 0.13 development image, 20 December 2026

The x86-64 ISO has SHA-256 `6903a76df294bd49136a58934182edeed782c926f9a1fbd7f50ea79305482d1d`. Its development signature and checksums verified. The packaged shell, application sources, offline gallery and session files matched the build inputs. The rehearsal now opens the notification centre with **Super+N** after booting the recovery checkpoint.

## 0.12 development image, 20 December 2026

The x86-64 ISO has SHA-256 `b65336ac26ff9eef20054bdbc3e18b6ae779e3b389c5c185895df3ea550e0920`. The development signature and checksums verified and the package list matched the reference manifest. The installer copies the core and extra indexes from the builder so [Kazeni Store](store.md) can search for applications offline. Downloading new packages usually requires a network connection.

The 0.12 rehearsal adds a failed login and successful retry, checks the automatic hardware report, selects Orbit through the shell, reads it back through Settings and opens the store. A second boot via a checkpoint checks that the wallpaper preference remains in the home directory. An earlier build exposed a Qt warning in the output of the preferences command. The graphical settings tool now requests a UTF-8 locale for subprocesses.

The rehearsal uses an offline virtual machine. Physical GPUs, wireless hardware, suspend, online system upgrades and live third-party client connections still require separate testing.

## Previous 0.11 validation, 20 December 2026

The tested x86-64 ISO has SHA-256 `0b8299b6cefb83449da4cf2c7223ab2749fb58e7fd28d728e1e795cc544bd43d`. Its development signature and checksums verified and the package list matched the reference manifest.

The installation test ran without manual input in a Q35 KVM guest with OVMF, three vCPUs, 2304 MiB RAM, virtio graphics, no NIC and a blank 32 GiB virtio disk. It completed an offline encrypted installation, booted without the ISO, unlocked with the passphrase and reached Kitsu setup after graphical sign-in. The lock rejected an incorrect password and accepted the account password. Launching `kazeni-settings` from the terminal opened the wireless page. The recovery page recognized the main system.

A one-shot boot unlocked the checkpoint using the separate recovery key. The earlier root file was present, the later root file was absent and the later home file remained. An earlier build exposed a missing command search path in the installed session and an OCR failure on the lock prompt. The final run covered both fixes.

The test did not cover physical hardware, network upgrades, suspend or multi-host dispatch. Guest RAM for this rehearsal does not establish a minimum for a host running agent VMs.

## Previous 0.10 validation, 20 December 2026

The 0.10.0 ISO with SHA-256 `22f4be1d01e8c7dc91e857b4282099cb05c01f49d9acb24ac5bc1779c98d74f9` passed the checksum and ephemeral development signature checks. A Q35 KVM guest with OVMF, three vCPUs, 2304 MiB RAM, virtio graphics, no NIC and a blank 32 GiB virtio disk completed a graphical installation. Removing the CD and resetting the firmware variables exercised the EFI fallback path. The new user signed in and saw Kitsu. A checkpoint boot selected with `bootctl set-oneshot` restored the earlier root and retained later home data. Mission Control opened on the recovered system.

The first run paused when OCR misread a terminal label. The checkpoint and recovery checks were then run in stages with the corrected screen reader and boot selection. A separate earlier trial with two VMs under host memory pressure was stopped by the host OOM killer. These tests do not establish the minimum hardware specification. No physical GPU, physical installation, network upgrade or power-loss recovery was tested. Hyprland can briefly warn about direct startup while the desktop loads. The login script starts it directly to detect an accelerated startup failure and attempt software rendering.
