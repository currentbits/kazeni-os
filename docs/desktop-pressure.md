# Installed desktop under load

Kazeni applies its desktop pressure settings at boot on an installed system.
The live image and disposable agent desktops skip the settings. Systems that
receive the package in an update pick up swap at their next boot.

## Compressed swap

Kazeni allocates a zram device sized to a quarter of detected RAM, up to 4 GiB.
That is the limit on the amount of uncompressed data the device can hold. The
kernel allocates RAM as pages are swapped out, and actual usage depends on how
well the contents compress. The device uses the kernel's default compression
algorithm and swap priority 100. Existing disk swap stays configured and can
take pages when zram is full. Kazeni leaves an already active zram swap in place.
Zram is volatile and cannot store a hibernation image.

Check active swap with `swapon --show` and check zram's compressed size and
memory use with `zramctl`. If setup fails, sign-in can continue and the details
are in `journalctl -b -u kazeni-zram.service`.

## Desktop responsiveness

On cgroup v2, the installed system gives `user.slice` CPU weight 200 and
512 MiB of best-effort memory reclaim protection. The login session, compositor,
shell and other user processes share that protection. CPU weight applies when
sibling cgroups compete for CPU time, and memory reclaim protection applies
only to memory in use. These settings provide no responsiveness guarantee
under contention between processes in the same scope or when RAM and swap run
out. Kazeni does not enable systemd-oomd for user sessions or system services.
The kernel can still choose an OOM victim in an emergency. Worker limits and
admission checks manage Kazeni's own background workloads separately.

Inspect the active slice settings with
`systemctl show user.slice -p CPUWeight -p MemoryLow`. An administrator can
override them with `systemctl edit user.slice`. To turn off Kazeni's zram
on subsequent boots, mask `kazeni-zram.service` and restart the computer. Swap
already in use is left for normal shutdown to deactivate.

## Installed desktop trial · 1 January 2027

