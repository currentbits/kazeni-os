# VM scheduling and project quotas

[Documentation](README.md) · [Workers](workers.md) · [Delivery plan](roadmap.md)

Each Kazeni supervisor waits for a VM reservation before it boots a guest. This applies to agents, reports, fleet members and Linux or Windows CI jobs. All repositories that share the private state directory (`$XDG_STATE_HOME/kazeni`) are admitted by a single scheduler. While a job waits, its session shows the reason.

## Admission checks

The checks run in this order. Each one runs under the same scheduler lock as the existing reservations.

1. **Project quota.** This check applies only when the owner has set a quota (see below).
2. **Host capacity and pressure.**
   - the VM slot limit from the profile, host memory budget, cgroup and `KAZENI_MAX_VMS`
   - CPU capacity from processor affinity and effective cgroup v2 quotas
   - measured guest memory and remaining reservations under the budget ceiling
   - live available memory, including headroom and the unspent part of running reservations
   - free space on the filesystem containing the state directory: 4 GiB for a Linux desktop, 17 GiB for a Linux CI job, 8 GiB for a Windows guest and 512 MiB to resume a suspended desktop. Space that running Linux CI jobs may still write to their 16 GiB disks does not count as free
   - CPU, memory and I/O pressure, including emergency memory headroom
3. **Queue order.** Older waiting jobs go first.

| Job | Memory reserved | CPU threads |
|---|---|---|
| Linux agent, report or CI job | 3072 MiB | 2 |
| Windows CI job | 4096 MiB | 2 |
| On-device model (added to the guest) | +3072 MiB | +3 |

The automatic, desktop-first and dedicated profiles keep their existing host reserves and slot caps. The host budget subtracts Linux's `Shmem` (including tmpfs) from physical RAM before sizing slots. Live admission uses `MemAvailable`, which already reflects shared memory, and the available cgroup memory when limited. Inactive page cache in the cgroup counts as available, because the kernel drops it when memory is needed. The usual 1 GiB of headroom becomes 2 GiB when the host reports zero total or free swap. Swap never adds to the guest budget. `MAX_VMS` and `KAZENI_MAX_VMS` remain upper bounds.

The scheduler reads the anonymous resident memory of each running QEMU process. For the live free-memory check it charges only the part of the VM reservation the process has yet to use, because the resident pages already lower available memory. For the budget ceiling it adds measured resident memory to those remaining commitments, so a QEMU process that grows above its VM reservation can hold new admissions. That excess never offsets a different guest or the separate model reservation. When QEMU is starting, restarting or its memory cannot be read, it keeps its full reservation.

The tightest CPU quota across the cgroup hierarchy caps the CPUs reported by affinity. The scheduler rounds fractional quotas down, with room for one standard guest on quotas between one and two CPUs when affinity allows it. Automatic and desktop-first profiles set aside one CPU thread when at least four are available. An otherwise idle scheduler can admit a single job that fits within the full CPU capacity. Dedicated workers use the full capacity for concurrent reservations.

On automatic and desktop-first hosts, a new headless supervisor sets its Linux nice value to 5 if it started below 5. QEMU and its CPU threads inherit that value. This gives desktop applications a larger share of CPU time when they compete with background jobs. It leaves idle CPU capacity available to those jobs. A visible VM window or a dedicated worker keeps its inherited priority. Changing the profile affects new supervisors.

## Host pressure

Linux Pressure Stall Information (PSI) reports the percentage of time at least one task was stalled (`some`) or all non-idle tasks were stalled (`full`). Either row can trigger a hold when **both** its 10-second and 60-second averages reach the threshold.

| Resource | `full` | `some` |
|---|---:|---:|
| Memory | 2% | 10% |
| I/O | 5% | 20% |
| CPU | — | 20% |

Memory stalls get lower thresholds because even brief reclaim stalls can make the desktop unresponsive. Higher I/O thresholds leave room for normal write bursts. The scheduler checks host PSI and, for CPU and memory, the scheduler's cgroup v2 and its ancestors. Both entry averages must come from the same row and scope. A triggered resource stays held until the two averages are below half their corresponding threshold in every available row. Missing or unreadable PSI is unknown and supplies no stall signal.

Severe memory pressure also holds admission when the 10-second average alone reaches 5% `full` or 25% `some`. It clears when both short averages fall below half those thresholds in the available readings. Available memory below 512 MiB on the host or within the tightest cgroup headroom triggers an emergency hold. All available headroom readings must reach 768 MiB to clear it. This check is independent of swap and uses the same reclaimable inactive file cache estimate as the live cgroup memory check.

After 60 seconds with no active VM reservations and only ordinary memory or I/O pressure, the scheduler can admit one VM through the usual disk, memory, CPU, quota and queue checks. Starting a VM consumes that exception. Sustained CPU pressure, severe memory pressure and emergency memory headroom require recovery before admission, even on an idle scheduler. The disk floor leaves room for source archives, logs and initial Windows overlay growth. A suspended desktop holds a snapshot of several GiB that is deleted once it resumes, so it uses the lower floor. The [restore check](suspend.md) still measures the space it needs. Pressure and low disk space affect new reservations only.

