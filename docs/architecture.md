# Runtime and interfaces

[Documentation](README.md) · [Security](security.md) · [CI](ci.md)

> This page describes the agreed direction. Many parts of it do not exist yet. The [roadmap](roadmap.md) says what works today.

## Proposed system layout

Start with one local controller and one worker on the same machine. Preserve the same job protocol when a worker moves to a server. Keep each boundary independently testable. These responsibilities can share a process where their privileges permit it.

| Component | Responsibility | Failure behaviour |
| --- | --- | --- |
| Clients | Quickshell, web UI, CLI, SDK, MCP, T3 Code, Solenta and eventually Studio | Disconnecting a client leaves the task under its existing lease |
| Controller | Authenticate, check policy, allocate budgets, schedule tasks and record events | Persist intent before dispatch and reconcile outstanding work on restart |
| Host helper | Perform narrowly defined privileged operations | Reject stale or mismatched authorisations |
| Worker | Create environments, enforce limits, manage displays and clean up | Expire local leases even if disconnected |
| Guest tools | Shell, package install, browser, input, display capture and test adapters | Unhealthy guests are isolated and replaced |
| Storage | Project Git history, run metadata, logs, artifacts and memory | Mark incomplete exports and prevent false success |
| Model service | Local inference, optional remote providers and capacity tracking | Queue or report a missing model within the user's policy |

Start by evaluating Rust with systemd for Linux services, SQLite for single-controller metadata, a content-addressed artifact directory, QEMU/KVM for local guests and rootless Podman for permitted lightweight work. Use native workers where the platform requires them. Use QML for the shell and TypeScript for the web client. Add a shared database only if multi-controller requirements justify it.

## Identity and lifetime

A **project** identifies a repository and its policy. An **agent** is an identity with instructions, memory scope and a budget. A **task** is one attempt to do work. An **environment** belongs to a task and owns its processes, writable disk and private network. A **desktop** is an optional display inside that environment. A **run** groups CI jobs and artifacts for one immutable source revision.