We tested the [rebuilt 0.59.0 image](image-history.md#rebuilt-candidate)
in an encrypted QEMU installation with three virtual CPUs and 3 GiB of RAM.
The installed system enabled 723 MiB of compressed swap. We verified the
desktop weight and memory protection in the kernel's cgroup files.

We launched two synthetic workers through Kazeni's compute wrapper. Each
held 700 MiB and kept two threads busy for 82 seconds. To fit the test guest
we passed 512 MiB as the job size, giving each worker a 768 MiB high threshold
and a 1,280 MiB maximum. We checked both scopes' CPU, memory, swap and task
limits. Both workers finished without a memory kill on both attempts.

| Attempt | Lowest sampled available memory | Typing median / p95 | Launcher median / p95 | Workspace median / p95 |
| --- | ---: | ---: | ---: | ---: |
| First | 289 MiB | 88 / 112 ms | 1,263 / 3,295 ms | 302 / 376 ms |
| Second | 275 MiB | 108 / 136 ms | 896 / 2,592 ms | 196 / 330 ms |

The terminal echoed all 24 characters each time. The launcher and workspace
figures include screen capture and use five samples each, so p95 is the slowest
sample. The first launcher opening took several seconds on both attempts.
The scheduler refused reservations under low memory and sustained CPU
pressure. On the second attempt we watched it keep the CPU hold after memory
recovered and clear it automatically when the 60-second CPU pressure average
fell to 9.46%. A physical laptop and arbitrary applications can behave differently.

### Overrunning one worker

We separately asked a worker with the same limits to fill 1,800 MiB.
The first gradual allocation and a later single-threaded write timed out
under throttling. Zero-filled pages did not produce enough pressure to test
the hard ceiling. Parallel writes of random data did. The first parallel
trial ended with an ordinary memory warning still active after 200 seconds.
We repeated the trial with a longer observation window.

The kernel log identified the worker's own memory cgroup and the exact
process it killed. The controller, Hyprland and Quickshell stayed up, and
systemd reported no failed system services. Severe memory pressure cleared
after about 36 seconds. The last ordinary memory warning cleared after
about 252 seconds. The test directory was on a small temporary filesystem,
so the independent 4 GiB disk requirement still blocked VM admission.
The [paired desktop trial](reliability.md#measure-the-desktop-under-load)
checks actual queue admission with space for more guests.

### 0.60 overrun

On a fresh encrypted [0.60.0 installation](image-history.md#0600-development-image-1-january-2027)
we repeated the 1,800 MiB random write in a worker limited to 1,280 MiB
of memory and 256 MiB of swap. The guest had 723 MiB of zram. The kernel
identified the worker's cgroup and killed that process. The controller,
Hyprland and Quickshell survived. No system service failed.

All 24 characters appeared during the trial. Typing took 48.43 ms at the
median and 62.01 ms at p95. Of five samples each, the slowest launcher
opening took 1,225.43 ms and the slowest workspace change took 152.55 ms.
We sampled pressure every four seconds after the worker exited. The severe
hold cleared after about 36 seconds and the ordinary memory hold after
about 236 seconds. The temporary directory still had less than 4 GiB free,
so the disk check remained in force.

### 0.62 overrun

A deliberately oversized worker hit its cgroup limit twice on a fresh encrypted
[0.62 installation](image-history.md#0620-development-image-2-january-2027).
Each trial used its own overlay, three virtual CPUs, 3 GiB of RAM and 723 MiB of
compressed swap. The worker wrote random data into a 1,800 MiB allocation with
a 1,280 MiB memory limit and 256 MiB swap limit. Both times the kernel killed
that worker. The controller, Hyprland and Quickshell survived. No system
service failed.

**The first run missed the responsiveness target.** The [input measurements](desktop-overrun-0.62.json)
include both attempts. The longest wait in each was the first launcher opening.
All later openings in both runs took less than 900 ms. The host was quieter on
the repeat. We did not isolate the cause of the first delay.

| Run | Characters echoed | Typing p95 | Slowest key | Longest visible response |
| --- | ---: | ---: | ---: | ---: |
| First | 24/24 | 254.61 ms | 328.59 ms | 3,123.12 ms |
| Repeat | 24/24 | 77.65 ms | 84.90 ms | 1,252.75 ms |

These figures include virtual input delivery and frame capture. They cover
actions with input pending. They cannot rule out other stalls between probes.

Separately, a 1 GiB scope with a 20% CPU quota and no swap held new work
first for memory, then for CPU. A second trial used a 1,536 MiB cgroup and
a private 536 MiB filesystem. At 496 MiB of free space the pool held new
remote work. With sustained CPU pressure and 880 MiB available, the
controller reported the memory hold. Releasing both allocations restored
the supervision budget. Ordinary local VM admission remained subject to
the larger disk and CPU requirements.

### 0.61 overrun

On an encrypted [0.61.0 installation](image-history.md#0610-development-image-1-january-2027)
in a 3 GiB QEMU guest, the desktop had 723 MiB of compressed swap. The
1,800 MiB random write exceeded the worker's 1,280 MiB memory and 256 MiB
swap limits. The kernel identified the worker's cgroup and killed that
worker. The controller, Hyprland and Quickshell stayed up. No system
service failed.

All 24 characters appeared. Typing took 43.46 ms at the median and
63.41 ms at p95. The slowest of five launcher openings took 898.59 ms
and the slowest of five workspace changes took 138.42 ms. After the worker
exited we sampled every four seconds. The severe hold cleared after about
36 seconds and the ordinary memory hold after about 252 seconds. The
separate disk check still applied to the small temporary filesystem.
This trial measures a disposable worker inside a VM. A physical 16 GB
desktop under sustained load remains untested.

## Test the scheduler in a dedicated scope

On a Linux host with cgroup v2 and a systemd user manager, run this from the source checkout.

```sh
systemd-run --user --scope --collect -p MemoryMax=1G -p MemorySwapMax=0 -p CPUQuota=20% python3 scripts/pressure-test.py
```

The test allocates 560 MiB and keeps one thread runnable within the CPU quota.
It checks that the scheduler refuses a reservation at low memory and continues
to refuse it under sustained CPU pressure after the allocation is freed.
It reports local pressure recovery separately from any remaining host hold.
This test does not boot a VM or measure desktop latency. For that, use the
[paired desktop trial](reliability.md#measure-the-desktop-under-load).

## Background jobs

The [scheduler](scheduling.md#host-pressure) holds new jobs during sustained
CPU contention, severe reclaim stalls or critical memory shortage. The queue
retains its position and retries automatically. Cancelling queued work remains
available. Running jobs keep their leases.

In a normal installed login, each VM and each on-device model runs in its own
systemd user scope. The controller and cleanup process stay outside the scope.
Linux starts reclaiming memory above the high threshold. If the hard limit
cannot be met, a compute child may be killed and the task may fail. Inspect
the job log before retrying.

| Process | CPU ceiling | Memory high | Memory maximum |
| --- | ---: | ---: | ---: |
| Linux VM | 160% | 3,328 MiB | 3,840 MiB |
| Windows VM | 160% | 4,352 MiB | 4,864 MiB |
| Local model | 240% | 3,328 MiB | 3,840 MiB |

100% means one logical CPU. Each scope also limits swap to 256 MiB and tasks
to 256. The CPU weight is 20. These are ceilings, not reservations. Check
the active scopes with `systemctl --user list-units --type=scope`.

A source checkout outside an installed Kazeni system, a service with its own
resource policy or a login without a user manager can lack these scopes.
Headless compute children still leave one logical CPU out of their affinity
mask when four or more are available and raise their own out-of-memory score
adjustment to at least 400 where allowed. This makes them more expendable
than ordinary processes. External coding clients and arbitrary host programs
do not inherit Kazeni's per-job limits.