## Queue order and backfill

Each waiting supervisor holds a locked ticket file in the state directory. When a worker exits, its ticket disappears, the same way an allocation does. A job that would fit can still wait:

- **An older job would use the capacity first.** The session reports "Waiting for 1 older queued job to start first". The older job's supervisor claims the capacity on its next poll, within about 0.3 seconds.
- **Backfill is bounded.** A smaller job can start ahead of an older job that cannot fit yet. For example, a Linux job can pass a Windows job that is waiting for 5 GiB. This works only while the older job has waited less than 5 minutes and has been passed fewer than 3 times. After either limit, capacity is held for it. Younger jobs then report "Holding capacity for an older Windows CI job (waiting 6 min)".
- **Quota waits never block other projects.** A job that is waiting only for its own project's quota does not hold capacity for anyone else.
- **Pressure waits do not consume queue protection.** A pressure-blocked job neither holds capacity for itself nor consumes a bypass.

## Follow the queue

In Mission Control open **Agent operations → Waiting**. The selected session or CI run shows its queue position and current reason. The position is among live VM tickets on this host. It can change as capacity allows a smaller job to pass. The summary shows the number of waiting tickets, the memory kept available for the desktop and any current pressure hold. The local worker capacity view also shows measured guest resident memory and the memory still committed.

A queued supervisor checks again about every 0.3 seconds and starts automatically once it can claim a reservation. The operations view refreshes scheduler readings about every five seconds. Work still waiting for a dependency, a coordinator task slot or approval can appear without a scheduler ticket. Admission holds leave running guests in place.

## Set a project quota

Open **Agent operations → Quotas** in Mission Control or search for **Resource quotas** with **Ctrl+K**. Each limit applies to this project.

- **Active VMs**: 1–4
- **CPU threads**
- **Memory**: in MiB, from 1024

Zero means no limit. With no quota, a project is limited only by host capacity, as before. Quotas count reservations in use by the project's running guests. A quota never stops a running guest. If a quota is smaller than a single job, for example a 4000 MiB quota and a 4096 MiB Windows job, the job explains that the quota must be raised.

Quotas are stored in `quotas.json` in the private state directory. The file has mode 0600 and is checked for ownership before it is read. A missing file means no quotas have been set. If an existing file is malformed or has unsafe permissions, supervisors wait and report the problem. Restore the saved settings and private permissions to resume admissions. A project is identified by its repository-scoped task directory, which is the SHA-256 of the checkout path. Moving a checkout therefore starts it without a quota.

Programmatic access is available through `scheduler.get_quota`, `scheduler.set_quota` and `scheduler.project_status`. `project_status` returns the quota, live usage and this project's waiting jobs with queue positions and current reasons. `scheduler.summary` also exposes `queued`, aggregate `guest_resident_mib`, `pending_mib`, `headroom_mib` and a `pressure` object with host CPU, memory and I/O PSI, available cgroup CPU and memory PSI readings, free disk MiB, total swap MiB and the current pressure hold reason. Unavailable readings appear as null. Remote worker status carries the resulting available slot count and wait reason.

## Limitations

- `scheduler.summary`, the fleet forecast and per-job CI dispatch estimate free capacity. They do not subtract waiting jobs, so "can start N now" may be optimistic while others are queued.
- The disk floor checks free blocks at admission time. It does not reserve disk space, cap overlay or archive growth, or check other mounted filesystems. When free space cannot be read, the disk check supplies no hold.
- Guest memory readings cover anonymous QEMU pages. Shared pages, separately running inference processes and kernel overhead are reflected in live available memory where applicable. The model reservation stays committed until the job releases it.
- Host PSI includes unrelated work, and cgroup PSI includes other tasks in the measured cgroup. The scheduler cannot predict sudden memory or disk growth. The thresholds and idle exception have unit coverage and still need qualification under physical workloads.
- The age limit and bypass count are fixed constants (`scheduling.AGE_LIMIT`, `scheduling.MAX_BYPASS`). Jobs have no priority levels.
- Queue age starts when the supervisor begins waiting for a VM, not when the job was submitted. Fleet members begin waiting after their dependencies finish. A suspended session that resumes joins the back of the queue.
- Quotas apply to local VM admission only. Remote workers, disk usage and model spending have separate controls, if any.
- To exercise recovery in a disposable trial, use a 16 GiB host or VM with KVM, four available CPU threads and at least 17 GiB free for Linux CI. Start a Linux agent and CI job, then submit another Linux job with the same state directory. Watch the queue in Agent operations and check that the waiting job starts when a reservation clears. Use the same typing, launcher and workspace actions before and during the run, and record input latency, peak memory, queue time and cleanup. This procedure is for qualification and has no physical-hardware result yet.
- Run `make repair-live-test` to check quota enforcement with a disposable Linux guest. Queue fairness and Windows job sizing have automated scheduler tests. Physical 16 GB reference hardware validation remains open.
