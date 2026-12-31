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
