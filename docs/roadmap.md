# Delivery and validation plan

[Documentation](README.md) · [Product commitments](product.md)

The [Mission Control host application](mission.md), [live desktop](live.md) and [local task controller](tasks.md) support [owner-planned fleets](mission.md#run-a-fleet), direct prompt-driven coding agents with local or hosted inference, [MCP coding sessions](coding.md), isolated Git reports, desktop input, two approved offline packages, patch export and automatic shutdown. The [CI preview](ci.md) runs Linux matrices with live logs, verified inputs, artifacts, signed Forgejo events and local HTTP and MCP controls. It can analyse GitHub Actions workflows offline and import the parts it supports. The Windows adapter has passed a live trial on Windows Server 2022. Mission Control 0.9 includes [browser pairing](remote.md), [mutually authenticated workers](peers.md), [credential storage](vault.md), [client exports](clients.md) and [Kitsu notifications](notifications.md). Live multi-host tailnet trials, access review and real client-driven sessions remain open. The first milestone remains open. Work still includes expanding the package policy, isolation review, repeated failure trials and measurements on the 16 GB reference machine. Keep implementation changes small enough to test, document how each demonstration was run and record regressions before promoting a release.

## Where we are · 28 December 2026

**The [first milestone](#first-milestone) is open.** We can boot the desktop, send work to disposable Linux guests, inspect a patch and shut the guests down. The [ten-run Linux trial](reliability.md) passed under a 16 GiB memory ceiling. Cleanup took at most 5.81 seconds against a 60-second target. In 0.47 a suspended desktop also survived a 20-second QEMU stall inside a 6 GiB memory limit, and a rehearsed host restart. The remaining work includes physical 16 GB reference measurements, a wider set of pressure tests and an outside isolation audit.

The [stages](#sequence-after-the-first-milestone) describe exit demonstrations. Several later features are already usable in the preview.

| Stage | Available in development | What still needs proof or implementation |
| --- | --- | --- |
| 1–2 · Distribution and desktop | UEFI image, installer, Hyprland, Quickshell, launcher and Kitsu | A public package source with the real key, recovery drills and physical desktop trials |
| 3–4 · Runtime and clients | Disposable desktops, fleets, patch review, CLI, HTTP and MCP | Outside isolation audit, broader package policy and end-to-end sessions from T3 Code and Solenta |
| 5 · CI and Forgejo | Independent Linux and Windows workflows, GitHub Actions import, artifact handling, Forgejo integration and objective checks | Large real projects on Windows and running third-party actions |
| 6 · Private fleet | Paired browsers, worker links, remote controls and objectives across workers | Real multi-host tailnet, Mac and disconnect trials, then a three-platform matrix |
| 7–8 · Ecosystem and expansion | Signed queue widget preview | Independent publishers, native mobile client, ARM64 qualification and managed-service portability |
| 9 · Studio | Native and browser development previews including team objectives | Complete the Forgejo issue-to-review journey using public interfaces |

## Plan for the next releases

**[0.62.0](#062--coding-when-this-computer-is-busy) is the current source code preview.** The [image history](image-history.md) records verification for each build. The [changelog](../CHANGELOG.md) records changes already made. Later versions are proposals and their order can change after trials.

| Version | Planned result |
| --- | --- |
| [0.55.1](#0551--hardware-and-stability) | Check firmware, try the desktop on hardware and finish the recording and sharing trials |
| [0.56](#056--agents-on-the-desktop) | Set up and follow an agent from the desktop |
| [0.57](#057--workspaces-and-everyday-controls) | Choose layouts and use several displays independently |
| [0.58](#058--capture-and-voice) | Edit captures, extract text and dictate offline |
| [0.59](#059--system-reliability) | Restore checkpoints in Settings, manage power and limit background jobs |
| [0.60](#060--compute-pool-preview) | Run a coding task locally or on an approved worker |
| [0.61](#061--customisation-and-extensions) | Share themes and settings, then try a permission-controlled plugin |
| [0.62](#062--coding-when-this-computer-is-busy) | Set up offloading in Mission Control and verify where a coding task ran |

### 0.52: updates and settings · published with 0.53

**All of this is in the [0.52.0 image](image-history.md), which passed its trials in a virtual machine on 25 December 2026.** They include the [whole update path](package-source.md#try-the-whole-path) and an update from 0.51. Nothing of it has been tried on a physical computer.

**Updates**

- **Works: a tested set of Arch packages.** Each release names [one day](package-source.md#the-tested-set) of the [Arch Linux Archive](https://wiki.archlinux.org/title/Arch_Linux_Archive). All Arch packages come from that day, some weeks behind Arch. An urgent security fix gets a release with a later day sooner. The image is built from the same day.
- **Works: a package source that you build yourself**, with the matching source code beside the packages. **Open: a public one** under kazenios.org.
- **Works: a key that can be replaced.** The main key stays offline. The computer that builds a release has only a [signing key](release-key.md) that expires and can be revoked. Installed systems accept a new signing key from the same main key without a question. **Open:** the real key of Kazeni has not been made.
- **Works: a notice when an update is ready.** Kazeni checks once a day if a source is set, and never installs by itself. [A switch](settings.md#updates-and-recovery) turns the check and the notice off.
- **Works: an interrupted update is repaired**, also one that goes back to older packages.

**Settings**

- **Works:** System settings has pages for [shortcuts](settings.md#shortcuts), [keyboard and pointer](settings.md#keyboard-and-pointer), and [apps that start with the desktop](settings.md#startup-apps). The [display settings](settings.md#displays) are kept after you sign out.
- **Works:** your choices are in [readable files](settings.md#the-settings-file) in `~/.config`. You can also edit or copy them. Updates do not overwrite them.
- **Works:** your own `hyprland.lua` has the last word.

**Exit demonstration, passed in a virtual machine on 25 December 2026.** An installed system finds a release on a test server, updates Arch and Kazeni together, keeps every setting, and goes back with a recovery entry. A changed release, an older one and one signed by a revoked key are refused.

**Before a public source, decided but not built.** A daily job compares the security notices of Arch with the current release and warns the owner. An agent prepares and tests an urgent release, and the owner approves it. The goal is three days for serious problems. A signing key lasts six months. The signed release will name the matching image for virtual machines, and the updater will offer to download it.

### 0.53: apps and used disks · published as source code

**All of this is in the [0.53.0 image](image-history.md), which passed its trials in a virtual machine on 27 December 2026.** Nothing of it has been tried on a physical computer.

- **Works: used disks.** The installer can [erase a used disk](install.md#erase-a-used-disk) after it shows what is on it and after a confirmation that names the disk. Installing beside another system is not possible.
- **Works: [basic apps](daily-use.md#apps-and-default-programs) in the image**, about 0.4 GB more: Chromium as the default browser, a video player, a PDF reader, notes on PDFs, a text editor, a calculator, archives, a system monitor, and fonts for emoji, Chinese, Japanese and Korean. Installing still needs no internet.
- **Works: [more apps at the first start](session.md#first-start)**, about 0.9 GB in one download, all ticked: LibreOffice, Thunderbird, GIMP, Kdenlive, OBS Studio, Signal, KeePassXC, Neovim and lazygit. Obsidian is offered but not ticked, because it is not open source. All of them come from the Arch repositories.

### 0.54: the remaining basics · published with 0.55.1

The [0.54.0 image](image-history.md) includes these changes. We tried them in virtual machines. Physical hardware still needs testing.

- **[Firewall](settings.md#firewall).** A new installation blocks incoming connections to apps, including from the local network and Tailscale. Allow a port or port range in System settings. Updates leave the firewall off to keep existing access such as SSH.
- **[Printers](settings.md#printers).** Add a driverless printer by address or allow network discovery. The print service starts on demand. We tried a simulated network printer. USB printers still need a trial.
- **USB drives.** A message shows the name and size. Choose **Open** to mount the drive or remove it safely from the desktop.
- **Screen sharing.** Choose a window, an area or a monitor in apps that use the portal. The bar shows when sharing is active.
- **[Screen recording](daily-use.md#screen-recording).** Record a monitor or an area, with optional sound. In 0.54, choosing a window records its original area, including anything that covers it.

#### Follow-ups for 0.54

**[Verified in QEMU](image-history.md)** on the installed 0.54.0 image. An NTFS drive stayed unmounted until Open and could be removed safely. Recording each of two virtual displays at different scales produced the expected resolution. A PDF opened from Files reached a simulated printer through Papers. The update trial now waits for confirmation of an administrator shell.

- **[Window sharing](image-history.md#resize-regression-trial-on-installed-0551).** Passed in QEMU with the rebuilt 0.55.1 packages. A covered window kept updating across scale changes and rapid resizing. Closing it ended its share and left a separate session running. Repeat on physical displays with hardware buffers.
- **[Drives after wake](image-history.md#usb-after-suspend-in-qemu).** Passed with QEMU standard VGA and [one VirtIO VGA display](image-history.md#virtio-vga-wake-on-installed-0551) after the desktop package update. The drive stayed unmounted until **Open**. Repeat on physical hardware and with multiple active displays.
- **Printing.** Repeat the trial from Files with a physical USB printer.
- **Hardware and network.** Check microphone playback and hardware video encoding on real hardware. On a real Tailscale network, allow one service for Tailscale only, test from both networks, then remove the exception and try again.

### Trials on a physical computer · not started

The first is a desktop computer with an AMD graphics card. Laptop functions such as battery, brightness and closing the lid stay untested until there is a laptop.

### 0.55 · Everyday desktop

**Published with 0.55.1.** These changes build on the [everyday shortcuts](daily-use.md).

- **[Window recording](daily-use.md#screen-recording).** Record one window even when another covers it. Keep recording when the window moves or changes size and save the video when it closes.
- **Command menu.** Use Super+Space to search across apps, settings, tools and system actions or browse one group. Keep the separate shortcuts for agent commands, clipboard history and keyboard help.
- **Drop-down terminal.** Show and hide a terminal from any workspace. A command in it should keep running while the terminal is hidden. Super+Return should still open a separate terminal.
- **[Desktop themes](settings.md#appearance).** Wind, Orbit and Porcelain apply to new terminals, Text Editor, notifications and the lock screen. Personal settings take precedence.
- **[Bar controls](daily-use.md#bar-controls).** Click the clock to browse the calendar. Adjust audio, Wi-Fi and Bluetooth from the bar or Control centre.
- **[Scratchpad](daily-use.md#scratchpad).** Super+Shift+N opens a local note that stays with the account.
- **[Web apps](daily-use.md#web-apps).** Save sites in the launcher and open them in separate Chromium windows.
- **[First sign-in](session.md#first-start).** Learn the first shortcuts, choose a theme with the keyboard and reach the setup buttons on a small display.

**First desktop trial, 27 December 2026.** We loaded the new desktop files on a disposable copy of a 0.53 installation in QEMU. We browsed the menu with the keyboard and mouse, opened Calculator and tried all three themes and reduced motion. A command finished while the terminal was hidden. The same shell appeared on another workspace. After `exit` the shortcut opened a new shell. We reassigned the shortcut and increased the display scale. The terminal initially extended past the edge of the screen. After a fix, it fitted on the smaller desktop and kept the session. The [rebuilt 0.55.0 image](image-history.md) later passed the desktop boot test. The [upgrade and recovery trial](#0551--hardware-and-stability) later passed in QEMU. Physical trials remain open.

**Themes and bar trial, 27 December 2026.** On another disposable 0.53 installation we loaded desktop files from the 0.55 package. We tried all three themes, changed colours with Text Editor open, locked and unlocked the session and checked that personal terminal, editor and lock settings survived. We opened Calendar from the clock and the command menu, moved from December to January, muted audio and adjusted its volume with the keyboard. We fixed and retested two issues in the guest. The panel now detects a missing Wi-Fi adapter, and the Control centre scrolls as you tab through it at 640×400. The guest had no Wi-Fi or Bluetooth hardware, so connecting and pairing still need trials.

**Window recording trial, 28 December 2026.** We installed the recorder changes on a disposable 0.55 system in QEMU. A red terminal covered the recorded terminal completely. The original recorder showed red in 172 frames. We decoded all 889 frames from the new recorder and found no red. The video showed the terminal turn blue while covered, then cyan after we moved it from a 100% display to a 200% display and resized it. Closing the terminal saved the MP4 at its original 480 × 300 resolution. We repeated the trial, then stopped a window recording with system sound using the toggle. That video and a separate recording with an emulated microphone both had AAC tracks. Physical audio devices still need a playback check.

**Release trial.** The [0.55.0 upgrade and recovery](image-history.md#earlier-0550-image-and-upgrade-trial) passed in QEMU. Eight hours of automated work on a fresh installation exposed two Files crashes. The [fallback icon fix](image-history.md#files-crash-investigation-on-0551) passed a focused package trial. With the decoder timeout in place, the [rebuilt 0.55.1 image](image-history.md#0551-stability-trial-29-december-2026) passed eight continuous hours in a 2 GiB guest without swap. The 0.54 to 0.55.1 upgrade and recovery also passed in QEMU.

### 0.55.1 · Hardware and stability

**Published as source code.** The 0.55.0 live image includes seven drivers for which the boot image builder could not find some firmware. The warnings describe hardware the image could encounter. They do not identify the devices in the computer that will boot it.

- **Verified in the [28 December image](image-history.md#0551-development-image-28-december-2026).** The live image and desktop package use `linux-firmware-qlogic` from the same Arch snapshot. All 14 files declared by `qla1280`, `qla2xxx`, `bfa` and `qed` are in both the early boot image and the live filesystem. The package list matches the manifest. The ISO is 9.7 MiB below the 2 GiB limit.
- **Package and early boot trial, 29 December 2026.** Rebuilding the 0.55.1 initramfs with the new packages added checksum-verified Adaptec firmware and preserved all 976 kernel modules byte for byte. The three generic firmware warnings are gone. Two notices name the [local files](live.md#build-with-local-firmware) omitted from standard builds for [WD719x and Renesas](licensing.md#western-digital-scsi-firmware). In a private build trial, three test files matched byte for byte in the extracted initramfs and a sample SquashFS filesystem. The [30 December rebuild](image-history.md#0551-combined-image-30-december-2026) passed the firmware checks, encrypted installation, upgrade and rollback in QEMU. Physical controller tests remain open.
- **Implemented and tested with simulated devices.** [Settings → Hardware](settings.md#hardware-diagnostics) and the [qualification report](hardware.md#pci-driver-firmware) distinguish failed load attempts, possibly missing files, drivers attached to devices and unavailable information. Check the results on physical machines.
- **Desktop trials.** See the [0.54 follow-ups](#follow-ups-for-054) for the results and the [installed system checks](hardware.md#desktop-follow-ups-on-the-installed-system) for the remaining hardware and network trials.

**Verified in QEMU.** The live ISO booted and its checksums and temporary signature verified. An encrypted 0.54.0 installation kept its preferences through a signed update to 0.55.1. We booted the checkpoint, restored 0.54.0 and verified the restored system after another restart.

**Still open.** Start [physical qualification](hardware.md) with the AMD desktop. Compare live and installed reports, check a 16 GB machine with an agent running and record which peripherals still need testing. Keep laptop claims open until a laptop passes.

### 0.56 · Agents on the desktop

**Published as source code.** The [Agents panel](mission.md#agents-panel) shows project activity, approvals and guided setup. The [client guide](clients.md) covers T3 Code, Solenta, Codex CLI and Claude Code. The owner installs each client from its publisher and signs in there. Kazeni can check the exported MCP servers locally. A starter prompt checks the connection from inside the client.

- The [desktop bar and console](agent-console.md) show current work and local VM capacity. Press **Super+Shift+A** to toggle the conversation.
- [Local models](local-models.md) recommends a setup based on memory and visible GPUs. Manage the pinned CPU bundle, connect a local API or review [shared model grants](shared-model.md). Larger models require an external inference server.
- [Usage](usage.md) distinguishes observed tokens, estimated spending, budget reservations and reported provider limits. Missing subscription balances stay unknown.
- [Installed help](coding.md#installed-help) exposes versioned guides and session permissions through MCP.

**Trials.** The [0.56.0 trials](image-history.md#0560-development-image-30-december-2026) covered local client connections, approvals, patch review, cleanup, offline inference, desktop controls and recovery from an update. We tested shared access with local test identities. Signed-in client sessions, separate GPU workers and physical PCs remain untested.

### 0.57 · Workspaces and everyday controls

**Published as source code.** Each monitor has its own workspace numbers in the bar, shortcuts and [overview](overview.md). Save workspace names, ordering and layout choices across sign-ins. Dwindle remains the default. Scrolling and floating are available per workspace.

- Use the overview to rearrange windows and workspaces, move windows between displays or close a window. The optional [dock](dock.md) shows pinned and running apps.
- [Arrange or mirror displays](displays.md), keep profiles, adjust [external brightness](settings.md#external-brightness) on supported monitors and turn on [presentation mode](daily-use.md#presentation-mode).
- Choose [default apps](default-apps.md), set [touchpad gestures](gestures.md) and use common copy and paste keys without losing the terminal interrupt.
- [Clipboard history](clipboard.md) has optional images, pins, pause and clear-on-lock controls. Agent desktops have no history.
- [Notifications](notifications.md) group by application and offer keyboard actions and quiet hours. The clock includes timers and reminders. World clocks and weather remain proposals.

**First trial, 30 December 2026.** We loaded the development shell and workspace shortcuts in a disposable 0.56.0 guest with two virtual displays at 100% and 200% scale. Quickshell sometimes announced a new workspace before identifying its display. We fixed a numbering change this caused and retested the shortcuts, the grouped overview and moving a terminal. After disconnecting and reconnecting the second display we could still reach that terminal on the first display.

**Installed 0.57 trial.** On an encrypted system upgraded from 0.56, we switched all three layouts with applications open. Workspace settings, the dock, theme and custom shortcuts survived sign-in. We moved Mission Control and the console between virtual displays at 100% and 200% scale and checked automatic mirror rollback. See the [image history](image-history.md#0570-development-image-31-december-2026) for the builds and remaining hardware checks.

### 0.58 · Capture and voice

**Published as source code.** [Review before sharing](daily-use.md#screenshots) keeps a screenshot in memory until you save or copy it. Crop, redact, annotate with arrows, text and numbered markers, or sample colours. [Window recording](daily-use.md#screen-recording) can use one selected playback stream. Sound remains off by default.

**First desktop trial.** We applied the changed files to an encrypted 0.57 installation in QEMU. The area shortcut and window and monitor reviews opened. Escape and lock discarded the review. Before export we found no new screenshot, clipboard image, history item or notification. After redacting a sample address, the saved and copied PNGs matched. The covered pixels were black and the PNG had no metadata.

The recorded window kept changing under a solid red cover. The decoded video showed only the target. Two players sent 440 Hz and 990 Hz tones to a virtual output. The selected 440 Hz tone was present without the second tone. Closing the selected player produced a warning and silence. Choosing a stream that closed before recording started produced no file.

**More capture tools.** Join scrolling captures, recognise text locally with an optional Tesseract package, add a camera overlay to an isolated window, and export a trimmed MP4. [Desktop dictation](daily-use.md#desktop-dictation) uses Kitsu’s local Whisper model. Direct insertion requires a verified GNOME Text Editor document. Other apps use a reviewed copy. The [Omarchy capture workflow](https://omarchy.org/manual/screenshots-recording/) informed the design.

**[Installed 0.58 trials](image-history.md#0580-development-image-31-december-2026).** We checked screenshot resolution across displays, trimmed a recording and tested dictation with internet access blocked. The encrypted upgrade and rollback passed, as did ten disposable desktops.

**Hardware trials still open.** Physical microphones, webcams, displays and hardware encoders need testing on a PC.

### 0.59 · System reliability

**Published as source code.** The [desktop under load](desktop-pressure.md) uses compressed swap and gives user sessions extra CPU weight and memory protection. Kazeni holds new work under sustained CPU contention, severe memory stalls or critically low available memory. On supported installed desktops, VM and local model processes have their own resource limits. A job that exceeds its limit can fail.

[Restore and undo in Settings](recovery.md#restore-and-undo-in-settings) shows the running checkpoint date and available system and EFI space. It can promote the booted checkpoint, keep the previous system and offer undo after restart if the saved system passes the checks.

**[Image trials, 1 January 2027](image-history.md#0590-development-image-1-january-2027).** On encrypted QEMU disks we resumed interrupted restore, undo and removal. Low space on either the EFI or system partition blocked restore until we freed space. We also upgraded from 0.58.0 and recovered the older system while keeping the latest document. The [hardware report](hardware.md#0590-virtual-hardware) covers power, displays and the read-only Windows preview.

**First trial, 31 December 2026.** We installed 0.58.0 on an encrypted QEMU disk and copied the development files onto it before making a checkpoint. The first attempt timed out waiting for a graphical policy prompt. We switched to the account password dialog used by Firewall and repeated the trial on a fresh copy. After changing files in `/etc` and `/home`, we booted the checkpoint and made it permanent in Settings. On restart the earlier system file and the newer document were present. We chose **Undo restore** in Settings and restarted again. Both files now held their newer contents, the kernel matched its boot file, no services had failed and the updater created another checkpoint. This trial used a healthy previous system.

[Checkpoint management](recovery.md#manage-checkpoints-in-settings) lists recovery points, their EFI file sizes and exclusive Btrfs data when full quota accounting is available. Settings explains which ones must stay and previews removal. The helper rechecks the selection and records progress so an interrupted removal can resume.

**Cleanup trial, 31 December 2026.** On a separate encrypted 0.58.0 installation in QEMU with the development files copied in, we cancelled removal in Settings, then confirmed it and checked that only the older checkpoint disappeared. The updater created another checkpoint. The helper rejected the newest checkpoint and a stale selection. We simulated an error immediately after deleting the older menu entry, restarted and completed removal, recovering 35.7 MiB on the EFI partition. The surviving checkpoint booted with its earlier system file and the latest document in `/home`. Full quota accounting was tested with sample data.

[Private staging](package-source.md#stage-a-release-locally) checks a signed inventory of packages and matching source archives before exposing a release. The updater previews version changes and downgrades before confirmation. The [offline rehearsal](release-key.md#rehearse-a-replacement) covers an expired or lost signing key, a missed replacement and refusal of a replay after revocation.

**Signed update trial, 31 December 2026.** A fresh encrypted 0.58.0 installation in QEMU used two private test builds from `b9a5843`, with trial versions 0.59.0 and 0.59.1. The first used the 10 December Arch packages. We revoked its signing key and marked the second build urgent with the 11 December packages. An unavailable source and a declined preview both left installed packages, active lists and checkpoint counts unchanged. After confirmation and reboot, pacman knew the revocation, all 656 compared packages matched and another update found nothing pending. The 0.59.0 checkpoint booted with the latest document and the original keyboard and locale settings. The second build logged two fakeroot warnings. Package paths, modes and ownership matched across builds and only the expected version and date files changed. These test builds used disposable keys and a local server. No public source is enabled.

The [Windows layout preview](install.md#preview-a-windows-layout) shows existing partitions and a proposed Kazeni EFI and system partition in existing unallocated space. It checks both GPT copies and the kernel layout. Cancelling leaves no disk selected. The only installation option still erases an entire disk.

**[Preview trial](install.md#repeat-the-preview-trial), 31 December 2026.** We booted the 0.58.0 live image with the development Setup files in UEFI QEMU. The original 32 GiB Windows layout had no suitable gap. On a second overlay with 32 GiB added, Setup proposed 2 GiB for EFI and 30 GiB for the system. After Back and Cancel, both test disks had zero writes, zero discards and empty overlays. The first Windows boot check was interrupted by the host. On a fresh layer over the expanded preview result the Windows x64 guest agent answered. No dual-boot installation or physical test was performed.

[Power](settings.md#power) shows the active profile and offers the modes supported by the machine. The lid policy requests suspend when undocked, keeps docked sessions awake and respects the updater's sleep inhibitor. [Display](displays.md) remembers up to 16 confirmed arrangements by enabled monitor set and cancels an unconfirmed change if the set changes. The [scheduler](scheduling.md) accounts for memory guests are already using and capacity they may still need. Mission Control shows the queue position and reason for waiting.

**Settings trial, 31 December 2026.** On a 0.58.0 live QEMU desktop with the development files and a signature-verified power service, Settings switched between Balanced and Battery saver. Performance was unavailable. The updater acquired and released its sleep and shutdown inhibitor. Hyprland restored a second virtual display to the left after reconnection. Removing it during a pending change left the first screen usable and the saved settings unchanged. Automated tests simulated lid close and reopen with and without an external screen. We had no physical laptop for a suspend or wake test.

**[Desktop trials](reliability.md#development-trials--31-december-2026), 31 December 2026.** Ten disposable coding desktops passed. Two trials with a coding session and Linux CI missed the proposed 150 ms typing target. After lowering background CPU priority, the next trial recorded a 125.81 ms 95th percentile with all 24 characters echoed. The queued job resumed automatically. These trials used a 16 GiB limit on a larger shared worker.

**Still proposed**

- Activate a public signed package source after review of key custody, redistribution and urgent maintenance. Qualify the [Secure Boot design](secure-boot.md) and test key replacement and rescue. Keep installation alongside Windows disabled until both systems, their boot files, updates and restore have been tested together on disposable disks.
- Verify power profiles, lid close and resume, dock changes and desktop responsiveness on physical hardware. Publish compatibility results and known problems.

**Open trials.** Test an abrupt power loss, verify both systems still boot after a dual-boot install on a disposable disk, and measure responsiveness on a physical 16 GB host under load.

### 0.60 · Compute pool preview

**Published as source code.** The experimental [compute pool](compute-pool.md) previews or places one Linux coding VM. The controller tries local capacity first. Remote placement needs per-project approval, a pinned worker, a matching commit and a worker grant. The controller checks the model destination, limits and protocol, then ranks eligible workers by GPU preference, free slots and owner order.

Mission Control and the project MCP connection use the same request ID. A pending assignment can wait, expire or be cancelled. After an uncertain handoff the controller checks the original claim before trying another destination. The owner reviews the verified patch. [Manual dispatch](agent-dispatch.md) and [remote fleets](remote-fleet.md) remain available.

**[0.60.0 trials](image-history.md#0600-development-image-1-january-2027).** On one host with two registered peers, retrying after a lost reply produced one worker VM and one verified patch. Cancellation cleaned up the next worker task. Freeing the local slot brought the following task back to the controller. These runs used scripted inference.

**Open two-machine trial.** Give nodes 1 and 2 access to the same test commit. Keep node 1 busy and submit one task through T3 Code. Check that it runs once on node 2 and returns a patch for review on node 1. Repeat with a paused worker, an incompatible version and a lost acknowledgement. Free node 1 and check that the next task can run locally.

**Further experiments.** Evaluate queue priorities, dedicated GPU inference, CI and compilation workers, and a headless installation profile after measuring the first two-machine trial. See [Omarchy provisioning](https://omarchy.org/manual/unattended-installs/) for one approach to repeatable setup.

### 0.61 · Customisation and extensions

**Published as source code.** The [theme gallery and bar editor](settings.md#desktop-profiles) offer a timed preview. A desktop profile can move shell colours, a bundled wallpaper, Kitsu, motion, bar order and dock layout between accounts. Sharing custom keys and applying them are separate choices. The gallery, profile and extension controls have an English and Dutch pilot.

The first [signed widget](extensions.md) shows local job counts with your permission. You can inspect example updates offline, refuse extra permissions, roll back and remove the widget. The [Store](store.md#development-presets) previews optional Python, Rust and JavaScript tool selections.

**[0.61.0 trials](reliability.md#061-desktop-trials).** We checked profile transfer and undo across two accounts and a reboot, refused a widget update requesting clipboard access and rolled back a compatible update. Ten isolated desktops and three paired trials passed under a 16 GiB limit.

**Still open.** Independent publishers, a marketplace, general extension programming interfaces and translations across the full desktop are outside this preview. Hardware measurements and the two-machine compute pool trial remain open.

### 0.62 · Coding when this computer is busy

**Published as source code on 2 January 2027.** [Set up the pool](compute-pool.md#set-up-the-pool-in-mission-control) in Mission Control. Review a coding assignment from the normal launch form, check the project MCP command locally and follow a request through a queued or uncertain handoff. The compute pool stays off by default.

The [same-host rehearsal](pool-trial.md) tested a lost reply, submitting process exit, a paused worker, incompatible workers, a revoked grant, expiry and cancellation. The [desktop measurements](reliability.md#062-desktop-trials) include a missed response target. The controller checks that it has room to supervise new offloads before and after contacting a worker.

**Next trials.** Repeat the [handoff](pool-trial.md) through T3 Code on two independent Linux KVM hosts. Keep placement experimental until this passes. Investigate long launcher waits under host contention. Physical 16 GB testing remains separate.

## 0.51 development preview

The desktop gets what you need every day: [screenshots, media keys, clipboard history, night light and a list of all shortcuts](daily-use.md), and a [file for your own shortcuts](daily-use.md#your-own-shortcuts-and-monitor-settings) that cannot lock you out. The installer and System settings let you [choose your keyboard, time zone and formats](settings.md#keyboard-and-region), also for the prompt that unlocks the disk. The [first start](session.md#first-start) offers a browser.

Kazeni itself now comes in signed packages. An installed system can [move to the next version](package-source.md) together with the packages of Arch, with a recovery entry. There is no public package source yet, so for now you build and sign the packages yourself. Moving from 0.50 needs a new installation.

## 0.50 development preview

Steps and jobs [pass values on](workflows.md#pass-values-between-steps) and have [conditions that are decided during the run](workflows.md#use-expressions), on Linux and Windows. A Linux job can [run its steps in a container](workflows.md#run-the-steps-in-a-container) from an approved image. The [import](actions-compatibility.md) translates all three. The source got a [host check](../README.md#check-your-computer), a [contribution guide](../CONTRIBUTING.md) and a [security policy](../SECURITY.md) for the first public release.

[Live trials](image-history.md) covered these features on real Linux and Windows guests, and the whole installer again. Three agents reviewed the changes. Workflows from public projects, physical computers and a coding agent with a real model on this version remain untested.

systemd 263 warns that a later version will no longer give devices to a group of ordinary users. The live image assigns the disks of a task to the `live` group that way, so this must change before that version arrives.

## 0.49 development preview

Linux jobs can start [service containers](workflows.md#run-service-containers) such as PostgreSQL and Redis. The owner approves each image, a run records its digest, and containers run without root and without a network inside the job's guest. Each Linux job has a [16 GiB disk](ci.md#disk-space-for-linux-jobs) for its checkout, home directory and containers.

[Shared caches](workflows.md#keep-files-between-runs) keep files between runs on Linux and Windows. Only runs that the owner or a push starts can save an entry, and an entry is visible only to commits that build on the one that saved it. An [import](actions-compatibility.md) translates services and `actions/cache`. Action execution remains planned.

[`kazeni ci images setup`](windows.md) builds a Windows runner image from media that the user supplies. A [release check](licensing.md) looks for Windows files, private keys and built images in the source, its history and an ISO, and lists the licence of every package. Kazeni's own code is under GPL-3.0-or-later. The project publishes no ISO yet. Anyone who does must [offer the source of its copyleft packages](licensing.md#if-you-publish-an-iso).

## 0.48 development preview

The [Windows runner](windows.md) passed its first live trials on a Windows Server 2022 evaluation. A script builds that image unattended, optionally with Git, Node.js, Python, .NET, Microsoft C++, GCC, Go and Rust. A second trial used all of them in one offline workflow. The first trial showed that Windows logs appeared only when a step ended, which is fixed.

Native workflows can now set [environment variables](workflows.md#set-environment-variables), [working directories, conditions and time limits](workflows.md#control-individual-steps) for steps, and [pass files between jobs](workflows.md#pass-files-between-jobs) on Linux and Windows. `ci retry --failed` [reuses the successful jobs](ci.md#retry-only-what-failed) of a run. Artifacts can have 32 MiB per file. Live trials exercised these features on real Linux and Windows guests. An [import](actions-compatibility.md) translates GitHub Actions workflows and reports every difference. Service containers and caches followed in 0.49, outputs and run-time conditions in 0.50.

[Objective checks](objectives.md#check-the-result) and [repair checks](repair-verification.md) accept Windows jobs, alone or with Linux jobs. The host [applies the patch](windows.md#check-a-patch) to a private Git index, so the Windows image does not need Git. [Windows images are registered](windows.md#manage-images) by name with a description of their edition, tools and evaluation expiry. An expired, changed or missing image is refused when you plan the work. A live trial on the Windows Server 2022 image repaired a failed Windows check and ran an objective with Windows and Linux jobs.

Two agents reviewed these changes, one for correctness and one for security. Large real projects on Windows, other Windows editions and imports of third-party workflows remain untested.

## 0.47 development preview

[Suspension](suspend.md) checks free space, seals the snapshot before stopping the source guest, and tolerates a stalled QEMU process. The [scheduler](scheduling.md) admits VMs by measured memory, disk and I/O pressure. [Storage](storage.md) shows what Kazeni uses, removes reviewed files and has an optional cleanup policy. An [objective](objectives.md#run-assignments-on-other-workers) can place parallel assignments on registered workers. Headless QEMU processes run in their own namespaces.

Two agents [reviewed the isolation boundaries](isolation-review.md) separately. That is an internal review. An outside audit is still needed. A live trial [opened a GitHub pull request](publication-trials.md) on a disposable private repository. Remote objectives have been tried only with two worker identities on one host. Trials on separate tailnet machines and physical 16 GB reference hardware remain open.

## 0.46.1 recovery follow-up

A disposable host rehearsal exposed a timeout while querying a busy VM during suspension. The worker now reconnects for the read-only migration status query while the transfer is within its existing progress and time limits. It still stops on failed encryption, cancellation, a stall or the overall deadline.

## 0.46 development preview

[Project backlogs](objectives.md#manage-a-project-backlog) preserve pause state and priority alongside approved objectives. A reviewed recovery can use the existing team, a completed export or a confirmed CI result. A new [agent-level spending limit](usage.md#manage-limits-from-the-owner-interfaces) shares accounting with the project limit.

The [reliability harness](reliability.md) measures repeated Linux guest startup, screenshot round trips, cleanup and memory under a 16 GiB scope limit. Physical reference hardware, failure injection under controlled load and independent isolation review remain open. [Publication trials](publication-trials.md) covered a real pull request on a disposable Forgejo server and live read-only GitHub checks. A live GitHub pull request trial still needs a disposable repository.

## 0.45 development preview

[Objectives](objectives.md) now supports a persistent queue, one optional repair after failed Linux CI, automatic local branches on success and separate approval to publish a pull request. The queue checks the project and approved plan again before dispatch. It never automatically repeats an interrupted launch. Cross-host assignment and Windows objective checks remain open.

The live trial uses a scripted model, a simulated Tailscale identity and disposable Linux guests. Tests use simulated GitHub and Forgejo responses for publication. The 0.45 tests did not include live publication or a server reboot.

## 0.44 development preview

[Objectives](objectives.md) coordinates a team against one pinned project revision. The owner can approve a sequence or parallel assignments, optional Linux patch verification and a local pull request draft from Remote Studio. The CLI, HTTP and MCP expose the same actions. A stopped coordinator is reported as interrupted. In this version the owner published the draft manually.

The live test uses a scripted loopback model, a simulated Tailscale identity, three coding guests and a CI guest. Separate trials with a paid model, a physical Mac and a real tailnet are still needed.

## 0.43 development preview

[Remote Studio](remote-studio.md) can remember a browser with the owner's permission. Overview groups sessions across invited projects. Separate Git permissions cover inspection, staging and committing. Owners can authorize a fixed hosted model and review launches through the [Studio interfaces](studio-api.md#remote-development).

The Chromium trial covers reload, project navigation, hosted launch review, staging, unstaging, committing and sign-out. It uses a simulated Tailscale identity. Tests substitute the hosted provider and vault for launch checks. Safari on a Mac, live Serve forwarding, paid provider calls and a provisioned Windows guest still need validation.

## 0.42 development preview

[Remote Studio](remote-studio.md#work-from-a-browser) now supports launching a conversational coding agent on the owner's chosen loopback model, editing tracked files, opening a manual guest terminal and reviewing or applying a finished patch. A browser grant can permit review while reserving application for the host owner. The [owner transports](studio-api.md#remote-development) share the same project operations.

The test path adds `make studio-workbench-live-test` and an optional Chromium session during `make remote-live-test`. These use disposable checkouts and a simulated Tailscale identity. A physical Mac, Safari, a real tailnet connection and hosted model selection in the browser remain outside this trial.

## 0.41 development preview

[Remote Studio](remote-studio.md) brings project switching, local agent chat and interactive guest desktops to the private browser gateway. Each invitation specifies the projects or single task available to a Tailscale login. The owner can manage browser grants through the CLI, HTTP API and MCP.

The browser trial exercises the private gateway with Chromium and a simulated identity. A physical Mac, Safari and an end-to-end Tailscale Serve connection still need validation. Launching a new model-driven agent, editing files and reviewing patches remain local Studio workflows.

## 0.40 development preview

[Standalone Agent Studio](agent-studio.md) opens several Git checkouts in one window. Each project keeps its own task list, editor, guest terminal and selected conversation. [Local model streaming](agent-stream.md) and [two guest panes](studio-split.md) share the existing agent runtime and desktop leases. The [Studio registry](studio-api.md) now has 73 operations. Registered workers retain the same 14 eligible operations.

The test path is `make mission-setup`, `make mission-test`, then `make studio-ops-live-test`, `make boot-test` and, on hosts with room for two concurrent guests, `make studio-split-live-test`. Cross-device session migration, streaming from hosted providers and physical hardware qualification remain open.

## 0.39 development preview

[Agent Studio](agent-studio.md) adds a project conversation library, saved drafts, a parallel team panel and interactive local guest desktops to Studio. Project files and terminal sessions stay in the same window. Three private library operations bring the [Studio registry](studio-api.md) to 69 operations. The 14 operations eligible for registered workers are unchanged.

Run `make mission-test` for the integrated Qt tests. With KVM and the development image, run `make studio-ops-live-test` to check a local conversation, draft persistence across interfaces and desktop takeover and release. Remote library sync, Windows guest validation and multi-host qualification remain open.

## 0.38 development preview

[Agent Command Centre](agent-command-centre.md) combines conversations, read-only desktops, local approvals, CI and explicitly selected worker sessions. The existing Kitsu landing page is now called **Project overview**. The private `command_overview` operation brings the Studio registry to 66 operations. Existing worker grants stay limited to 14 eligible operations.

The test path is `make mission-setup`, `make mission-test` and, with KVM and the development image, `make studio-ops-live-test` followed by `make boot-test`. Cross-host testing, Windows guest validation and physical hardware qualification remain open.

## 0.37 development preview

[Kazeni Connect](connect.md) brings guided worker setup, project registrations, Studio permissions, live activity and client profiles into Mission Control. The 13 administration operations join 52 Studio operations on the CLI, HTTP and MCP interfaces. Admin operations require a separate local opt-in. The 14-operation worker grant list is unchanged.

Run `make connect-live-test` after `make mission-setup` to exercise the loopback worker, MCP discovery and revocation. Importing the profiles into real T3 Code and Solenta installations and testing across two physical tailnet devices remain open.

## 0.36 development preview

The [Studio control plane](studio-api.md) now supports operation filters, single-session clients, an [event stream](studio-events.md) and [explicit remote grants](studio-peer.md) over existing peer connections. Local owners can control a guest desktop under an exclusive lease, respond to pending package requests and read local CI results. The owner interface exposes 52 operations. Workers can grant 14 of them project-wide, with four eligible for a single-session grant. No worker listener starts automatically.

On Linux with KVM, run `make mission-setup` then `make studio-ops-live-test` to exercise a VM, native Studio, a loopback controller with its own certificate and a scripted model. Run `make boot-test` separately. Real multi-host tailnet tests, hosted-provider automation, a graphical grant editor and coverage of the remaining OS controls are still planned.

## 0.35 development preview

[Studio Orchestration](studio.md#orchestrate-sessions) brings local conversations, read-only previews and exported patches together. The [workflow editor](agent-workflows.md) supports editing dependencies directly in the graph. The [Studio operation registry](studio-api.md) supplies HTTP, MCP and CLI clients with the same schemas and permission checks. Run `make mission-setup` and `make studio-ops-live-test` on a KVM host to exercise these interfaces together.

For future Studio features, add the underlying action to the shared registry and exercise it across all three transports. Keep task-scoped permissions separate. The current registry covers the operations listed in the [interface guide](studio-api.md#operations). Extending that coverage to the remaining desktop controls, hosted-provider launches and full remote orchestration is planned. CI and scoped guest control continue to use their existing interfaces.

## 0.34 development preview

[Persistent memory pins](agent-memory.md) preselect owner-reviewed notes for interactive launches in the same checkout. [Workspace sync](workspace-sync.md) lets a registered controller pull one explicitly published version of a workspace name and its notes. The [fleet control centre](fleet-dashboard.md) combines actionable sessions, workflow stages, worker capacity and saved CI activity.

[Remote workflow recovery](remote-workflow.md#automatic-recovery) requires project and run permission. Mission Control checks on opening the project and once a minute while it stays open. Recovery resumes the coordinator from its existing records. It preserves transfer holds and limits repeated failures.

Use `make remote-workflow-live-test` to interrupt a coordinator after a real dispatch, then recover the run, review the hold and check both exports. Use `make shared-model-live-test` to exercise a workspace pull and a pinned memory with a scripted peer model. Both trials use local KVM guests and loopback peers. Multi-host hardware validation, continuous file replication and recovery without an open Mission Control project remain outside this preview.

## 0.33 development preview

The [worker setup wizard](worker-setup.md) verifies project identities before registration. [Remote workflows](remote-workflow.md) coordinate two to six named stages with a shared commit. Each handoff carries the cumulative patch into a fresh VM. Owners can opt into automatic transfers for the reviewed sequence and put future transfers on hold.

[Model routing](shared-model.md#compare-workers-for-a-model) compares selected inference workers without sending a prompt. The owner chooses a route and Kazeni checks it again at launch. [GPU reservations](gpu-scheduling.md) coordinate cooperating sessions under the same host state directory. The [fleet timeline](fleet-dashboard.md) presents saved activity for one project.

Use `make remote-workflow-live-test` and `make shared-model-live-test` on a KVM host for local trials with loopback peers and scripted model replies. Trials across physical machines, model-server device assignment, physical GPU validation, guest GPU passthrough and benchmarks with real inference remain open.

## 0.32 development preview

[Discovery](discovery.md) reads tagged candidates from the local tailnet inventory. Each registration still requires a verified certificate. [GPU scheduling](gpu-scheduling.md) selects worker hosts using reported hardware, with an optional minimum per device. [Shared models](shared-model.md) lets owners manage inference grants, check a registered worker and prefill an agent launch.

[Live topology](fleet-dashboard.md) shows worker lanes, agent sessions and handoffs. [Remote patch handoffs](remote-handoff.md) continue a reviewed export on a second worker at the same base commit. This requires recipient opt-in. The controller checks uncertain delivery before allowing another submission.

The single-host KVM trials use loopback peers and scripted model replies. Multi-host tailnet discovery, physical GPU validation, guest passthrough and real shared inference remain open.

## 0.31 development preview

[Remote fleets](remote-fleet.md) place independent tasks on registered workers with capacity and a grant for the exact commit. The controller saves each dispatch ID before submission and reconciles uncertain delivery. The [Fleet dashboard](fleet-dashboard.md) checks workers on demand or periodically while open. [Remote chat](remote-chat.md) and [shared model requests](shared-model.md) each require explicit permission from the worker owner.

Use `make remote-fleet-live-test` and `make shared-model-live-test` on a KVM host for the single-host loopback trials with scripted model responses. Validation across physical machines, a real shared inference server and long-running network interruptions remains open. Remote tasks return independent patches. Automatic handoffs between remote tasks remain planned.

## 0.30 development preview

[Remote coding agents](agent-dispatch.md) use project-specific worker grants. One reviewed assignment goes to one eligible worker. Each worker manages its own model, VM resources and inbound grants. The controller tracks uncertain submissions and retrieves finished patches. Version 0.31 adds automatic placement for independent tasks. Physical tailnet validation remains open.

[Artifact reuse](artifact-cache.md) is scoped to the controller’s project and requires a fresh worker check. [Repair verification](repair-verification.md) can run an approved local Linux job using an exported text patch. A passing job leaves the decision to apply or publish with the owner. Windows verification, shared storage between controllers and offline reuse of remote artifacts remain outside this preview.

## 0.29 development preview

[Agent Operations](operations.md) brings together current-project sessions, CI failures and resource waits. The [scheduler](scheduling.md) enforces project quotas for new local reservations and limits how often younger jobs can pass an older waiting job. The quotas control reserved capacity within a shared Kazeni state directory. They do not impose operating system limits on unrelated processes or coordinate a cluster.

[Repair proposals](ci-repair.md) are generated locally from selected failed jobs. Launch, patch review, retesting and publishing remain owner decisions. [Desktop performance work](shell-performance.md) covers idle shell polling, launcher setup, capture demand and session history refresh. Hardware benchmarks on the 16 GB reference machine remain open.

## 0.28 development preview

[Studio](studio.md) can prepare local [worktrees](worktree-lifecycle.md) after agent completion and retire untouched ones on an optional timer. When the primary checkout advances, [three-way merge review](studio-merge.md) handles supported text changes. [Forgejo publishing](studio-forgejo.md) can start from an agent export when the remote base still matches the agent's starting revision. Applying edits and publishing are separate owner decisions.

[Failure review](ci-diagnostics.md) uses saved local job logs. Source navigation opens the current project, which can differ from the run commit. [CI output retention](retention.md) covers completed local jobs. Remote log retrieval, storage quotas across projects and unattended merge or publication are outside this preview.

## 0.27 development preview

[Studio](studio.md) can launch agents from independently selected local branch tips. The host verifies the reviewed revision again before dispatch. Agents work in private VMs. The owner can open multiple [reviewed exports](studio-patches.md) in separate Git worktrees and send selected review feedback to a successor. Branch creation and switching are local operations. Worktree changes require a separate commit.

[Fleet collaboration](agent-collaboration.md) adds addressed messages and questions to opt-in team chat. Delivery uses existing model turns, so an agent can finish before a reply arrives. The [live monitor](studio-fleet.md) reads local Linux counters. Remote resource history, automated merging and live Windows validation remain outside this preview.

## 0.26 development preview

[Studio](studio.md) keeps separate editor buffers and shares a single [guest terminal](studio-terminal.md) between the editor dock and the full tab. The [Fleet dashboard](studio-fleet.md) highlights queues and directs the owner to pending questions. [Project memory](agent-memory.md) holds reviewed text outside the checkout. The owner selects which entries to share at each launch.

[Early VM recovery](recovery-agents.md) is opt-in for standalone managed agents and reviewed patch handoffs. It can replace a guest once while the original agent and supervisor remain alive. An accepted command, input or other action closes this recovery window. Later failures still require manual review of any available checkpoint. Unsaved editor text lives in memory and needs an explicit save before closing. Live Windows validation and 16 GB hardware measurements remain open.

## 0.25 development preview

[Studio Home](studio-home.md) brings project status, requests and recent work together. The [task planner](task-planner.md) turns a goal into a draft with an offline splitter or a single model request. The owner reviews the graph, model choices and limits before launch. A fleet can schedule up to six assignments and a lead. The host still runs at most four guests concurrently, subject to resource limits.

[Agent profiles](agent-profiles.md) prefill individual launch forms. [Conversation estimates](usage.md#conversation-estimates) use observed tokens and project rates. [Forgejo publishing](studio-forgejo.md#create-a-pull-request) creates a pull request from an existing branch or a new branch built from supported local commits. Both paths passed a loopback test against Forgejo 17.0.4. Updating existing pull requests, posting reviews, cross-repository publishing and validating a six-assignment fleet on 16 GB hardware remain open.

## 0.24 development preview

[Studio](studio.md) opens a [visual agent workflow editor](agent-workflows.md#edit-the-graph) and supports opt-in fleet chat, direct questions, reviewed patch handoffs and a [persistent interactive Bash terminal](studio-terminal.md). Team notes are delivered at model turns. The owner chooses each successor’s prompt, provider and new budget. The project header, tabs and editor use the Wind palette.

The graph supports two or three assignments plus one lead. Terminal support covers manual Linux guests and a subset of VT controls. Fully compatible terminal emulation, cross-host chats, Windows guest validation and 16 GB hardware measurements remain open.

## 0.23 development preview

[Studio](studio.md) now supports conversations during a coding session and a [guest command terminal](studio-terminal.md) for manual VMs. The [fleet dashboard](studio-fleet.md) brings project sessions, approvals and local CI into one view. Owners can [apply a reviewed text patch](studio-patches.md) to a clean checkout, then [stage files and commit](studio-git.md) locally.

The conversation stays within one VM lease. Interactive terminal programs still require the guest desktop. Publishing a branch, updating a pull request and posting a review to Forgejo remain separate steps. Studio shares Mission Control’s session manager.

## 0.22 development preview

[Studio](studio.md) opens directly from the desktop, restores editor tabs per workspace and shows live agent activity and exported patches. [Forgejo tasks](studio-forgejo.md) require review before launch. The project chooser remembers trusted checkouts on request. The [native desktop viewer](remote.md) reuses one authenticated connection and stops requesting frames when closed. [Per-job CI dispatch](distributed.md) schedules ready jobs on explicitly authorized workers and saves progress for recovery.

Studio still shares Mission Control’s session manager. Full client parity, live Windows runs, network trials between physical workers and 16 GB hardware measurements remain open.

## 0.21 development preview

[Workers](workers.md) can query multiple registered peers, start a manual coding desktop or report, and cancel a session. The [native remote viewer](remote.md) starts read-only and uses an exclusive lease for input. [Studio](studio.md) reads Forgejo issues and pull requests and prepares an owner-reviewed brief. [VM recovery](suspend.md) keeps the sealed snapshot available for a retry if import fails before the guest can run.

The [packaged image](image-history.md#021-development-image-21-december-2026) passed a nested KVM recovery trial across two independent Linux host boots. A separate managed session recovered after a wrong-key attempt and completed without repeating its guest command.

[Hardware reports](hardware.md) record local observations for the qualification checklist. Physical installation, the 16 GB reference workload, a real multi-host tailnet and provisioned Windows testing remain open.

## 0.20 development preview

[Encrypted VM suspension](suspend.md) now supports standalone managed agents. A replacement supervisor can recover a completed snapshot before its original deadline. [Project limits](usage.md#set-a-project-spending-limit) reserve estimated spending across concurrent agents. [Kitsu voice](command-centre.md#use-voice-with-kitsu) uses local tools and an owner-selected dictation model. [Studio](studio.md) opens a project editor and a Git changes view inside Mission Control. The full standalone client remains in stage 9.

The recovery trial stops the sleeping supervisor. A real host reboot, physical installation, hardware audio and GPU coverage, hosted billing reconciliation and Windows image testing remain open.

## 0.19 development preview

[Background scheduling](schedules.md) runs approved projects under the owner's systemd user manager. [Kitsu actions](command-centre.md#act-through-kitsu) require explicit owner confirmation. [Usage](usage.md) combines measured tokens, configured rates and host capacity. [Manual VM suspension](suspend.md) preserves RAM during the current lease. The build now packages a local Quickshell rebuild with the image's Qt version and native apps default to dark controls.

## 0.18 development preview

The [command centre](command-centre.md) brings together agent activity, navigation and conversational Kitsu. The [first-agent guide](first-agent.md) checks host prerequisites before launch. [Scheduled workflows](schedules.md) use the current project's committed HEAD and an explicitly authorized local connection. [Checkout snapshots](session-snapshots.md) let the owner restart interrupted coding work in a separate manual VM.

Always-on scheduling after Mission Control exits, full VM memory restoration, real Windows guest trials and physical hardware qualification remain open.

## 0.17 development preview

[Workspaces](workspaces.md) group a project's sessions and store owner-written notes. [Agent workflows](agent-workflows.md) save two or three assignments, their dependencies and a lead review. The [provider recovery policy](recovery-agents.md) covers temporary rejections before a tool call. Mission Control reuses closed session records and suspends preview reads in graph view.

The workflow editor allows joins. Forks that would reapply a common patch, recursive delegation, automatic memory extraction, a live Windows guest trial and physical 16 GB qualification remain open.

## 0.16 development preview

[Owner-reviewed delegation](mission.md#approve-a-follow-up) lets a standalone coding agent propose one successor. A fresh guest inherits the patch and the original deadline. Owners can also [choose models independently](fleet-models.md) for fleet assignments, inspect [live dependencies](task-graph.md) and review [pending decisions](approvals.md) in one place.

## 0.15 development preview

[Sequential fleets](mission.md#run-a-fleet) pass cumulative patches between fresh guests. [Compare desktops](compare.md) shows two live read-only captures, and [Workers](workers.md) can reserve more capacity for the host desktop. The [pipeline editor](editor.md) saves local drafts and keeps CI execution tied to a committed revision.

In 0.15, the owner defined the entire fleet before launch.

## 0.14 development preview

[Agent commands](commands.md) open project views and launch forms. The [desktop overview](overview.md) uses window positions, icons and titles. [Kitsu](kitsu.md) reacts to the pointer and changes in agent state. The [client handoff](clients.md) tests task scope and tool grants locally. End-to-end sessions driven from the third-party apps, multi-monitor trials and physical hardware qualification remain open.

## 0.13 development preview

[Store](store.md) included an offline gallery, removed in 0.49.1, and a daily featured package. [Desktop notifications](notifications.md#desktop-notification-centre) support actions, history and Do not disturb. [Fleet overview](mission.md#watch-live-desktops) shows recent captures of running sessions in the current project. Setup and [Settings](settings.md) share native controls. Before public distribution, rebuild Quickshell against the shipped Qt version and qualify the desktop on physical machines.

## 0.12 development preview

The [Kazeni greeter](session.md) opens directly on the password field for the installed account. The desktop includes [graphical package management](store.md) for official Arch packages, [persistent appearance preferences and hardware diagnostics](settings.md) and a [Clients page](clients.md) in Mission Control. Third-party clients remain separate downloads with manual MCP import. Physical hardware qualification, live third-party client sessions, an end-to-end network upgrade and a store for third-party extensions remain open.

## 0.11 development preview

[Installation](install.md) now offers LUKS2 with a separate recovery key. Installed systems use [graphical login and locking](session.md) and [system settings](settings.md) with a graphical entry point for the guarded updater. The [Workers page](workers.md) shows resource budgets and project registrations. Qualification still requires physical GPUs and peripherals, a network upgrade rehearsal, suspend testing and measured trials at 16 GB. The EFI partition remains unencrypted. Secure Boot and unattended rollback are future work.

## 0.10 development preview

The [graphical installer](install.md) supports a blank UEFI disk, offline deployment and Kitsu onboarding. [Updates and recovery](recovery.md) cover Arch package upgrades, bootable Btrfs checkpoints and graphics fallback. [Distributed CI](distributed.md) selects one registered worker for a complete manual workflow. The reference tests use disposable guests and local TLS listeners. Physical installations, unattended rollback, signed release channels, independently networked runners and scheduling each job separately remain open.

## First milestone

**Boot an Arch-based Kazeni image, launch one isolated agent and watch its temporary desktop disappear.** This exercises the highest-risk connection between desktop usability, agent execution and safe cleanup before investing in the full shell.

1. Build a minimal reproducible Archiso profile with a versioned manifest, a Kazeni test package and a Hyprland session. Boot it on a disposable UEFI target. Use development signing keys only.
2. Start the local controller and KVM worker on a virtualisation-capable 16 GB reference machine. Capture idle memory and input responsiveness. Verify that the desktop works with the controller stopped.
3. Submit one local Git task through a CLI and expose its state through MCP. Run a deterministic test agent in a fresh guest. Give it a separate checkout and an expiring lease. Verify the process identity and filesystem from outside the guest.
4. Install a package in the guest, open a private desktop, capture a screenshot and take over input. Verify the host package set, clipboard, browser and Git working tree remain unchanged.
5. Export a patch and screenshot, then close the task. Repeat with cancellation, agent crash, controller restart, lost network and an expired lease. Check for abandoned processes, disks, displays, routes and credentials.
6. Repeat under memory pressure. Queue additional work and report why. Record cold and warm start times, peak memory, disk growth, desktop responsiveness and cleanup duration.

**Proposed pass criteria.** A reviewer can reproduce the run from the manifest. The patch applies to its recorded commit. No cross-session access succeeds. Ten consecutive runs finish without orphaned resources. On a healthy worker cleanup completes within 60 seconds of task completion or lease expiry. Report timing distributions and adjust targets only with evidence.

## Sequence after the first milestone

| Stage | Deliverable | Exit demonstration |
| --- | --- | --- |
| 1. Distribution | Graphical and headless installer, signed repository, profiles, updates and recovery | Offline install, encrypted boot, interrupted update, rollback and remote rescue rehearsal |
| 2. Daily desktop | Quickshell surfaces, three themes, settings, launcher, fox and store foundation | Complete a working day without a model, switch themes, restore defaults and navigate with keyboard only |
| 3. Agent runtime | Projects, budgets, guest packages, vault, child tasks, API, CLI, SDK and MCP | Run two isolated agents, cancel a task tree, reject a privilege increase and export a reviewed patch |
| 4. Assistant and clients | Model service, T3 Code, Solenta, project memory and scheduled agents | Verify execution inside guests from both clients, run offline inference, delete indexed memory and deduplicate a scheduled run |
| 5. CI and Forgejo | Independent engine, clean runners, compatibility report, artifacts and debugging | Run a local workflow without GitHub, verify a Forgejo pull request on Linux and Windows, inspect a failure and retry cleanly |
| 6. Private fleet | Worker enrolment, remote web management, networking options and Mac worker support | Pair and revoke a phone, survive a node disconnect and collect a three-platform matrix by commit |
| 7. Ecosystem | Full store, extension SDK, channel promotion, migration tools and self-hosting guides | Publish a signed extension, deny an excessive update, roll back and restore a server from backups |
| 8. Expansion | Dedicated mobile app, ARM64 qualification and optional managed services | Demonstrate a native ARM workload, remote approval and export from a managed deployment to self-hosting |
| 9. Kazeni Studio | First-party development and agent client after the platform is established | Complete the Forgejo issue-to-review journey through documented public interfaces |

Security, accessibility, packaging, offline operation and recovery are tested throughout. Import compatibility expands across stages with public results. A milestone passing a sample workflow does not imply complete GitHub Actions compatibility.

## Release evidence

- **Hardware** — record CPU, RAM, GPU, drivers, firmware and virtualisation. Cover the 16 GB baseline and a dedicated worker. Include machines without supported acceleration and document unavailable functions.
- **Reliability** — exercise power loss, disk pressure, queue recovery, cancellation, expired leases, missing mirrors and worker quarantine. Keep logs free of sensitive values.
- **Security** — run the [containment tests](security.md#containment-tests), independent review of privilege boundaries, release-key recovery and backup restoration. Track unresolved risks and supported versions.
- **Experience** — review installation, shell interactions, display scaling, consent prompts, remote handoff, fox accessibility and full removal of optional services.
- **Distribution** — publish signed release metadata, source and licence inventory, upgrade notes, compatibility results, known issues and a working rescue path.

## Decisions still open

| Before | Decision |
| --- | --- |
| Reference qualification | Choose reference hardware, guest graphics path and boot strategy |
| First public source release | Decide on governance and a private contact for conduct reports. The [licence](licensing.md), [contribution terms](../CONTRIBUTING.md) and [security reporting](../SECURITY.md) are written |
| Public branding | Check trademarks and domains, review the Kitsu name and evaluate the [fox and logo studies](../design/README.md) for production use |
| Stable channel | Decided: Arch packages from one dated archive for each release, a package source under kazenios.org, and a main key that stays offline. a signing key for six months, a daily check for security problems with the owner's approval of each urgent release, and an image for virtual machines that comes with a release. Still open: building the last two, and package redistribution rights |
| Production fleet | Specify supported macOS and Windows images, operational costs, data retention and remote deployment recovery requirements |
| Commercial launch | Publish hosting terms, pricing, service boundaries, data processing details and export guarantees |