1. Authenticate the requester. Resolve project, source revision, agent, model, tools, network rules and resource limits. Record a request ID for safe retries.
2. Select a compatible worker. Reserve resources before dispatch. Issue an expiring lease bound to the task, worker and attempt number.
3. Clone a verified base image with a disposable writable layer. Provide a private checkout from a Git bundle or scoped fetch. Never mount the host home or a writable shared Git directory into an untrusted guest.
4. Launch the actual agent process inside the environment. Offer tools through a task-scoped broker. A guest package install changes only that environment unless an authorised user promotes a reviewed recipe.
5. On demand start a private compositor or native desktop, browser profile and clipboard. Use the same guest filesystem and processes. On Linux evaluate [headless Hyprland](https://wiki.hypr.land/configuring/extra/virtual-gpu/). Verify graphics support on the worker before placement.
6. Return reviewed outputs through an export service. Keep patches or branches, results, requested screenshots and permitted logs. Check artifact hashes and acknowledge receipt.
7. Revoke sessions and credentials, stop the entire process group or VM, erase disposable storage, detach networking and release reservations. Record cleanup separately from task success.

Use states `queued → provisioning → running → exporting → cleaning → closed`. A waiting approval can pause execution within a bounded lease. Cancellation, crash and expiry must all reach cleanup. Record success, failure, cancellation or expiry as an independent outcome. If export fails, retain encrypted pending outputs for a bounded retry window and shut down the guest. If cleanup fails, quarantine the worker resources and alert the operator.

Standalone Linux coding VMs can move through `running → suspending → suspended → resuming → running`. The current supervisor closes QEMU and releases its slot before it publishes a completed snapshot. On restart only an unexpired, completed [encrypted snapshot](suspend.md) is eligible for owner-initiated recovery. The replacement supervisor takes the same exclusive session lock. A managed agent saves its bounded conversation between turns and reconnects only after the guest is running.

After a restart, compare local resources against outstanding leases. Reject late writes from superseded attempts. Never retry a deployment or other external side effect simply because its response was lost.

## Scheduling and resource budgets

On a 16 GB reference machine begin by reserving 6 GiB for the host, opening one 4 GiB Linux guest and keeping remaining capacity for caches, graphics and inference. These are trial values. Measure usable memory, swap pressure, CPU, disk and GPU usage before admitting work. A Windows VM or a large model may require queuing or another node.

Workers advertise OS, architecture, images, available memory, CPU, disk, GPU, desktop support and trust level. Match mandatory constraints before locality or cache preference. Show why a request is pending. Do not silently downgrade isolation. Idle models may unload, idle desktops close and long-lived agents sleep. Pause new admissions under pressure.

Mission Control 0.8.0 supports [owner-planned fleets](mission.md#run-a-fleet) with one level of child tasks, a shared deadline and a split model-turn budget. Child patches are applied only in a fresh lead VM. The owner chooses the assignments before launch.

In the proposed autonomous workflow, a lead agent can create child tasks with a private checkout and narrower permissions. Reserve each child's share transactionally from the parent's remaining runtime, token, spend, depth and concurrency limits. Cancellation propagates through the tree. A child returns a patch and evidence. The parent reconciles changes and runs integration checks.

## One operation across interfaces

The following example is a proposed contract. The controller authorises the same request regardless of entry point.

| Surface | Open the desktop for task t42 |
| --- | --- |
| Shell or web | Open task, select **Start desktop** |
| CLI | `kazeni desktop create --task t42 --ttl 30m` |
| HTTP | `POST /v1/tasks/t42/desktops` with a request ID and JSON body |
| MCP | `desktop_create` with the same task and lifetime |
| SDK | `client.desktops.create({ task: "t42", ttlSeconds: 1800 })` |

```json
{
  "task": "t42",
  "ttlSeconds": 1800,
  "display": { "width": 1920, "height": 1080 }
}
```

The HTTP path and body must agree. Return an operation ID and status URL, with no reusable desktop password. A duplicate request ID with the same body returns the original operation. Reject different inputs for a reused ID. Cap lifetime at the enclosing lease. Exchange an authorised view request for a short-lived stream session. Input control requires a separate grant.

Publish an OpenAPI description and generate client bindings. Use resumable events with sequence numbers for progress and logs. Provide typed errors for permission denial, missing capabilities, insufficient capacity, expired leases and unsupported options. Bind local calls to a Unix socket identity. Route remote requests through the authenticated gateway.

Initial tool groups cover projects, agents, environments, desktops, packages, CI, artifacts, models, memory, schedules, machines and recovery. Each exposes only operations authorised for the caller. Include screenshot, click, type, drag, scroll, key, inspect, watch and destroy operations for desktops. Use a frame ID and display geometry to reject stale input after a resize.

## Clients, models and continuity

- [T3 Code](https://github.com/pingdotgg/t3code/blob/main/docs/user/tools.md) can provide MCP tools to agent sessions. [Solenta](https://solenta.app/) runs agent CLIs and manages worktrees. Prototype launch adapters for both. When a client cannot redirect execution safely, run its backend or full client in the guest. Verify isolation by inspecting where the shell and child processes run. Track Solenta's Forgejo board support separately.
- Detect CPU and available accelerators. Evaluate llama.cpp or Ollama locally and optional vLLM servers. Show model source, licence, expected memory, tool and vision capabilities. Allow project-level provider selection and local-only mode. Keep inference credentials outside guest images.
- Store personal preferences, reviewed project decisions and private agent notes separately. Record author, source, timestamp, visibility and expiry. Filter by identity before retrieval. Treat recalled content as data. Promotion to a wider scope requires permission. Editing, exporting and deleting memory must cover derived indexes as well as source entries.
- Schedules, signed webhooks and system events create fresh tasks from durable agent definitions. Record timezone, missed-run policy, deduplication key, overlap rule, retries and spending ceiling. Use bounded backoff and an operator-visible pause switch. A sleeping agent retains no guest credentials.
