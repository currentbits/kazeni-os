# Qualify disposable desktops

Use a trusted Linux x86-64 KVM host with systemd user scopes, cgroup v2 memory accounting, Python 3.11+, Git, QEMU, OVMF and the [built image](live.md). Reserve enough free memory and disk for a guest and the retained screenshots. Run from a clean checkout after the image has been verified.

```sh
make reliability-test
```

This runs ten consecutive coding desktops in a new 16 GiB scope. The controller and QEMU processes inherit the same ceiling. A scope limits memory charged to its processes. The host OS, other users and shared caches can use memory outside that scope. A physical 16 GB reference machine is still required for desktop responsiveness and whole-machine measurements.

For an unattended run, start a transient user service on a systemd host. Choose a new output name for each run. The owner user manager must remain active. Read the log with `journalctl --user -u kazeni-qualification` and inspect the JSON after completion.

```sh
systemd-run --user --unit=kazeni-qualification --collect -p MemoryMax=16G \
  --working-directory="$PWD" /usr/bin/python3 scripts/reliability.py \
  --output out/qualification.json
```

The test uses one temporary repository and independent expiring guest leases. It reconnects MCP for each action. Each guest checks its identity and initial snapshot, requests two package decisions, exercises desktop input, captures a screenshot and exports a text patch. Starting with the second run, the current scoped client must be refused access to the preceding task. Each run checks the working tree, patch applicability, VM process exit and removal of the temporary VM directory before continuing. Errors stop the series. Failed runs never count toward a later successful series.

The guest also asks Quickshell to open clipboard history. The test checks that the bar is present, no clipboard popup or dock appears and no `wl-paste` watcher is running.

The JSON report in `out/qualification-*.json` records the source revision, image digest, kernel, memory ceiling and peak, task IDs and timing samples. The script writes `passed: true` only at the end. Screenshots and patches stay under `out/<task-id>/`. The timing fields use seconds.

| Field | Measurement |
| --- | --- |
| `start_s` | Task creation through guest readiness, including queue time |
| `screenshot_s` | One MCP screenshot round trip during the running guest |
| `cleanup_s` | Guest completion through controller cleanup, including any export hold |
| `total_s` | Creation through closed state |
| `artifact_bytes` | Retained screenshot and patch size |
| `peak_scope_bytes` | Peak memory usage for the entire scope, including filesystem cache |

The first sample and the following samples are recorded separately. Page caches may already be warm. The cleanup target is at most 60 seconds for every guest. These checks cover one successful coding path. They do not establish full containment, resource exhaustion behavior or recovery from every failure mode.

## Measure the desktop under load

The paired trial needs enough capacity for an owner desktop and two [scheduled guests](scheduling.md) at the same time. Allow at least 17 GiB free on the output filesystem for Linux CI, plus space for logs and unrelated work. Use the same trusted image for all guests. Start in a private, fresh 16 GiB scope.

```sh
systemd-run --user --scope -p MemoryMax=16G python3 scripts/desktop-load-test.py \
  --output "out/desktop-load-$(date +%s)"
```

To exercise a Windows CI runner instead, set `KAZENI_WINDOWS_IMAGE` to a trusted [provisioned image](windows.md) and add `--windows`. The desktop, coding and report guests still use the Linux ISO. The Windows runner needs at least 8 GiB free disk space and a 4 GiB memory reservation. Record the runner with each report because the CI workloads differ.

The trial opens a terminal on an isolated 1280 × 800 live desktop. It sends 24 keys through QEMU, waits for each glyph and cursor advance, then compares the typed cells with the line echoed by `cat`. It also opens the launcher five times and switches to an empty workspace five times. Each transition must stay visible and return to the original terminal. The test assumes the default live theme, terminal font, shell greeting and US key map.

It repeats these actions while a coding session runs checks through Mission Control's guest command interface, a CI step repeatedly compresses and decompresses data, and a report waits for a slot. The trial caps admissions at two VMs and uses private task state. It checks queue position and reason through the same scheduler interface as Mission Control, finishes the coding session, waits for automatic admission and checks cleanup. No external model or network service is needed.

