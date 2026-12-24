# Product commitments

[Documentation](README.md) · [Roadmap](roadmap.md)

> This page describes the agreed direction. Many parts of it do not exist yet. The [roadmap](roadmap.md) says what works today.

Kazeni should be comfortable as someone's only computer. An idle installation should work as a normal Arch desktop without running a model, a Git server or an agent. The same core should manage a server with no graphical session.

## One installer, four profiles

| Profile | Experience |
| --- | --- |
| Desktop | Hyprland, an original Quickshell shell, graphical settings, launcher, store and local agent runtime |
| Server | Headless management, local API and optional Forgejo, CI, inference and remote access |
| Worker | Enrol with a controller, advertise capabilities and accept permitted jobs. No personal data by default |
| Custom | Select components and preview dependencies, storage requirements and exposed services |

Start with x86-64 and a 16 GB reference laptop. Scale up to dedicated workers and mixed operating systems. Add ARM64 later after the boot, packaging, guest and hardware support paths are tested. Hyprland is the sole desktop target for the initial distribution.

## What belongs in the platform

- **Kitsu, an assistant with an optional fox companion.** Invoke from anywhere. Inspect the active project, request a plan and act through the same permission system as external clients. The assistant works with local and cloud models.
- **Isolated computers for agents to use.** Agents run on the host. Commands they send to a guest stay in it. Start a shell first. Add a private display when needed. Support simultaneous agents, child agents, temporary administrator access inside guests and explicitly trusted host administration.
- **Open interfaces.** Publish a versioned API, CLI, SDK and MCP tools. Integrate T3 Code and Solenta first. Build Kazeni Studio, the native development client, after the platform works independently.
- **A complete development loop.** Offer Forgejo, independent CI/CD, visual tests and cross-platform workers. A local Git repository is sufficient for a local run.
- **Memory and automation.** Separate personal, project and agent knowledge. Persistent agents can wake on a schedule or event without keeping a desktop alive.
- **One store.** Browse packages, applications, agents, skills, models, MCP servers, desktop themes, widgets, environment templates, CI actions and workflows. Display source, privileges, licence, size and update mechanism.
- **Private remote management.** Start with a responsive web client, including mobile browsers. Later add native mobile notifications, approvals and desktop control.
- **Recoverable Arch.** Keep normal package management, add a dedicated signed Kazeni repository, tested releases, snapshots, rollback and recovery media.

## Ownership and commercial boundaries

The self-hosted edition should include the complete local runtime, orchestration, CI, models, memory, remote management and extension interfaces. No Kazeni account, per-agent licence or subscription should be required. Users supply their own hardware, model files, authorised credentials and rights to third-party software.

A managed offering can sell compute, backups, networking, team administration and support. Keep project files, workflows, memories and configuration exportable. Document what leaves a machine before enabling a hosted integration. Treat telemetry and crash uploads as opt-in.

Offline operation assumes the selected packages, images, actions, toolchains and model files are already cached or imported. Show missing inputs before starting a disconnected job. Never switch to a paid or cloud model silently.

## Three release scenarios

1. **Laptop.** Install Desktop, work locally, delegate a change and keep using the laptop during a test. With memory pressure, queue the next job and explain why.
2. **Home server.** Provision a headless node remotely. Pair a phone, start a scheduled Forgejo maintenance agent and revoke the phone while a session is open.
3. **Mixed fleet.** Submit a single commit to Linux and Windows workers with an optional Mac worker. Inspect one failure, rerun it in a clean environment and publish the results without GitHub.

These scenarios connect the [architecture](architecture.md), [security model](security.md) and [release gates](roadmap.md). A desktop mock-up alone cannot demonstrate them.
