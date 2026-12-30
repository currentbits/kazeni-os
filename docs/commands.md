# Agent commands

Press **Super+A** on Kazeni or search for **Agent commands** with **Super+Space**. Type to filter, move with the arrow keys, press **Enter** to open an action or **Esc** to dismiss the palette. Search stays on this computer. Only a selected command identifier is passed to Mission Control.

On the owner desktop, choose a local Git project when prompted. Cancel the picker to return to the desktop. Launching work requires a committed revision, a guest ISO and a Linux host with KVM access. The live ISO can open the interface. An installed system includes a copy of the ISO for guest launches.

| Command | What opens |
| --- | --- |
| Agents | [Project activity, approvals and guided setup](mission.md#agents-panel) |
| Agent Studio | [Standalone Studio with project switching, live replies and split desktops](agent-studio.md) |
| Agent Command Centre | [Conversations, desktops, local approvals, CI and registered workers](agent-command-centre.md) |
| Project overview | [Project activity and Kitsu chat](command-centre.md) |
| Agent orchestration | [Studio conversations, live desktops and Git review](studio.md#orchestrate-sessions) |
| Agent operations | [Requests, CI failures and running jobs](operations.md) |
| Resource quotas | [Local VM, CPU and memory limits](scheduling.md) |
| Fleet dashboard | [Worker health and local and remote sessions](fleet-dashboard.md) |
| Kazeni Connect | [Devices, Studio permissions, live activity and client profiles](connect.md) |
| Set up a worker | [Register a worker or controller and test the connection](worker-setup.md) |
| Sync workspaces | [Publish and compare selected workspace notes](workspace-sync.md) |
| Remote workflows | [Review, launch and track sequential tasks on different workers](remote-workflow.md) |
| Discover workers | [Tagged candidates from the local Tailscale inventory](discovery.md) |
| Local models | [Check memory, manage the offline model or connect an API](local-models.md) |
| Shared models | [Manage inference grants and use a worker model](shared-model.md) |
| New remote fleet | [Review assignments and schedule them across workers](remote-fleet.md) |
| Dispatch agent | [Remote worker selection, review and results](agent-dispatch.md) |
| Set up an agent | [Guided first launch](first-agent.md) |
| Schedules | [One-shot and recurring agent workflows](schedules.md) |
| New coding agent | Model, task, time limit and launch review |
| Workspaces | [Session groups and private project notes](workspaces.md) |
| Studio | [Project editor and Git changes](studio.md) |
| Agent workflows | [Reusable teams and patch handoffs](agent-workflows.md) |
| Live desktops | [Fleet overview](mission.md#watch-live-desktops) for this repository |
| Compare desktops | [Two live sessions side by side](compare.md) |
| Task graph | [Live dependencies and agent states](task-graph.md) |
| Approvals | [Package and follow-up requests](approvals.md) |
| New fleet | Parallel or sequential assignments and a lead review |
| New MCP session | A manual desktop setup form |
| Connect T3 Code, Solenta, Codex or Claude Code | The selected [client tab](clients.md) and its session controls |
| Continuous integration | Pipeline plans, runs and artifacts |
| Edit workflows | [Visual CI pipeline editor](editor.md) |
| Usage | [Spending limits, VM time, tokens, prices and host capacity](usage.md) |
| Workers | Host resources, peers and project registrations |
| Kitsu status | [Companion panel](kitsu.md) |
| Desktop overview | [Hyprland window and workspace map](overview.md) |

In a disposable task desktop, **Super+A** offers local Kitsu and overview controls. Pause or resume is available when a coding agent is active. The guest cannot navigate the owner's projects through this menu.

## Inside Mission Control

Use **Ctrl+K** or the shortcut button beside the Kazeni logo. Choose a command for the open project without going through the project picker. Search by session title, ID or state to jump directly to a session. Search for **Approvals** to review pending package and delegation requests.

From the checkout, run `out/mission-venv/bin/python -m kazeni --repo /path/to/project mission --open desktops`. Other targets are `command`, `centre`, `operations`, `quotas`, `connect`, `worker-setup`, `workspace-sync`, `remote-workflow`, `dispatch`, `setup`, `schedules`, `workspaces`, `studio`, `usage`, `workflows`, `graph`, `approvals`, `editor`, `compare`, `agent`, `fleet`, `manual`, `t3`, `solenta`, `workers` and `ci`. The installed shortcut `kazeni-mission --open t3` prompts for a project and opens the T3 Code tab. Opening a form never submits a task.
