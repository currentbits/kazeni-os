# Changelog

What changed in each version of Kazeni OS, newest first. Versions before 0.50 were development builds that were not published. [Image history](docs/image-history.md) lists the checksum and the trials of each built image. The [roadmap](docs/roadmap.md) describes what is still open.

## 0.62.0

Published as source code on 2 January 2027.

- [Set up the compute pool](docs/compute-pool.md#set-up-the-pool-in-mission-control) in Mission Control and review the worker order, model destinations and limits before enabling placement.
- Open a pool review from a coding assignment. Follow the queue age and last confirmed worker reply under the same request ID.
- [Check a project MCP connection](docs/compute-pool.md#use-a-project-scoped-mcp-client) for T3 Code locally before enabling task tools.
- Wait before starting a new offload if the controller lacks memory or disk space to supervise it. Retry a confirmed refusal after a fresh capacity check while keeping the public request ID.
- [Reinstall the queue widget](docs/extensions.md) after upgrading from 0.61. The old examples expire at 0.62 and the new preview key requires fresh consent.

## 0.61.0

Published as source code on 2 January 2027.

- Try a theme and bar layout for 15 seconds in [Appearance](docs/settings.md#desktop-profiles). Edit a copy of a theme or try the Dusk example.
- Share bar order and dock layout in a desktop profile. Choose separately whether to export or apply custom keys for built-in actions. Undo an import while keeping later edits.
- Inspect the [signed job queue widget](docs/extensions.md) offline. Grant access to local counts, review updates, revoke access, roll back or remove it.
- Choose English or Dutch for the new customisation and extension controls. Your keyboard layout and regional formats stay the same.
- Review dependencies and download sizes for optional Python, Rust and JavaScript tools in [Store → Development](docs/store.md#development-presets).

## 0.60.0

Published as source code on 1 January 2027.

- [Preview placement](docs/compute-pool.md) for a Linux coding task, then enable automatic placement for a reviewed project and commit. Local capacity comes first. The worker owner sets the model and limits.
- Submit, follow and cancel a request in Mission Control or through a separate project MCP connection. A lost reply keeps the request tied to the original worker until its outcome is known.
- Review a patch checked against the approved commit using an isolated Git index. Applying it remains your decision.
- Automatic placement is experimental. A T3 Code trial on two separate Linux KVM machines remains open.

## 0.59.0

Published as source code on 1 January 2027.

- Restore the running checkpoint from [Updates & recovery](docs/recovery.md#restore-and-undo-in-settings). Undo a restore when the previous system passes its checks. Review the space an older checkpoint uses before removing it. Your home folder stays current.
- Review package changes before accepting an update. A [private package source](docs/package-source.md#stage-a-release-locally) can verify the signed file list before making a new release available. There is no public update source.
- [Preview a Windows disk layout](docs/install.md#preview-a-windows-layout) without changing the disk. Installation alongside Windows remains disabled. **Erase the whole disk** destroys the existing system and files.
- Choose a [power profile](docs/settings.md#power) when the computer supports it. Remember monitor placement across reconnections. Reject display changes if the target disappears before confirmation.
- [Protect the desktop under load](docs/desktop-pressure.md) with compressed swap on installed systems, CPU and memory limits for compute jobs in supported logins, and automatic queue holds when CPU or memory pressure is severe.

## 0.58.0

Published as source code on 31 December 2026.

- Open [Review before sharing](docs/daily-use.md#screenshots) to edit a screenshot in memory. Crop, cover private details, draw arrows, add text or numbered markers and sample colours. Save and Copy export only the edited pixels. Escape and screen lock discard the review.
- Choose one playback stream for an [isolated window recording](docs/daily-use.md#screen-recording). If the stream disappears, Kazeni warns you and continues silently.
- Join scrolling screenshots and recognise edited text locally with the optional English OCR package.
- Preview a camera overlay for window recordings. Trim and compress MP4 or MKV recordings into new MP4 files.
- [Dictate offline](docs/daily-use.md#desktop-dictation) into a draft. Confirm insertion in a verified Text Editor document or copy the text yourself.

## 0.57.0

Published as source code on 31 December 2026.

- The bar and number shortcuts use the focused monitor’s workspace numbers. The [overview](docs/overview.md) groups workspaces by display and keeps the selected card in view.
- Give workspaces names and layouts, rearrange or close windows in the overview and enable an optional [dock](docs/dock.md).
- [Display settings](docs/settings.md#displays) offer visual placement, profiles, mirroring with automatic rollback and external brightness on compatible monitors. Presentation mode hides banners, window titles and agent counts.
- Choose [default apps](docs/default-apps.md) and [touchpad gestures](docs/gestures.md). Use **Super+Alt+C/V** to copy and paste in supported applications.
- Pin or delete [clipboard history](docs/clipboard.md) entries, pause capture and opt into image history. Locking clears history by default.
- [Group notifications by app](docs/notifications.md), schedule quiet hours and set timers and reminders from the calendar.

## 0.56.0

Published as source code on 30 December 2026.

- The [Agents panel](docs/mission.md#agents-panel) brings together project activity, approvals and [setup for four coding clients](docs/clients.md). Each export targets one VM. Keyboard and mouse tools and project CI require separate opt-ins.
- Open a [drop-down conversation](docs/agent-console.md) with **Super+Shift+A**. The desktop bar shows tasks, approvals, failures and available VM slots.
- [Local models](docs/local-models.md) checks host resources, manages the optional offline model and connects to loopback servers or approved shared workers.
- [Usage](docs/usage.md) shows reported token counts, spending estimates, project budgets and reported rate limits with reset times.
- The [kazeni_help tool](docs/coding.md#installed-help) reads the guides shipped with the MCP server and reports its permissions.

## 0.55.1

Published as source code on 30 December 2026. This release includes 0.54 and 0.55.

- Files now requests cancellation when a decoder takes more than two seconds to load an image or frame. If GTK cannot decode its own missing-image icon, Files can [draw a placeholder](docs/image-history.md#files-crash-investigation-on-0551) without changing the icon theme.
- [Wake from suspend](docs/image-history.md#virtio-vga-wake-on-installed-0551) brings back the lock screen in QEMU/KVM guests with one active VirtIO VGA display. The resolution may change briefly.
- [Window sharing](docs/daily-use.md#screen-sharing) recovers from failed frames during resizing. Closing a shared window ends its stream without interrupting shares of other windows.
- The desktop package now includes QLogic and Adaptec firmware. The live image builder names the files needed for WD719x and Renesas controllers and supports [private builds with local firmware](docs/live.md#build-with-local-firmware).
- [Settings → Hardware](docs/settings.md#hardware-diagnostics) and the [qualification report](docs/hardware.md#pci-driver-firmware) check for seven families of PCI controllers. A firmware warning during a build does not by itself mean your computer needs a file. The check uses local device and driver information and any matching boot messages you can read.

## 0.55

Published with 0.55.1.

- [Record only the active window](docs/daily-use.md#screen-recording) follows it when you move or resize it. Other windows stay out of the video. Closing the recorded window saves the file.
- The [command menu](docs/daily-use.md#command-menu) on Super+Space has categories for applications, settings, tools and system actions. Ctrl+Tab changes category without clearing your search. Log out and safe drive removal require an explicit selection.
- The [drop-down terminal](docs/daily-use.md#drop-down-terminal) opens with Super+T or from Tools. Hide it while a command runs, then bring back the same session on another workspace.
- [Wind, Orbit and Porcelain](docs/settings.md#appearance) now carry through to new terminals, Text Editor and the lock screen. Notification borders use the theme accent. Personal profiles take precedence.
- Open [Network, Audio and Bluetooth](docs/daily-use.md#bar-controls) from the bar or the Control centre. Click the clock or search for Calendar to browse months. Long window titles leave room for the clock.
- **Super+Shift+N** opens the [Scratchpad](docs/daily-use.md#scratchpad). The note saves locally and stays available between sign-ins.
- [Web apps](docs/daily-use.md#web-apps) adds named sites to the launcher. Each opens in its own window using your Chromium profile.
- [First sign-in](docs/session.md#first-start) shows a shortcut guide and keeps the setup buttons visible on small screens. The command menu shows your position in long lists and lets you clear a search without leaving the category.

## 0.54

Published with 0.55.1.

- Closing Add your apps now stops its network and download size checks. A late answer could cause an error as the window closed.
- Open USB drives and remove them safely from a desktop notification, the Control centre or the launcher.
- Choose a monitor, window or area to share in apps that use the screen sharing portal. The bar shows when a share is active.
- Record the screen with optional sound. Stop from the bar or with Super+Shift+R.
- The [firewall](docs/settings.md#firewall) blocks new connections to programs on a fresh installation. Allow a port from System settings. Updates keep existing access until you choose to turn the firewall on.
- [Printers](docs/settings.md#printers) in System settings adds driverless printers, sets the default and manages waiting jobs. The local print service starts on demand.

## 0.53

This is the first public version after 0.51. It contains everything in 0.52.

- A new installation has [basic apps](docs/daily-use.md#apps-and-default-programs): Chromium as the browser, mpv for video and music, Papers for PDF documents, Xournal++ for notes, Text Editor, Calculator, File Roller for archives and btop. Noto fonts show emoji, Chinese, Japanese and Korean. Installing still needs no network.
- Opening a file in Files uses the right program for web pages, PDF, video, music, pictures, text and archives. Your own choices come first and are never overwritten.
- The first start offers [Add your apps](docs/session.md#first-start): LibreOffice, Thunderbird, GIMP, Kdenlive, OBS Studio, Signal, KeePassXC, Neovim and lazygit are ticked, Obsidian is offered but not ticked. The page shows the download and disk space from pacman's data, and installs everything in one transaction with one password and one recovery entry. It replaces the browser step. The launcher and the Store open it again.
- An update from 0.52 adds no apps. Each account sees Add your apps once after it. Each app can be removed in the Store, and an update does not bring it back.
- Programs that run in a terminal, such as btop and Neovim, open in Terminal from the launcher.
- The Store helper accepts 32 packages in one transaction, and its plan names the disk space that each package needs.
- The Store no longer refuses a package that conflicts only with an older version of a package Kazeni needs. Some apps offered at the first start pull in mdadm, which conflicts with mkinitcpio older than 38, and the Store refused them.
- Chinese, Japanese and Korean text uses the forms of its own language. Before, fontconfig used the Korean forms for all three.
- mpv shows video on computers and virtual machines without graphics acceleration.
- Add your apps suggests system updates first when the package lists are more than three days old, because the mirror no longer has the old versions. Terminal stays open after pacman, so that its result can be read.
- The installer can [erase a used disk](docs/install.md#erase-a-used-disk), for example one with Windows or Linux on it. It shows the model, size and serial number and each partition with its size, label and kind, and asks for a confirmation that names the disk and its serial number. Blank disks still come first, and nothing is selected for you. Installing beside another system is not possible.
- The disk list says why a disk is missing, for example that it is too small, part of a RAID set or a volume over several disks, or the disk that Kazeni runs from.
- Erasing removes old partition tables, file systems, encryption headers and RAID labels, so that nothing of the old system is found again. It is not a secure erase. If the installation stops, the message says whether old partitions are already erased.
- Erasing does not stop halfway when the window closes. A stop waits until the new partition table is written. Before Setup formats, it checks that the kernel uses the new partitions.
- Windows dynamic disks, Storage Spaces and Btrfs seed devices are not offered.
- `scripts/install-test.py --used` installs on a used disk and checks that a second used disk did not change.
- The Store also refuses a package that conflicts with a name that a package of Kazeni only provides, as pacman does.
- `make release-check` fails if the ISO is not smaller than 2 GiB, the limit of GitHub for one file.
- Fixed: the first update of a new installation could keep an old list of the core packages, because the copied list had the date of the image.

## 0.52

Not published by itself. Its changes are part of 0.53.

- A [package source](docs/package-source.md) now names a [tested set](docs/package-source.md#the-tested-set): one version of Kazeni and one day of the archive of Arch. Both move together in one step. One signed release holds the checksums of all package lists, also of the unsigned ones of Arch. The Store and `pacman -Syu` stay inside the set. There is no public package source yet.
- A computer that followed the newest packages of Arch goes back to the tested ones when you add a source. The updater says how many packages go back and saves a recovery entry first. Without a source, everything follows Arch as before.
- `scripts/build-repository` makes a complete directory that any web server can serve, with the source code of each version. It works on a computer that has only a signing key. A small server is included. An unfinished upload leads to "try again later" and changes nothing.
- The updater [keeps the packages of a release on the computer](docs/package-source.md#what-stays-on-the-computer) and checks them there. Pacman installs Kazeni only from that folder and never asks the source. So a source cannot change a release that you use, and it cannot bring another one behind the updater.
- The signing key of a source can be [replaced, renewed and revoked](docs/release-key.md). Each computer takes over the change with its next `sudo kazeni-update`. The main key stays offline and never moves to the computer that builds the source.
- When the signing key of a source ends, the Store and the installed packages keep working, but no update comes until the source has a valid key. Settings, `kazeni-update status` and one notification say so two weeks before. Settings also tells you when the newest release is older than 45 days.
- A source needs an `https://` address. Plain `http://` works only for `localhost` and private addresses. The updater follows no redirect and shows no text that a server wrote.
- The updater refuses a source whose packages replace, provide or conflict with something outside Kazeni.
- An interrupted `sudo kazeni-update source remove` no longer leaves a computer with the packages of one day of Arch and no source. Such a computer would get no security fixes and not say so. The next update finishes the removal and says so. It does not trust the key again.
- The desktop [tells you](docs/package-source.md#the-notice) once when a new release is ready, with a small arrow in the bar. The daily check sends nothing about your computer and installs nothing. Settings shows its result, also when it failed, and has a [switch](docs/settings.md#updates-and-recovery) that turns the check and the notice off.
- The image, Kazeni's packages and Quickshell are built from the packages of one day of Arch, named in `packaging/arch-date`.
- `make iso` [builds from the last commit](docs/live.md) and refuses changed files, or a repository that Git cannot read. `scripts/build-iso --changed` builds a trial image of the files as they are.
- An update to a release that stops in the middle is [repaired](docs/recovery.md#if-an-update-is-interrupted) like any other one, also while packages go back to older versions. The Store installs nothing until then, and the source cannot be changed. If pacman changed nothing, the updater puts the package lists back. A power cut during that does not let the Store install from older lists.
- With a source, the packages of Arch wait for a good release too, because both were tested together. `sudo kazeni-update source remove` follows Arch alone.
- A power cut during an update no longer blocks the next one. The updater and the Store [remove a lock](docs/recovery.md#if-an-update-is-interrupted) that the updater left behind, because no package was being changed then. If pacman itself left its lock, the updater checks the packages and asks before it repairs anything.
- If the [keyring of pacman was made again](docs/recovery.md#after-the-keyring-of-pacman-was-made-again), `sudo kazeni-update` repairs the package list of Kazeni before it does anything else. Until then, pacman refuses its commands on a computer with a source, and the Store says that this update is needed. `sudo kazeni-store-action` in a terminal repairs the list itself.
- With a clock that is behind, a new signing key looks as if it was made in the future. The updater then [names the clock](docs/release-key.md#a-wrong-clock).
- System settings has pages for [shortcuts](docs/settings.md#shortcuts), [keyboard and pointer](docs/settings.md#keyboard-and-pointer) and [startup apps](docs/settings.md#startup-apps). Change a shortcut by pressing the new keys, see what already uses them, and add your own shortcuts for apps and commands.
- Each page of System settings can be found from the launcher. Type for example "display", "touchpad" or "startup apps".
- [Display settings](docs/settings.md#displays) are kept after you confirm them, for the monitor on any port.
- Your choices are kept in [one readable file](docs/settings.md#the-settings-file), `~/.config/kazeni/settings.json`, that updates do not change. A change by hand works at once. A mistake in it skips only the wrong part, and your own `hyprland.lua` still has the last word.
- Apps in `~/.config/autostart` start when you sign in.

## 0.51

- An installed system can [update Kazeni itself](docs/package-source.md) together with the packages of Arch, in one step with one recovery entry. There is no public package source yet. You can build a signed one from the source code and add it to your own computers. Until then the updater, Settings and the Store say that Kazeni itself is not updated.
- The updater refuses a package list from another key, one that is older than the last, and an older version of Kazeni. If no updates are waiting, it makes no checkpoint. Until 0.52, the packages of Arch are still updated if only the source of Kazeni has a problem, such as an expired key.
- An [interrupted update](docs/recovery.md#if-an-update-is-interrupted) is noticed and repaired. Ctrl+C or a closed terminal no longer ends pacman in the middle of a package. After each change the updater checks the packages, the kernel and the boot image before it says that all is well. Sleep and shutdown wait until then. The Store does the same.
- The updater describes [every state](docs/recovery.md#if-an-update-is-interrupted) that an interrupted update can leave behind. A repair can be declined and repeated, and it replaces no files of yours. It keeps the record of a package that it cannot install itself, and tells you what to do.
- The updater and the Store change nothing in a [recovery system](docs/recovery.md#boot-the-previous-system). It shares `/boot` with the main system. The documentation has tested steps to [make a recovery system the main one](docs/recovery.md#make-a-recovery-system-the-main-one).
- The package source also has [Quickshell](docs/package-source.md#quickshell-and-qt) for the current Qt. The updater stops before it installs a Qt series that no available Quickshell was made for.
- New signing keys, longer lifetimes and revocations of a source [arrive when you add it again](docs/release-key.md#renew-the-signing-key).
- The running desktop keeps its own version of the interface during an update, until you sign in again.
- Settings and the Store show the version of Kazeni, where its updates come from and which image virtual machines use.
- Virtual machines work with an older guest image if its [protocol number](docs/package-source.md#the-image-for-virtual-machines) is accepted. Otherwise Kazeni says that a new image is needed. `kazeni-update guest-image` installs one that you built.
- The system names itself Kazeni OS and no longer Arch Linux, for example in `/etc/os-release`, `kazeni doctor` and `fastfetch`.
- Moving from 0.50 to 0.51 needs a new installation. The files of 0.50 do not belong to packages that can be replaced.
- The installer asks for your [keyboard](docs/install.md#keyboard-and-startup). The layout holds everywhere, including the disk unlock prompt. Setup accepts only passphrase characters that you can type there.
- The installer also asks for your time zone and for the formats of dates, numbers and paper. The interface stays in English. The clock synchronises over the network after installation.
- [Keyboard & region](docs/settings.md#keyboard-and-region) in System settings changes all three later. A new keyboard needs the disk passphrase typed with that layout. The new boot image is tested before it replaces the old one, and a change that was cut off is repaired at the next start.
- The [first start](docs/session.md#first-start) offers Firefox or Chromium and makes your choice the default browser.
- New and existing accounts get the folders Documents, Downloads, Music, Pictures and Videos.
- Sign-in and the lock screen show the active keyboard layout.
- Fixed: the desktop did not lock after five minutes without input, because the service for this never started. The service for graphical password prompts did not start either.
- [Take a screenshot](docs/daily-use.md#screenshots) of an area, a window or the whole screen with Print Screen. It is saved, copied and can be opened from the message.
- The [volume, brightness and media keys](docs/daily-use.md#volume-brightness-and-media-keys) work, also while the screen is locked, and show a small indicator. The Control centre has the same controls.
- [Clipboard history](docs/daily-use.md#clipboard-history) on Super+Shift+V. It stays in memory and leaves out what password managers mark as secret.
- [Night light](docs/daily-use.md#night-light) in the Control centre, by hand or from 20:00 to 07:00.
- [All shortcuts](docs/daily-use.md) in one searchable list on Super+F1.
- Workspaces 1 to 9 on the number keys in every keyboard layout. Alt+Tab, Alt+F4, full screen and keys to move a window to another monitor.
- [Your own shortcuts and monitor settings](docs/daily-use.md#your-own-shortcuts-and-monitor-settings) in a file that updates do not change.
- The three wallpapers have 3840 × 2160 pixels and are sharp on high-density screens.
- Thunar shows previews of pictures and videos, and pictures open in Ristretto.
- The launcher finds an entry when every typed word matches, so "theme orbit" works. Whole words come first, so "wind" is the theme.
- Fixed: a mouse pointer that rested on the launcher selected the entry below it. Enter could then run the wrong one, even log you out.
- The keys for the launcher and the other panels no longer start a program first, so the panels open at once.
- Ticked boxes in all windows are clear to see.
- The top bar no longer shows the title of a window on another workspace after you switch to an empty one.
- Fixed: a CI job in a container could fail with "Invalid cache helper response" although all its steps had passed.

## 0.50

- Linux jobs can [run their steps in a container](docs/workflows.md#run-the-steps-in-a-container), such as one with Node.js or a C compiler, from an image that you approve first. The container has no network and works together with services, caches and artifacts.
- Steps can [pass values](docs/workflows.md#pass-values-between-steps) to later steps and to [other jobs](docs/workflows.md#pass-values-between-jobs), set variables and extend `PATH`, on Linux and Windows.
- Jobs and steps can have [conditions that are decided during the run](docs/workflows.md#use-expressions). A job whose condition is false is recorded as skipped.
- [Import](docs/actions-compatibility.md) also translates job and step conditions, outputs, `GITHUB_OUTPUT`, `GITHUB_ENV`, `GITHUB_PATH` and `container`. Values from a run reach a command only through variables, so their text is never run as code.
- An [automatic repair](docs/objectives.md) no longer counts as passed if the check that had failed was skipped in the new run.
- Agent sessions no longer add Python's cache files to a patch, and `git diff` works in the agent's terminal.
- The [README](README.md) starts with what works, what you need and the shortest path to a running desktop, a first agent and a first CI run. The history of versions moved to this file.
- `kazeni doctor`, or `make doctor`, [checks what your computer can build and run](README.md#check-your-computer). It needs only Python, changes nothing and uses no network.
- [Documentation](docs/README.md) has an index for users, operators and developers.
- [Contributing](CONTRIBUTING.md), a [security policy](SECURITY.md) and a [code of conduct](CODE_OF_CONDUCT.md) explain how to take part.
- The desktop no longer shows a red Hyprland warning at the top of the screen after it starts.
- The [website](site/README.md) for [kazenios.org](https://kazenios.org) is part of the source, with a small container that serves it.
- `scripts/check-links.py` checks the links between the documentation pages.

## 0.49

- Kazeni's own code is available under the [GNU GPL, version 3 or later](README.md#licence). Since 0.49.1 the [Store](docs/store.md#icons-and-screenshots) no longer includes pictures from other projects.
- [Run databases and other services](docs/workflows.md#run-service-containers) beside a Linux job, from container images that you approve first. Services run offline inside the job's guest.
- [Keep files between runs](docs/workflows.md#keep-files-between-runs) with shared caches on Linux and Windows. Pull requests and agents' patch checks can use a cache but not change it.
- Each Linux job gets [its own 16 GiB disk](docs/ci.md#disk-space-for-linux-jobs) instead of a small one in memory, and large result files are collected faster.
- [Import](docs/actions-compatibility.md) also translates service containers and `actions/cache`.
- [Build a Windows image](docs/windows.md) from your own Windows ISO with one guided command, `kazeni ci images setup`. Kazeni does not include Windows. See [what a release contains](docs/licensing.md).

## 0.48

- [Run CI on Windows](docs/windows.md). A script builds a Windows Server 2022 evaluation image, optionally with Git, Node.js, Python, .NET, C++, Go and Rust. Windows jobs run offline in disposable guests, beside Linux jobs in the same workflow.
- [Import a GitHub Actions workflow](docs/actions-compatibility.md). The report names each part that was translated, differs or is not supported. The import is refused if an unsupported part would affect the result.
- Workflows can [set environment variables](docs/workflows.md#set-environment-variables), [control steps](docs/workflows.md#control-individual-steps) with conditions and time limits, and [pass files between jobs](docs/workflows.md#pass-files-between-jobs) on both platforms.
- [Retry only the failed jobs](docs/ci.md#retry-only-what-failed) of a run. Successful jobs and their verified files are reused.
- [Check an agent's patch on Windows](docs/windows.md#check-a-patch) through objectives and repair checks.

## 0.47

- [Suspend and restore](docs/suspend.md) wait out a slow or busy host instead of losing the desktop. Kazeni checks free space first and stops the running desktop only after its encrypted snapshot is complete.
- The [scheduler](docs/scheduling.md) starts VMs by measured memory, disk and I/O pressure on your hardware, and shows why a VM is waiting.
- [Review and reclaim disk space](docs/storage.md) left by finished work. Automatic cleanup of regenerable files is off until you enable it. A read-only **Host resources** panel is available in Remote Studio.
- [Send an objective's assignments to registered workers](docs/objectives.md#run-assignments-on-other-workers) over your tailnet and combine the patches in a local guest.
- Headless VMs run in [their own namespaces](docs/isolation-review.md) without access to your home directory, network or host services. Two separate agent reviews checked the VM and remote access boundaries. An outside human audit has not been done.
- [Publish to GitHub](docs/publication-trials.md) after approval. A live trial opened a real pull request on a disposable private repository.

## 0.46.1

- A delayed QEMU status reply during desktop suspension or restore gets a fresh status query. The original memory transfer and its deadlines stay in effect.

## 0.46

- [Manage a persistent project backlog](docs/objectives.md#manage-a-project-backlog) from Remote Studio. Pause dispatch, move an approved item first and review recovery when a coordinator stops.
- [Set project and per-agent spending limits](docs/usage.md#manage-limits-from-the-owner-interfaces). The owner CLI, HTTP API and MCP share price, limit, backlog and recovery operations. A separate browser grant shows spending without granting the ability to change it.
- Run [ten consecutive desktop trials](docs/reliability.md) under a 16 GiB memory ceiling and rehearse a host restart on disposable machines. Exercise the [GitHub and Forgejo adapters](docs/publication-trials.md) against live endpoints.

## 0.45

- [Queue an objective](docs/objectives.md) for up to 24 hours. An optional worker service picks up approved work after a restart. Interrupted teams stay stopped for inspection.
- Allow one repair guest after a failed Linux check. Inspect both CI runs and the repaired export. Optionally create a local branch when checks pass, leaving your checkout untouched.
- Review a separate request to publish the verified changes to an owner-configured GitHub or Forgejo project. The browser, [CLI, HTTP API and MCP](docs/objectives.md#automate-an-objective) all support this flow.

## 0.44

- Open [Objectives](docs/objectives.md) in Remote Studio. Describe the outcome, choose a team and approve the exact plan. Work continues on the Linux host after you close the tab.
- Run two to four assignments in sequence or parallel. A lead agent combines their changes in a separate guest. Follow the team, stop the objective or inspect its exported patch from the same dashboard.
- Optionally run a committed Linux workflow against the combined patch in disposable guests. Review the results and copy a pull request draft before deciding what to publish.
- Use the same [objective operations](docs/objectives.md#automate-an-objective) through the owner CLI, local HTTP API and MCP.

## 0.43

- [Remember a trusted browser](docs/remote-studio.md#reconnect) for up to 30 days when both the owner and browser user opt in. Sign out or revoke the device to end access.
- Open **Overview** in Remote Studio to see which agents need you, filter by project and jump to a conversation.
- [Review local Git changes](docs/remote-studio.md#review-git-changes) from your browser. Read diffs, stage or unstage files and commit with separate permissions. Publishing stays on the host.
- Choose a local, OpenAI or Anthropic model when inviting a browser to launch agents. Hosted keys stay in the worker's [vault](docs/vault.md). The [owner CLI, HTTP and MCP](docs/studio-api.md#remote-development) share the new operations.

## 0.42

- [Launch an agent from your browser](docs/remote-studio.md#work-from-a-browser). Review the model, task, limits and exact commit before the worker creates a coding VM.
- Search tracked files, edit text, review an exported diff and apply it to a clean checkout. Saves and patch application leave the Git index unchanged.
- Open a separate interactive terminal inside a manual coding guest. The native terminal can stay open alongside it.
- Each capability requires explicit permission. Existing invitations keep their original access. The owner can also use the [CLI, HTTP API and MCP](docs/studio-api.md#remote-development).

## 0.41

- Open [Remote Studio](docs/remote-studio.md) in a browser on your Mac. Switch between invited projects, reconnect to running conversations and answer the current turn.
- Watch a guest, confirm a takeover and release control from the same window. With management permission you can launch a manual desktop or Git report at a reviewed commit.
- Issue and revoke invitations through the [Studio CLI, HTTP API or MCP](docs/studio-api.md). Remote access is off by default.

## 0.40

- Open [Agent Studio](docs/agent-studio.md) as a standalone application from **Super+A**. Switch between projects with **Ctrl+K**, keep editors and drafts separate, and return to the last conversation when you reopen a project.
- Watch a [compatible local agent’s reply](docs/agent-stream.md) arrive while it works. The agent waits for the full validated response before running tools.
- Choose [Desktops](docs/studio-split.md) to watch two disposable guests side by side. Swap panes to change which desktop can accept input.
- Read provisional text and administer recent projects through the [Studio CLI, HTTP and MCP](docs/studio-api.md) interfaces.

## 0.39

- Open [Agent Studio](docs/agent-studio.md) from the desktop launcher or with **Ctrl+Alt+A** in Studio. Search project conversations, save drafts, review parallel teams and take control of a local guest.
- Jump to project files and the existing terminal, then return to the same conversation. Closed sessions keep their history and support local notes.
- Use `threads`, `thread` and `update_thread` through the [Studio CLI, HTTP API and MCP](docs/studio-api.md). The conversation library stays on the project owner’s computer.

## 0.38

- Open [Agent Command Centre](docs/agent-command-centre.md) from Mission Control or with **Super+A** on the Kazeni desktop. Follow an agent's conversation and live desktop, answer its current turn or review a pending package request.
- Switch to **CI** to see job results or **Workers** to select a registered computer. A single-session grant lets you follow one remote agent without listing its neighbours.
- Read the same local overview through [HTTP, MCP or the CLI](docs/studio-api.md) with `command_overview`. It requires private access. Existing client profiles retain their operation lists.

## 0.37

- Open [Kazeni Connect](docs/connect.md) from **Workers** or the command palette. Add a worker or controller, review its fingerprint, edit a Studio grant and revoke a device.
- Watch [live activity](docs/connect-activity.md) for the local project or a worker you select. Save and test scoped [T3 Code and Solenta profiles](docs/connect-profiles.md) before importing the settings.
- Use the same controls from [HTTP, MCP and the CLI](docs/studio-api.md). The 13 Connect operations require explicit local admin access. Existing client permissions stay unchanged.

## 0.36

- Give a [registered controller](docs/studio-peer.md) access to selected Studio operations. Limit a grant to one guest for chat, preview and patch review. Revoke it from the worker.
- [Watch session and CI status](docs/studio-events.md) with a resumable cursor. Stream events in a terminal or over HTTP, or poll from MCP.
- Take and release [desktop control](docs/studio-controls.md), approve a pending bundled package, inspect CI results and list workers. The [52 Studio operations](docs/studio-api.md) use the same permission checks in HTTP, MCP and the CLI. Two metadata operations remain available by default.

## 0.35

- Press **Ctrl+9** in [Studio](docs/studio.md#orchestrate-sessions) to follow a conversation, watch the agent's desktop and inspect its exported changes in one view. The **Agent orchestration** command opens this tab directly.
- [Connect workflow assignments](docs/agent-workflows.md#edit-the-graph) with the mouse or keyboard. Follow the arrows to see which patches reach the lead reviewer.
- Use the same 38 [Studio operations over HTTP, MCP or the CLI](docs/studio-api.md). Review launch plans, answer questions, request desktop frames and inspect diffs. The default permissions reveal only session metadata and capacity.

## 0.34

- Pin [project memories](docs/agent-memory.md) for new interactive agent sessions and fleets. Search the library, remove entries for a single launch and review exactly what goes to the models.
- Enable [automatic recovery](docs/remote-workflow.md#automatic-recovery) for selected remote workflows. Mission Control can resume a stopped coordinator while preserving transfer holds and dispatch IDs.
- [Sync a saved workspace](docs/workspace-sync.md) with a registered computer. Compare its name and notes side by side before saving a local copy.
- Open [Fleet dashboard → Control](docs/fleet-dashboard.md) to find sessions waiting for you, follow remote workflow stages and check worker capacity and CI.

## 0.33

- [Set up a worker](docs/worker-setup.md) with a guided certificate check and a connection test.
- [Run a sequence across workers](docs/remote-workflow.md). Review two to six tasks at one commit. Kazeni holds the first patch until you approve automatic transfers.
- [Compare shared models](docs/shared-model.md#compare-workers-for-a-model) by exact grant, available slots, GPU availability and response time. Choose the worker before any prompt leaves the host.
- [Reserve a GPU](docs/gpu-scheduling.md) for a local coding agent or remote assignment. The reservation coordinates Kazeni sessions on the worker host.
- Open [Fleet dashboard → Timeline](docs/fleet-dashboard.md) to trace activity across sessions, dispatches, handoffs, fleets and CI.

## 0.32

- [Discover workers](docs/discovery.md) in your local Tailscale inventory. Confirm the certificate before registration.
- [Prefer or require a GPU](docs/gpu-scheduling.md) when dispatching a task or scheduling a remote fleet. Set a minimum amount of reported memory per device.
- Manage [shared model grants](docs/shared-model.md) in **Workers → Shared models** and open a local agent with the worker’s granted model.
- Follow sessions and handoffs on the live [Fleet dashboard → Topology](docs/fleet-dashboard.md) map.
- [Hand off a reviewed patch](docs/remote-handoff.md) to a different worker. The next agent starts in a fresh VM and exports both sets of changes together.

## 0.31

- Open **Super+A → New remote fleet** to [schedule two to six independent tasks](docs/remote-fleet.md) across registered workers. Review each patch separately.
- [Answer a remote agent](docs/remote-chat.md) in **Conversation** when the worker owner has enabled chat.
- Check capacity, response times and local and remote sessions in the [Fleet dashboard](docs/fleet-dashboard.md). Network checks start when you request a refresh.
- Choose [Shared model](docs/shared-model.md) for a local coding agent to use a model on another machine. The VM stays local. Prompts and tool results can contain project data.

## 0.30

- [Dispatch a coding agent](docs/agent-dispatch.md) from **Workers** or **Ctrl+K → Dispatch agent**. Choose a pool of registered workers, review the commit and task, then check progress and retrieve the patch. The worker owner controls model access and can pause new requests.
- [Verify a repair](docs/repair-verification.md) in a fresh Linux VM after the coding agent finishes. Opt in at launch to rerun the original failed job with the exported patch.
- [Reuse downloaded CI artifacts](docs/artifact-cache.md) across workers, jobs and runs in one project. Inspect or clear the local cache in **Continuous integration → Cache**.
- Filter [Agent Operations](docs/operations.md) with the keyboard and see what to do next when a view is empty. The [Workers](docs/workers.md) page separates peer access from local capacity.

## 0.29

- Open [Agent Operations](docs/operations.md) to answer agent questions, review approvals and investigate failed CI jobs across the current project.
- [Set project quotas](docs/scheduling.md) for running VMs, CPU threads and memory. The scheduler lets smaller jobs use spare capacity and protects older jobs from repeated delays.
- Turn a failed or expired job into a [repair proposal](docs/ci-repair.md). Review the task before launching a separate agent at the failed revision.
- [Reduce idle desktop work](docs/shell-performance.md) with fewer shell file reads, a lighter agent launcher and capture requests that stop when the desktop tab is hidden.

## 0.28

- Opt in to [automatic worktrees](docs/worktree-lifecycle.md) for individual agents or a fleet. Pin work you want to keep and set a cleanup age for untouched results.
- If the checkout has moved on, [resolve conflicting edits](docs/studio-merge.md) in Studio and review the final diff before applying it.
- [Draft a Forgejo pull request](docs/studio-forgejo.md) from a finished agent's export. Review the exact files and authorize publication separately.
- [Review a CI failure](docs/ci-diagnostics.md) from the run or Fleet and open the reported line in Studio.
- [Preview disk savings](docs/retention.md) and choose how long each project keeps CI logs and artifacts.

## 0.27

- Compare [local branches](docs/studio-git.md), create a branch from a selected commit and switch a clean checkout. Launch agents against different branch tips without switching the host.
- Review exported patches in [separate Git worktrees](docs/studio-patches.md). Keep multiple results open while continuing to edit the primary checkout.
- Comment on specific lines, then choose which feedback to include in a [handoff](docs/studio.md#hand-off-an-agent-patch) to another agent.
- Enable [agent collaboration](docs/agent-collaboration.md) for a fleet. Agents can send a note, ask a teammate a question and reply within their existing turns.
- Follow live host CPU, memory and disk usage in [Fleet](docs/studio-fleet.md). Select a running local session to see its VM process measurements.

## 0.26

- [Edit multiple files](docs/studio-editor.md) without losing unsaved changes. Each tab keeps its own cursor and undo history.
- Press **Ctrl+J** to dock the [guest terminal](docs/studio-terminal.md) below the editor. Move between the dock and the full Terminal tab with the same running shell.
- Turn a selected conversation excerpt or final summary into [project memory](docs/agent-memory.md). Review exactly what each new agent or fleet will receive.
- Opt in to [one automatic VM restart](docs/recovery-agents.md) if a managed guest exits before its first action. The assignment keeps its original deadline and remaining turns.
- Filter the [Fleet dashboard](docs/studio-fleet.md) to queued work or requests that need attention. Open an agent question directly from the dashboard.

## 0.25

- Open [Studio Home](docs/studio-home.md) with **Ctrl+0** to see the checkout, recent sessions and requests that need your attention.
- Choose [Plan a task](docs/task-planner.md) to turn a goal into an editable workflow. Split it offline or request a model draft. Review two to six assignments and a lead before launching.
- Save [agent profiles](docs/agent-profiles.md) with instructions, model and limits for individual sessions.
- Follow [token counts and estimated cost](docs/usage.md#conversation-estimates) as agents work. Switch between a private conversation and the whole team.
- [Create a Forgejo pull request](docs/studio-forgejo.md#create-a-pull-request) from an existing branch or publish a short chain of local commits after review.

## 0.24

- Open **Studio → Workflows** to [connect assignments on a graph](docs/agent-workflows.md#edit-the-graph), then review the models, turn budget and deadline before launch.
- Opt in to [team chat](docs/studio.md#work-with-a-team) for shared notes and direct conversations with individual fleet members.
- [Hand off an exported patch](docs/studio.md#hand-off-an-agent-patch) to another agent in a fresh VM without applying the changes locally.
- Keep Bash running in the [interactive terminal](docs/studio-terminal.md). Switch views and return to the same working directory, variables and foreground program.
- Studio uses the desktop’s Wind colours, a compact project header and keyboard-accessible navigation.

## 0.23

- [Talk to a Studio agent](docs/studio.md#work-with-agents) to clarify a task or redirect a model turn before its proposed action runs.
- Use the [integrated terminal](docs/studio-terminal.md) to run Bash commands in a manual coding VM and recall previous commands per session.
- [Review and apply an agent patch](docs/studio-patches.md) to a clean checkout after approving the exact diff. Stage files and create a local commit separately in [Git](docs/studio-git.md).
- Open [Fleet](docs/studio-fleet.md) to find active agents, manual sessions, approvals and local CI jobs for the current project.

## 0.22

- In [Kazeni Studio](docs/studio.md), launch a coding agent, follow its activity and read its exported patch. Open Studio directly from the desktop launcher.
- Turn a [Forgejo issue or pull request](docs/studio-forgejo.md) into an editable task. Review the project, commit and model before launching.
- Return to a [saved project and workspace](docs/workspaces.md) with its last selected session, editor tabs and cursor positions.
- Stream a [worker desktop](docs/remote.md) at up to five captures per second. Take control explicitly and hand input back by closing the viewer.
- [Schedule individual CI jobs](docs/distributed.md) across approved workers. Each worker checks its local workflow, the reviewed commit and available capacity.

## 0.21

- In [Workers](docs/workers.md), check capacity across registered peers, launch a reviewed commit on a worker and cancel individual sessions.
- [Open a remote coding desktop](docs/remote.md#open-a-worker-desktop-in-mission-control) read-only. Take exclusive input with the worker owner's permission and release it back to the agent.
- In [Studio → Forgejo](docs/studio.md#forgejo-issues-and-pull-requests), read issues, pull requests and comments, then copy a task brief for review. Studio contacts Forgejo only after you choose **Load**.
- [Retry a failed VM restore](docs/suspend.md) if it stopped before the guest ran. The original lease still applies.
- Save a [hardware qualification report](docs/hardware.md) from System settings or the command line. Physical testing remains open.

## 0.20

- [Suspend a coding desktop](docs/suspend.md) and resume it on the same host within its lease. The encrypted snapshot survives a supervisor restart. Managed agents continue between model turns.
- Set [project spending limits](docs/usage.md#set-a-project-spending-limit) in **Ctrl+K → Usage**. Agents reserve estimated costs before each request and retry.
- Open [Studio](docs/studio.md) in Mission Control to search project files, edit text and inspect Git changes.
- In **Command centre → Voice**, enable [local English dictation or spoken replies](docs/command-centre.md#use-voice-with-kitsu). Dictation requires a local Whisper model.

## 0.19

- Opt a project into [background schedules](docs/schedules.md#run-while-mission-control-is-closed) to run authorized local workflows after closing Mission Control.
- Type a [Kitsu action](docs/command-centre.md#act-through-kitsu) to review an exact package request, stop a managed agent or cancel a session. Each action needs confirmation.
- [Suspend a manual VM](docs/suspend.md) to release its memory, then resume on the same host before the original lease expires.
- Press **Ctrl+K → Usage** to inspect [VM time, observed model tokens and estimated costs](docs/usage.md). Set your own token prices per model.
- Native applications share dark controls. The ISO rebuilds Quickshell against its Qt libraries and checks the package versions.

## 0.18

- Open [Command centre](docs/command-centre.md) for active sessions, approvals and Kitsu. Ask about jobs and capacity offline, or opt in to a local model for open conversation.
- Follow the [first-agent guide](docs/first-agent.md) to check the host, connect a model and review a first task.
- [Schedule a workflow](docs/schedules.md) once or at a fixed interval while its project is open in Mission Control.
- Review and [restore checkout snapshots](docs/session-snapshots.md) after an interrupted or expired coding VM.
- Use **Super+K → Ask Kitsu** from the owner desktop. The shell's new popup transitions respect Reduce motion.

## 0.17

- Group related sessions in [Workspaces](docs/workspaces.md). Save private project notes and review exactly what each launch will share.
- Design [agent workflows](docs/agent-workflows.md) that let independent assignments run together, pass their changes to another VM and finish with a lead review.
- Follow [automatic recovery](docs/recovery-agents.md) after temporary model errors. Each retry uses the original turn budget and deadline.
- Mission Control reuses unchanged session history and stops loading desktop previews while you inspect the task graph.

## 0.16

- A standalone coding agent can [request a follow-up](docs/mission.md#approve-a-follow-up). Review the task, select a model and set a turn limit before the next VM can start.
- Choose [Agent models](docs/fleet-models.md) in **New fleet** to mix local, on-device and hosted models across assignments.
- Follow dependencies, agent states and handoffs in the [live task graph](docs/task-graph.md).
- Open [Approvals](docs/approvals.md) to review package and delegation requests across the current project.

## 0.15

- Choose **In sequence** in [New fleet](docs/mission.md#run-a-fleet) to pass each assignment’s changes into the next disposable VM. Parallel work remains the default.
- Press **Ctrl+K** in Mission Control and select [Compare desktops](docs/compare.md) to watch two running sessions side by side.
- Open [Edit workflows](docs/editor.md) to connect CI jobs visually, edit steps and validate YAML before committing a draft.
- Choose **Automatic**, **Desktop first** or **Dedicated worker** in [Workers](docs/workers.md). The launch dialog estimates how many VMs can start now.

## 0.14

- **Super+A** opens [agent commands](docs/commands.md). Inside Mission Control use **Ctrl+K** to find project sessions and pending approvals.
- **Super+Tab** shows a [map of workspaces and windows](docs/overview.md). Select a window with Tab and press Enter to focus it.
- **Super+K** opens [Kitsu](docs/kitsu.md). Try **Say hello** or enable Reduce motion in the Control centre.
- [T3 Code and Solenta](docs/clients.md) each have a setup tab, a manual coding session shortcut and a local MCP check. Import the configuration in the client to complete setup.

## 0.13

- Open [Kazeni Store](docs/store.md) to browse a catalogue and inspect an application before installing it.
- Press **Super+N** to read [desktop notifications](docs/notifications.md#desktop-notification-centre), clear history or enable Do not disturb.
- Open [Fleet overview](docs/mission.md#watch-live-desktops) to watch the current project's agent desktops. Select a preview to inspect that session or review a pending approval.
- Choose a wallpaper by its thumbnail in **System settings → Appearance**. Setup, Settings and the lock screen use the Wind palette.
