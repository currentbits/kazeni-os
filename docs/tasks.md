# Disposable agent desktops

Kazeni 0.56.0 supports [interactive coding sessions](coding.md) and a fixed Git report task. This page describes the report task. An unprivileged guest agent indexes a snapshot of a Git commit, writes a new `KAZENI-REPORT.md` and sends a patch back to the controller. The controller checks the revision and report format, captures a PNG and shuts down the VM. You review the patch. Kazeni never applies it to the host repository.

## Run locally

Use a trusted Linux x86-64 host with read/write access to `/dev/kvm`, Git, Python 3.11+, QEMU with KVM and PNG screenshot support, and [OVMF and the 0.56.0 ISO](live.md). Run from the Kazeni source tree as your normal user. The controller uses the repository at the current path unless you set `--repo` before the command.

```sh
python3 -m kazeni run
python3 -m kazeni --repo /path/to/project run --window --hold 20
```

The second command opens the task desktop on a graphical host with QEMU GTK support. Try Super+Return to open a terminal in the guest. The window stays open for 20 seconds after the agent finishes, subject to the lease. Closing QEMU early fails the task. Ctrl+C in the foreground CLI requests cancellation and waits for cleanup.

For background work, copy the ID from the first line. Use the same repository path for all operations.

```sh
python3 -m kazeni submit --lease 360
python3 -m kazeni list
python3 -m kazeni status ID
python3 -m kazeni wait ID
python3 -m kazeni screenshot ID > desktop.png
python3 -m kazeni patch ID > report.patch
git apply --check report.patch
```

Use `python3 -m kazeni cancel ID` to request cancellation and `wait ID` to confirm shutdown. A successful wait exits zero. The terminal outcomes are `success`, `cancelled`, `expired` and `failed`. Screenshots refresh approximately every two seconds, starting during boot. A successful patch is available only after cleanup. The task fails if the snapshot already contains the report path.

## MCP

Launch the local server from the Kazeni source tree with an explicit project path. It speaks newline-delimited JSON-RPC on standard input and output. It does not listen on a network port.

```sh
python3 -m kazeni --repo /path/to/project mcp
python3 -m kazeni --repo /path/to/project mcp --allow-run --lease 360
```

The first form allows inspection. Use the second only with clients authorised to start and cancel tasks for that repository. Both forms can read screenshots, including any content you type into the VM. Configure the client with the command, arguments and working directory above. Closing the client leaves an existing task under its original lease.

| Tool | Arguments | Result |
| --- | --- | --- |
| `list_tasks` | None | Project history |
| `task_status` | `task_id` | Current state, outcome and cleanup |
| `task_screenshot` | `task_id` | Latest PNG, if available |
| `submit_task` | None | New task for the approved project's HEAD, requires `--allow-run` |
| `cancel_task` | `task_id` | Cancellation request, requires `--allow-run` |

There are no client-supplied commands, host paths, input events, image overrides or lease extensions in the tool arguments.

## Lifetime and trust boundaries

- **Source.** Use a trusted local repository. The controller resolves HEAD when submitted and runs `git archive` for that revision on the host. Git archive attributes apply. The snapshot can include committed secrets. It excludes local edits, untracked files, Git history and submodule contents. The tar size limit is 64 MiB. Inside the VM the agent creates a separate Git index, runs no project commands and records its Linux identity.
- **Resources.** A state directory has four ordinary task slots. A large fleet can reserve up to three additional slots for queued work. The [local scheduler](mission.md#local-capacity) can run up to four VMs concurrently, subject to the configured ceiling and available CPU and memory. Each guest uses 3 GiB and two vCPUs. Queue time counts toward the lease, which defaults to 360 seconds and has a one-hour maximum. Reservations are local to this state directory. There is no cross-user scheduler.
- **Isolation.** The guest receives a read-only ISO and a read-only virtual disk. It has no network adapter, host directory mount, clipboard bridge or remote display listener. The optional GTK window provides local input. A private Unix socket lets the supervisor capture the display. The agent reports through the guest journal and serial console. Its identity is self-reported, without hardware attestation. This preview assumes trusted host tools and a trusted guest image.
- **Cleanup.** The supervisor stops and waits for QEMU before removing the source disk, firmware variables, serial log and monitor socket. Linux kills QEMU if its supervisor dies. The next `status` or `list` reconciles abandoned work under an exclusive lock. Artifacts and task records remain in the private `$XDG_STATE_HOME/kazeni` directory, defaulting to `~/.local/state/kazeni`, grouped by repository path. The CLI prints the task directory after waiting. These records are unencrypted and have no automatic retention policy.

## Verify

`make test` exercises the protocol, guest script, patch validation, admission and lifecycle without KVM. `make task-test` boots a real guest through MCP with a disposable repository. Each request uses a fresh server process. The test verifies a dirty host checkout stays unchanged, checks the patch, retrieves the screenshot and checks for a surviving VM or workspace. It writes the patch and PNG under `out/<task-id>/`. Run `make boot-test` separately to check ordinary desktop boot without a task disk.

Use the separate [coding mode](coding.md) for model-driven commands, keyboard and mouse controls and host-approved guest packages. The [roadmap](roadmap.md) tracks host qualification and further containment tests.
