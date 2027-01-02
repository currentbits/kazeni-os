# Kazeni OS documentation

New here? Start with the [README](../README.md). It has the host check and the shortest path to a running desktop, a first agent and a first CI run.

A few pages describe plans and not finished features. They are listed under [Design and plans](#design-and-plans).

## For users

### The desktop

- [Live image](live.md): build it, start it, keyboard shortcuts
- [Everyday keys and tools](daily-use.md): shortcuts, screenshots, clipboard history, night light and your own settings
- [Display arrangements](displays.md), [dock](dock.md), [default apps](default-apps.md), [touchpad gestures](gestures.md) and [clipboard privacy](clipboard.md)
- [Install](install.md), [sign in and lock](session.md), [system settings](settings.md), [updates and recovery](recovery.md), [package source](package-source.md)
- [Desktop profiles and bar](settings.md#desktop-profiles), [signed widgets](extensions.md)
- [Kazeni Store](store.md), [notifications](notifications.md), [window overview](overview.md), [agent commands](commands.md), [Kitsu, the desktop fox](kitsu.md)

### A first agent

- [First agent guide](first-agent.md): from the host check to a launched agent
- [Mission Control](mission.md): the main window, sessions, teams and approvals
- [Connect your own agent over MCP](coding.md) or [set up T3 Code, Solenta, Codex or Claude Code](clients.md)
- [Local models](local-models.md), [desktop indicators and the drop-down console](agent-console.md), [usage and project spending](usage.md)
- [Report task](tasks.md): the smallest example, without a model
- [Suspend and resume](suspend.md), [recover an interrupted session](session-snapshots.md), [recover a managed agent](recovery-agents.md)

### Agents in Mission Control

- [Project overview and Kitsu chat](command-centre.md), [Agent Operations](operations.md), [approvals](approvals.md), [compare desktops](compare.md)
- [Agent Command Centre](agent-command-centre.md) with its [sessions](command-session.md), [approvals](command-inbox.md) and [CI](command-ci.md)
- [Workspaces](workspaces.md), [agent memory](agent-memory.md), [agent profiles](agent-profiles.md)
- [Plan a task](task-planner.md), [agent workflows](agent-workflows.md), [models for a fleet](fleet-models.md), [task graph](task-graph.md), [agent collaboration](agent-collaboration.md)
- [Schedules](schedules.md), [usage and spending limits](usage.md)

### Studio

- [Studio](studio.md): files, Git, agents and patches in one place. [Home](studio-home.md), [editor](studio-editor.md), [Git](studio-git.md), [guest terminal](studio-terminal.md), [fleet](studio-fleet.md)
- [Agent Studio](agent-studio.md): conversations with [desktops](agent-studio-desktop.md) and [teams](agent-studio-team.md), [split desktops](studio-split.md), [live replies](agent-stream.md), [recent projects](studio-projects.md), [conversation library](studio-threads.md)
- [Review patches](studio-patches.md), [merge onto newer commits](studio-merge.md), [automatic worktrees](worktree-lifecycle.md)
- [Forgejo issues and pull requests](studio-forgejo.md)
- [Remote Studio](remote-studio.md): use a browser on another computer
- [Objectives](objectives.md): a team, its checks, an optional repair and a branch or pull request

### CI

- [CI guide](ci.md) and [workflow reference](workflows.md)
- [Import GitHub Actions](actions-compatibility.md), [workflow editor](editor.md)
- [Read a failure](ci-diagnostics.md), [propose a repair](ci-repair.md), [verify a repair](repair-verification.md)

## For operators

### One computer

- [Security and remote access](security.md), [isolation review](isolation-review.md)
- [Workers and capacity](workers.md), [scheduling and quotas](scheduling.md), [desktop under load](desktop-pressure.md), [storage](storage.md), [CI retention](retention.md)
- [Vault for provider keys](vault.md)
- [Windows CI images](windows.md)
- [Forgejo connector](forgejo.md)

### Several computers

- [Private Mission Control](remote.md) through Tailscale
- [Set up a worker](worker-setup.md), [discover workers](discovery.md), [register a worker](peers.md)
- [Kazeni Connect](connect.md): [devices](connect-devices.md), [activity](connect-activity.md), [client profiles](connect-profiles.md)
- [Run a coding task on the compute pool](compute-pool.md) (experimental)
- [Test handoff and recovery on two Linux hosts](pool-trial.md)
- [Fleet dashboard](fleet-dashboard.md), [dispatch an agent](agent-dispatch.md), [remote fleets](remote-fleet.md), [remote workflows](remote-workflow.md), [talk to a remote agent](remote-chat.md), [hand off a patch](remote-handoff.md)
- [Distributed CI](distributed.md), [artifact cache](artifact-cache.md)
- [Share a model](shared-model.md), [choose workers by GPU](gpu-scheduling.md), [sync workspaces](workspace-sync.md)

## For developers

- [Contributing](../CONTRIBUTING.md): set up, test and send a change
- [CI interfaces](ci-api.md): HTTP and MCP
- [Studio interfaces](studio-api.md): operations over HTTP, MCP and the command line, with [events](studio-events.md), [desktop controls](studio-controls.md) and [access for another controller](studio-peer.md)
- [Desktop shell](../desktop/quickshell/README.md) and its [performance](shell-performance.md)

### Trials and releases

- [Hardware qualification](hardware.md): test a physical computer. Reports are very welcome
- [Reliability trials](reliability.md), [publication trials](publication-trials.md), [image history](image-history.md)
- [Licensing and redistribution](licensing.md): what a release contains
- [Release key](release-key.md): make, renew and revoke the key of a package source for others
- [Changelog](../CHANGELOG.md)

### Design and plans

These pages describe the agreed direction. Resource budgets, names and release gates in them are proposals to test, and many parts do not exist yet. The [roadmap](roadmap.md) says what works today.

- [Product](product.md), [architecture](architecture.md), [desktop and design](design.md), [distribution](distribution.md)
- [Secure Boot proposal](secure-boot.md) for signing, key replacement and rescue
- [Roadmap](roadmap.md) with the [first milestone](roadmap.md#first-milestone)
- [Design studies](../design/README.md)
