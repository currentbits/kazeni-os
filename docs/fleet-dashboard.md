# Fleet dashboard

In Mission Control, choose **Workers → Fleet dashboard** or press **Ctrl+K** and search for **Fleet dashboard**. **Remote fleets…** opens the remote dispatch controls.

## Control the project fleet

The dashboard opens on **Control**. The counters show open sessions, sessions that need attention, online remote workers and the VM slots reported free by this host and currently checked remote workers. The slot count excludes stale readings and shows a dash when capacity is unavailable.

**Needs attention** brings together approvals, agent questions, queued or paused sessions, and remote dispatches that need reconciliation or a fresh status check. Open a row to pick up that session or dispatch. **Live sessions** lists other open sessions. **Remote workflow stages** shows the current saved stage of each open workflow, including holds for patch transfers, capacity waits and uncertain deliveries. Choose **Open run** on a stage to review its workflow or manage a transfer.

**Worker capacity** shows the latest worker checks. **Continuous integration** summarizes active and flagged runs in saved project history and shows the latest saved result or progress. **Launch** and **Manage** open the existing agent, dispatch, workflow, worker setup, shared model and [workspace sync](workspace-sync.md) controls. Use the section buttons to see the full views when Control lists only the first few rows.

## Read the topology

**Topology** connects this host to registered workers and each host to its project sessions. Cards show session states, worker health and the latest reported capacity. Click a session card, or focus it with **Tab** and press **Enter** or **Space**, to open the existing session or dispatch view. The graph wraps session cards as the window narrows and scrolls vertically.

Each host lane shows open sessions and up to four closed sessions. Open **Sessions** for the complete list. Select a row and press **Enter** or choose **Open session** or **Open dispatch** to review it. A dispatch associated with a previous registration appears in its own lane.

When project records include local fleet dependencies, delegations, patch restores or remote patch handoffs, **Handoffs** jumps to their directed links. It shows up to six links with room for both open and recently closed destinations. Both ends open the corresponding session or dispatch.

**Worker health** shows this host and the outbound peers registered in **Workers**. VM slots show the scheduler's current forecast for additional Linux VMs alongside existing reservations. CPU shows Kazeni's reserved threads out of the scheduler's CPU budget. Memory shows the amount currently available to the scheduler. Response measures the round trip of the authenticated status request, including worker processing time. Last check uses the controller's local clock. The GPU column shows the detected count and the largest reported amount of VRAM on a single GPU when available. A dash means GPU information was unavailable.

## Follow project activity

Open **Timeline** to see recent activity in time order, newest first. It brings together local session starts and closures, remote dispatches and recorded results, local and remote fleet milestones, delegations and checkout or patch handoffs, and saved CI run activity. Use the activity type and time range menus to narrow the list. Search by event, worker, saved state or ID.

Select an event to see its time, saved state and related IDs. Press **Enter** or choose **Open session** or **Open dispatch** to follow a session event. If both ends of a handoff are still available, **Open source** opens the earlier session.

The view shows up to 250 recent events derived from the current project's local records. The time shown for a remote result is when the controller saved the worker check. Earlier transitions appear when the saved records include their timestamps. Timeline refresh follows the dashboard's local refresh and displays activity labels and IDs. Task text, session titles, patches, logs and credentials stay in their original views or storage.

## Check workers

The dashboard updates from local records while open. Choose **Refresh now** to check registered workers over the network and update known active dispatches. Select **Auto-refresh while open** to repeat those checks 20 seconds after each round. Clearing the checkbox or closing the dashboard stops automatic checks. A request already in progress may finish.

- **Unchecked** means the dashboard has no measurement for the current registration.
- **Stale** means a successful reading is at least one minute old. Its capacity values are from that reading.
- **Offline** means the controller could not complete the status request. A refusal or invalid reply has its own status.
- A removed or replaced registration loses its cached measurements. Select **Refresh now** to include newly added or changed registrations in auto-refresh.

The dashboard uses the existing pinned peer transport. A saved dispatch remains visible after its worker registration changes, with a warning on the row. For uncertain delivery, open the dispatch to reconcile it explicitly.

[Worker registration and permissions](peers.md) · [Remote agent dispatch](agent-dispatch.md)
