# Worker management and resource-aware scheduling

Mission Control shows capacity on the owner desktop and on registered Kazeni workers. Use the same page to review a manual VM launch, view a running remote desktop or request cancellation.

## Workers page in Mission Control

[Discover workers](discovery.md) · [GPU placement](gpu-scheduling.md) · [Shared models](shared-model.md) · [Cross-machine handoffs](remote-handoff.md)

Choose **Workers** in the Mission Control sidebar.

- **Peers** lists every registration in the project's private registry. Select a row to inspect its SHA-256 pin and permissions. Workers have a Tailscale IPv4 address. Clients are inbound registrations.
- **Local capacity** shows how many additional Linux guests can start, how much memory and CPU the VMs reserve, and why any sessions are waiting. Change the scheduling profile here.

Opening the page and its periodic updates use the local registry, scheduler and task records. Worker status is fetched when you click **Refresh workers** or **Probe selected**.

### Dispatch a coding agent

Open the [Fleet dashboard](fleet-dashboard.md) to compare workers and inspect sessions. Select **Remote fleets…** to review [multiple tasks](remote-fleet.md). [Remote chat](remote-chat.md) is optional for agent grants. [Shared inference](shared-model.md) is a separate permission for sending model requests without launching a worker VM.

Choose **Dispatch agent** to check available capacity and send a task to one eligible worker in a selected pool. See [agent grants and remote patch review](agent-dispatch.md). Worker owners can pause intake under **This worker** without interrupting existing sessions.

### Refresh and manage remote sessions

1. [Register both endpoints and start the listener](peers.md). On the worker, grant this controller `manage` for launch and cancellation, and `view` for desktop frames. Input requires a separate `control` grant.
2. Click **Refresh workers** to check all outbound workers, up to four at a time, or select a worker and click **Probe selected**. The registration list shows the latest VM slot count or error for each worker.
3. Select a worker to see its capacity, up to 40 recent sessions, and waiting reasons for queued sessions. The sessions belong to the project served by that worker's listener. Figures represent the last successful check.

- **Launch VM…** reviews the worker, address, project, certificate pin and full commit. Choose **Manual coding** or **Git report**, then click **Launch VM**. The worker starts a 15-minute VM using its own checkout and image. The exact commit must still be the worker's HEAD when it processes the request.
- **Open desktop** opens a running standalone coding session from the selected worker. The worker checks its current grants when it receives each request.
- **Cancel session…** reviews the worker and exact session ID before sending a cancellation request. Cancel fleet sessions with their local owner on the worker.

Refresh after a launch or cancellation to see the new state. If the connection drops before you receive confirmation, check the worker's sessions before trying again.

### Change registrations

- **Register…** needs a PEM public certificate, its verified SHA-256 fingerprint and an optional Tailscale IPv4 address. Confirm the fingerprint with the peer out of band. Inbound `control` requires `view`.
- **Revoke…** shows the pin and CI grant that will be removed. Retype the exact peer name. Existing remote sessions continue on the worker.

The page uses the same pinned, mutually authenticated transport as `kazeni peers …`. A status result and any action based on it are tied to the selected worker's certificate and endpoint.

## Scheduling profiles

| Profile | Host reserve | Concurrent VMs on a reference 16 GB host |
| --- | --- | --- |
| Automatic (default) | 6 GiB for the desktop and controller | Up to two with about 15.5 GiB `MemTotal` |
| Desktop first | 6 GiB for the desktop and controller | One VM at a time |
| Dedicated worker | 1 GiB for the controller | Up to four with sufficient free memory and CPU threads |

Every profile keeps an additional 1 GiB of live memory headroom. The selected profile is saved in the private Kazeni state directory and applies across every project that shares it. Changes take effect for the next reservation attempt. Existing sessions keep running, and new sessions wait if they would exceed the new limit. The Fleet launch form estimates how many children can start together using their selected provider. The lead starts after the children finish.

## Cross-repository reservation budget

Projects sharing a state directory also share the scheduler’s allocation files. The smallest applicable limit determines the number of concurrent VMs.

1. `MAX_VMS` (4).
2. `KAZENI_MAX_VMS`, if set to a value from 1 to 4. A lower value set by a running client still applies until its reservation ends.
3. The **memory budget** depends on the profile and any cgroup limits.
   - On the host, use `(MemTotal − profile reserve − 1 GiB headroom) ÷ 3 GiB` per Linux guest.
   - If the controller runs in a memory-limited cgroup (the tightest `memory.max` up the hierarchy), use `(limit − 1 GiB controller − 1 GiB headroom) ÷ 3 GiB`.
   - Round down and use the tighter limit, with a minimum of one slot for admitting a guest that passes the live checks.
4. The **Desktop first** profile limits concurrency to one VM.

Every admission check still requires live memory for the new VM, plus any on-device model, plus 1 GiB headroom, on top of the unspent part of existing reservations. Inside a limited cgroup, "available" is the minimum of `MemAvailable` and the free memory (`memory.max − memory.current`) in each limited ancestor and the current group. The CPU check uses the affinity mask, capped by the cgroup `cpu.max` quota rounded up. Windows guests still reserve 4 GiB and on-device models 3 GiB plus 3 threads.

When a VM is already reserved, the sum of all reservations including the new request must also fit the budget. A first VM must pass the live memory and CPU checks even when the budget would otherwise allow zero guests. Kazeni reads `/proc` and `/sys/fs/cgroup` to make this decision. The forecast reflects current conditions and can change before a VM acquires its reservation.

## Limitations

- Manual VM actions use one explicitly selected worker. [Agent dispatch](agent-dispatch.md) chooses a worker from a reviewed pool for one coding task. [Distributed CI](distributed.md) uses separate grants for whole workflows or individual jobs.
- The 16 GB scheduling scenarios use simulated memory and CPU figures. The [roadmap](roadmap.md) tracks physical reference-hardware and live tailnet trials.
- Only cgroup v2 is read. cgroup v1 limits are ignored.
