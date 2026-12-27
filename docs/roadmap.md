# Delivery and validation plan

[Documentation](README.md) · [Product commitments](product.md)

The [Mission Control host application](mission.md), [live desktop](live.md) and [local task controller](tasks.md) support [owner-planned fleets](mission.md#run-a-fleet), direct prompt-driven coding agents with local or hosted inference, [MCP coding sessions](coding.md), isolated Git reports, desktop input, two approved offline packages, patch export and automatic shutdown. The [CI preview](ci.md) runs Linux matrices with live logs, verified inputs, artifacts, signed Forgejo events and local HTTP and MCP controls. It can analyse GitHub Actions workflows offline and import the parts it supports. The Windows adapter has passed a live trial on Windows Server 2022. Mission Control 0.9 includes [browser pairing](remote.md), [mutually authenticated workers](peers.md), [credential storage](vault.md), [client exports](clients.md) and [Kitsu notifications](notifications.md). Live multi-host tailnet trials, access review and real client-driven sessions remain open. The first milestone remains open. Work still includes expanding the package policy, isolation review, repeated failure trials and measurements on the 16 GB reference machine. Keep implementation changes small enough to test, document how each demonstration was run and record regressions before promoting a release.

## Where we are · 27 December 2026

**The [first milestone](#first-milestone) is open.** We can boot the desktop, send work to disposable Linux guests, inspect a patch and shut the guests down. The [ten-run Linux trial](reliability.md) passed under a 16 GiB memory ceiling. Cleanup took at most 5.81 seconds against a 60-second target. In 0.47 a suspended desktop also survived a 20-second QEMU stall inside a 6 GiB memory limit, and a rehearsed host restart. The remaining work includes physical 16 GB reference measurements, a wider set of pressure tests and an outside isolation audit.

The [stages](#sequence-after-the-first-milestone) describe exit demonstrations. Several later features are already usable in the preview.

| Stage | Available in development | What still needs proof or implementation |
| --- | --- | --- |
| 1–2 · Distribution and desktop | UEFI image, installer, Hyprland, Quickshell, launcher and Kitsu | A public package source with the real key, recovery drills and physical desktop trials |
| 3–4 · Runtime and clients | Disposable desktops, fleets, patch review, CLI, HTTP and MCP | Outside isolation audit, broader package policy and end-to-end sessions from T3 Code and Solenta |
| 5 · CI and Forgejo | Independent Linux and Windows workflows, GitHub Actions import, artifact handling, Forgejo integration and objective checks | Large real projects on Windows and running third-party actions |
| 6 · Private fleet | Paired browsers, worker links, remote controls and objectives across workers | Real multi-host tailnet, Mac and disconnect trials, then a three-platform matrix |
| 7–8 · Ecosystem and expansion | Planning and early component work | Signed extension lifecycle, native mobile client, ARM64 qualification and managed-service portability |
| 9 · Studio | Native and browser development previews including team objectives | Complete the Forgejo issue-to-review journey using public interfaces |

## Plan for the next releases

This section says for each item whether it works. The [changelog](../CHANGELOG.md) lists what works in each version. The order can change after trials.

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

### Then: the remaining basics · not started

- A firewall that is on by default, screen sharing, USB drives, printing, and screen recording.
- The first trials on a physical desktop computer with an AMD graphics card. Laptop functions such as battery, brightness and closing the lid stay untested until there is a laptop.

### After the basics · not started

1. **Look and feel.** One menu for everything, themes that also reach the terminal, editor and lock screen, panels in the bar, a scratchpad and web apps in their own window.
2. **Agents.** Install a coding agent in one step and connect it to Kazeni's virtual machines, see usage in the bar, pick a local model that fits the computer, and give agents instructions about the system.
3. **Later.** Installing beside Windows, plugins, making a rollback permanent from the desktop, and voice control.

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
