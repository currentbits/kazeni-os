# Distribution, packages and recovery

[Documentation](README.md) · [Desktop](design.md) · [Release gates](roadmap.md)

> This page describes the agreed direction. Many parts of it do not exist yet. The [roadmap](roadmap.md) says what works today.

## Installation media

Build one versioned x86-64 image using [Archiso](https://wiki.archlinux.org/title/Archiso), a pinned package manifest and the Kazeni keyring. Include a live session, graphical installer, rescue console and enough packages for a disconnected base installation. List optional downloads and their size separately. Publish the image, manifest, checksum, detached signature and verification instructions together.

Use one installation engine for the graphical installer, headless console and remote provisioning. It produces a reviewable plan before writing. Record device serial, capacity, existing partitions, selected profile, encryption choice, boot mode, network settings and package sources. Keep credentials outside reusable plans and logs.

- Start with UEFI, GPT and Btrfs. Offer encrypted storage with a tested recovery path. Show how to save recovery material away from the target disk.
- Require explicit confirmation of the exact disk for destructive operations. Recheck device identity immediately before writing. Stop on changed hardware, missing inputs or unreliable power. Preserve diagnostics on failure.
- Keep the root filesystem and package database consistent. Separate user files, project state, guest images and service data from root rollback. Budget free space for snapshots and warn before retention cleanup.
- Verify boot assets, administrator login, network policy and profile services after installation. A Worker requests enrolment. A Server exposes no unauthenticated first-boot setup page.

### Remote installation from existing Linux

Run read-only inventory first. Check authorised access, boot support, storage, network addressing, available rescue console and fallback boot route. Stage a verified installer on separate storage or in a provider rescue environment. Dry-run the plan, show the target identity and require a fresh approval before reboot or disk replacement.

For an in-place replacement, require a verified restorable backup and independent console or rescue access. Test a one-time boot and a connectivity timeout before committing to disk changes. Reconnect using the expected machine identity. If the check fails before erasure, boot the original system. After erasure, use rescue media and backups. Never promise that a snapshot survives repartitioning.

## Dedicated Kazeni repository

Distribute Kazeni packages through signed pacman repositories. Initial candidates include the keyring, mirror list, installer, base profiles, shell, themes, controller, worker, guest tools, CLI, MCP bridge and recovery utilities.

1. Keep reviewed PKGBUILDs, pinned sources, checksums and licences in version control. Build in clean, disposable environments. Record the source revision, dependencies and build logs.
2. Run package, integration, upgrade, boot and recovery checks against a consistent Arch package set. Detect unintended package name collisions. Document any necessary replacements.
3. Isolate signing from the build runners. Sign approved packages and repository databases with scoped release keys. Keep the root key offline. Plan rotation, expiry, revocation and an independently verifiable keyring recovery path.
4. Use [repo-add](https://man.archlinux.org/man/repo-add.8.en) to stage a repository, verify signatures and dependency resolution, then publish an immutable version and atomically advance a channel pointer. Clients enforce trust and reject stale releases except through explicit recovery.
5. Promote the same tested artifacts between channels where possible. Retain prior versions, matching manifests and boot assets for rollback. Pause promotion on failed health checks.

## Update channels

| Channel | Policy | Intended audience |
| --- | --- | --- |
| Stable | Promote a complete tested package set after upgrade and rollback checks | Daily workstations and servers |
| Rolling | Follow Arch more closely with Kazeni compatibility testing | Users who want newer packages |
| Nightly | Publish signed development snapshots with known failures listed | Test machines and contributors |

Treat a release as a complete dependency set. Arch [does not support partial upgrades](https://wiki.archlinux.org/title/System_maintenance#Partial_upgrades_are_unsupported). Stable needs a consistent source for upstream packages as well as Kazeni packages. Prototype mirrored snapshots, storage cost and security update turnaround before promising a cadence. Keep stable security fixes moving independently of feature rollouts.

Preview upgrades and channel changes. Handle downgrades and incompatible state migrations explicitly. Never combine a pinned Kazeni set with arbitrary newer system libraries. Continue to support manual pacman use and report changes that leave the tested configuration.

## Update and restore

Before a managed upgrade, check space, snapshot root, preserve matching kernel, initramfs and EFI boot assets, and back up state requiring migration. Keep the previous boot entry until a successful boot and health check. Test desktop login or server connectivity, package consistency and controller startup. A failed trial boot should return to a known-good entry with a bounded retry count.

A filesystem snapshot alone cannot recover separate boot partitions, deleted disks or incompatible service databases. Provide offline rescue, independent backups and explicit data migration restore procedures. Never roll back personal documents silently. Test interrupted updates, exhausted storage and a failed database migration on disposable machines.

## Store and extensions

| Source | Required experience |
| --- | --- |
| Arch and Kazeni repositories | Show signer, package changes, target and update channel |
| AUR | Show build recipe and source changes, require explicit trust and build in isolation |
| Flatpak and AppImage | Show origin, available integrity checks, permissions and update ownership |
| Models and environment images | Show licence, size, hash, resource estimates and required devices |
| Themes, widgets, MCP servers, skills, CI actions and agents | Publish a versioned manifest, publisher, requested access, compatible API range and removal instructions |

Preview permission changes on update. Deny undeclared access. Run executable extensions out of process where possible. Treat in-process shell code as fully trusted and require an explicit review. Distinguish a verified publisher from a guarantee of safe behaviour. Provide preview, uninstall, revoke and rollback operations with project and user data retention choices.