`results.json` contains individual measurements, medians and nearest-rank 95th percentiles. Times include QEMU input injection and framebuffer polling until a visible change. They cannot establish physical keyboard or display latency. The desktop and the scheduled VMs share the host and memory scope, but the scheduler runs on the Linux host outside the owner VM. The script records the scope's peak memory and memory events. Queue time runs from submission to observed admission, while time to start includes boot. Cleanup includes the export hold or, for CI, the time from the final step finishing until closure.

The proposed typing target is a 95th percentile of at most 150 ms under load with no lost input, memory kills or guests left behind. A missed target or an incomplete trial must be investigated. Keep a failed report separate from any rerun.

## Scheduler pressure trial · 1 January 2027

We ran the [bounded test](desktop-pressure.md#test-the-scheduler-in-a-dedicated-scope) with 1 GiB of RAM, no swap and a 20% quota on one logical CPU. With 453 MiB left, the scheduler blocked a new reservation. After the test released its allocation there were 1,014 MiB available. The scope's 10-second and 60-second CPU stall readings were 46.35% and 21.37%, and the scheduler still refused the reservation. Both local readings dropped below 10% without a memory kill. The shared host remained busy, so the global hold stayed active. This trial checks admission and local recovery. It does not measure typing latency.

## 0.60 desktop trials · 1 January 2027

We ran the [0.60.0 image](image-history.md#0600-development-image-1-january-2027) built from `81c5469` with controller revision `1d817b9`. The host was a shared x86-64 KVM machine with about 24 GiB of RAM and no swap. Each trial ran in a separate 16 GiB systemd service. We have no measurements from a physical 16 GB laptop.

[Ten consecutive coding desktops](qualification-0.60-final.json) passed. Median time to ready was 32.18 seconds. Cleanup took 5.23 seconds at the median and 5.25 seconds at most. The service peaked at 4,085 MiB. All ten patches passed the applicability check. Each of the last nine sessions was denied access to the preceding task.

All three paired trials met the typing target. Both passes of each run echoed all 24 characters. Each report waited first for a VM slot. In runs 1 and 3, the Linux CI disk reservation then left less than 4 GiB available for a new VM. The report started automatically once the reservation cleared. All three runs finished without memory kills, leftover VMs or cleanup failures.

| Report | Coding checks | Time in queue | Queue through boot | Peak memory | Slowest cleanup |
| --- | ---: | ---: | ---: | ---: | ---: |
| [1](desktop-load-0.60-final-1.json) | 67 | 152.05 s | 182.65 s | 8.07 GiB | 3.70 s |
| [2](desktop-load-0.60-final-2.json) | 66 | 34.29 s | 66.86 s | 7.28 GiB | 3.99 s |
| [3](desktop-load-0.60-final-3.json) | 63 | 150.97 s | 184.95 s | 6.91 GiB | 3.33 s |

| Run | Typing median / p95 (ms) | Launcher median / p95 (ms) | Workspace median / p95 (ms) |
| --- | ---: | ---: | ---: |
| 1, idle | 57.53 / 91.55 | 573.55 / 1229.55 | 162.93 / 199.23 |
| 1, loaded | 79.79 / 130.18 | 693.66 / 1385.98 | 236.57 / 262.85 |
| 2, idle | 87.90 / 125.33 | 627.37 / 1252.98 | 201.64 / 266.73 |
| 2, loaded | 53.89 / 93.04 | 598.16 / 693.88 | 236.53 / 260.84 |
| 3, idle | 57.28 / 89.15 | 501.14 / 1137.39 | 180.43 / 234.33 |
| 3, loaded | 84.08 / 141.35 | 642.59 / 800.78 | 294.39 / 298.15 |

The slowest loaded launcher opening took 1.39 seconds. Launcher and workspace measurements include screen capture and use five samples each. Their p95 is the slowest sample. We also [deliberately exceeded a worker's memory limit](desktop-pressure.md#060-overrun) on an encrypted installation.

## Candidate trials · 1 January 2027

We ran the [rebuilt 0.59.0 image](image-history.md#rebuilt-candidate) and controller from `664f05a` on a shared KVM host. Each trial had a 16 GiB systemd limit. The host had about 24 GiB of RAM and no swap. These measurements cover virtual desktops. We have no measurements from a physical 16 GB laptop.

[Ten consecutive disposable desktops](qualification-0.59-final.json) passed. Median time to ready was 34.05 seconds. Cleanup took 5.24 seconds at the median and 5.28 seconds at most. The service peaked at 4,092 MiB. Every exported patch passed the applicability check. The nine attempts to read the preceding task from a different session were refused. No guest processes or temporary VM directories remained.

All three paired trials met the typing target. Both passes of each run echoed all 24 characters. The queued report was first in line each time. It waited for a VM slot in the first two runs and for CPU pressure to ease in the third. It started automatically in all three. No memory kills, leftover VMs or cleanup failures were recorded.

| Report | Coding checks | Time in queue | Queue through boot | Peak memory | Slowest cleanup |
| --- | ---: | ---: | ---: | ---: | ---: |
| [1](desktop-load-0.59-final-1.json) | 67 | 34.72 s | 84.17 s | 6.88 GiB | 3.42 s |
| [2](desktop-load-0.59-final-2.json) | 67 | 33.33 s | 66.76 s | 8.27 GiB | 3.30 s |
| [3](desktop-load-0.59-final-3.json) | 63 | 99.90 s | 131.37 s | 7.21 GiB | 3.23 s |

| Pass | Typing median / p95 (ms) | Launcher median / p95 (ms) | Workspace median / p95 (ms) |
| --- | ---: | ---: | ---: |
| 1, idle | 53.58 / 75.79 | 584.09 / 889.82 | 179.84 / 229.38 |
| 1, loaded | 55.25 / 101.90 | 663.29 / 1022.40 | 185.06 / 240.92 |
| 2, idle | 50.82 / 63.27 | 440.72 / 1130.98 | 181.45 / 224.67 |
| 2, loaded | 51.73 / 70.18 | 518.42 / 678.12 | 204.06 / 258.28 |
| 3, idle | 46.92 / 59.77 | 433.58 / 1063.90 | 136.23 / 223.11 |
| 3, loaded | 89.88 / 117.26 | 408.69 / 689.92 | 183.34 / 244.49 |

The [installed desktop trial](desktop-pressure.md#installed-desktop-trial--1-january-2027) separately exercised two busy workers, admission holds and a deliberate memory overrun inside an encrypted QEMU installation.

## Development trials · 31 December 2026

We ran the 0.59 controller on a shared Linux worker with about 24 GiB of RAM. Each trial had its own 16 GiB systemd limit and used the verified 0.58.0 ISO. The limit includes the VMs and their file cache. At this stage we had tested neither a physical 16 GB laptop nor the 0.59 image.

At `7e444c1`, [ten consecutive coding desktops](qualification-0.59-dev.json) passed. Median time to ready was 112.00 seconds. Cleanup took 5.80 seconds at the median and 6.30 seconds at most, within the 60-second limit. Each patch applied in the check and no guest process or temporary VM directory remained. The service peaked at 3.37 GiB.

The [first paired run](desktop-load-0.59-first.json) at `a734f83` missed the typing target. Both passes echoed all 24 characters. Under load the first two took 158.53 and 176.43 ms. All remaining keys took less than 137 ms. The host had exhausted its temporary swap and the scheduler kept 2 GiB of headroom. The readings cannot isolate the cause of the two slow responses.

The coding guest completed 69 checks alongside Linux CI. Mission Control's queue showed the report first in line with both slots occupied. The report left the queue automatically after 152.16 seconds and reached running state after 267.09 seconds including boot. The scope peaked at 6.87 GiB with no memory kills. All three guests closed within 3.79 seconds of finishing and left no VM directories or processes.

A retry stopped before sampling because the terminal was not ready. We added explicit checks for the shell prompt and input cursor. The [next complete run](desktop-load-0.59-second.json) at `b630958` also missed the target. Its idle p95 was higher than its loaded p95. All 24 characters appeared in each pass. The coding guest completed 69 checks. The report left the queue after 72.31 seconds and reached running state after 211.76 seconds. Peak memory was 6.85 GiB, with no memory kills and cleanup within 3.86 seconds.

We observed CPU contention during the second loaded pass. At `64d0a46` we lowered the CPU priority of headless workers on desktop hosts. In the [third run](desktop-load-0.59-priority.json) the owner VM kept nice 0 and the coding, CI and report VMs ran at nice 5. All 24 loaded keystrokes appeared within 139.24 ms, meeting the target. The coding guest completed 72 checks. The report left the queue after 61.33 seconds and reached running state after 189.33 seconds. The scope peaked at 7.77 GiB. Cleanup took at most 3.76 seconds per guest with no memory kills or leftover VMs.

The shared host's workload varied between trials. One passing sample cannot establish the effect of priority alone or predict physical desktop latency. Measurements include the time to capture a visible change. The launcher and workspace samples are small enough that the 95th percentile is the slowest of five attempts. A faster loaded launcher can reflect a warm cache after the idle pass.

| Pass | Typing median / p95 (ms) | Launcher median / p95 (ms) | Workspace median / p95 (ms) |
| --- | ---: | ---: | ---: |
| First, idle | 84.36 / 118.98 | 1,751.38 / 7,941.73 | 230.61 / 326.75 |
| First, loaded | 82.65 / 158.53 | 580.58 / 2,424.64 | 213.55 / 317.40 |
| Second, idle | 119.32 / 215.58 | 2,527.94 / 6,940.87 | 292.18 / 808.81 |
| Second, loaded | 80.14 / 178.61 | 1,029.99 / 2,348.31 | 240.64 / 397.17 |
| Third, idle | 68.00 / 137.30 | 1,402.81 / 4,720.91 | 172.44 / 208.37 |
| Third, loaded | 85.07 / 125.81 | 546.66 / 4,536.45 | 224.24 / 291.15 |

## Recorded run · 22 December 2026

All ten consecutive coding desktops passed on the 0.46.1 image. The [machine-readable report](qualification-0.46.1.json) records the source commit, ISO SHA-256, machine details and individual samples. We ran the series in a 16 GiB systemd service on a shared Linux worker with about 24 GiB of RAM. CI and a separate reboot rehearsal were active for parts of the run. The service peaked at 3,307 MiB, including cache charged to the service.

| Measurement | Median | Slowest |
| --- | ---: | ---: |
| Creation to ready | 86.35 s | 120.65 s |
| Screenshot round trip | 0.285 s | 0.388 s |
| Completion to cleanup | 5.59 s | 5.81 s |
| Creation to closed | 98.60 s | 132.91 s |

All ten patches applied to the recorded revision in the applicability check. No guest PID or temporary VM directory remained after its task. The nine attempts to read the preceding task from a different session were refused. An earlier 0.46.0 series was cancelled during its tenth run and is excluded.

## Recovery trials

- `make mission-setup && make agent-recovery-live-test` interrupts a disposable guest before its first action. It checks the replacement against the original task ID, commit, lease, selected memory and turn budget.
- `make reboot-live-test` requires nested KVM, xorriso, mkfs.ext4 and scratch space for a 9 GiB sparse disk, a temporary ISO copy and a 6.5 GiB memory file. It boots two disposable Linux hosts around a suspended guest. The second boot checks that the paused backlog and approved item survived, cancels the queued item and resumes the original guest. The real server stays online.
- [Browser trials](remote-studio.md#test-without-publishing) cover recovery approvals and backlog controls. [Publication trials](publication-trials.md) cover remote repository integration.
