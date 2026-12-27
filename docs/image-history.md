# Image history

[Documentation](README.md) · [Install](install.md) · [Changelog](../CHANGELOG.md)

Each entry records one development image of Kazeni OS: its checksum, what was tried with it and what was not. The images were not offered for download, so the checksums are a record and not something you can compare your own build with. A later build contains newer Arch packages. Build your own image with the [live image guide](live.md).

**Devices without checked firmware.** Every build from 0.26 to 0.53.0 reported possible missing firmware for aic94xx, bfa, qed, qla1280, qla2xxx, wd719x and xhci_pci_renesas. These are drivers for storage, network and USB controllers. They have not been tested on physical hardware.

Some entries end with test commands. They describe the versions of that time. Use the current guides instead.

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
