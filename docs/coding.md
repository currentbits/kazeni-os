# Connect a coding agent to Kazeni

For a built-in agent, [launch a task from Mission Control](mission.md#run-a-coding-agent). This guide covers the manual workflow where the model runs in your existing MCP client. Kazeni runs its shell commands and tests in a fresh Arch Linux VM, with a copy of one committed Git snapshot. The client can inspect the desktop, request offline packages and return a patch. The host supplies the ISO, repository, lease and permissions. No model or provider credentials need to be installed in the VM.

For a graphical workflow, use [Mission Control](mission.md) on the host. It generates a session-specific MCP configuration and displays package requests and patches.

Coding sessions automatically [checkpoint checkout changes](session-snapshots.md) on the host. This includes new and ignored files. Keep secrets outside the guest checkout.

## Installed help

Call the read-only MCP tool **kazeni_help** with the topic **index** for the server version, available guides, tool names and effective task, input, submission and cancellation permissions. Choose a listed topic such as **commands**, **settings** or **recovery** to read that version's bundled guide. The server reads only those guides. A guide may describe owner actions beyond the current session’s permissions.

## Start a session

Follow the [build guide](live.md) for the 0.59.0 image. Use Linux x86-64 with KVM, Python 3.11+, Git, QEMU with PNG capture and OVMF. Run these commands from the Kazeni source checkout. Replace `/path/to/project` with the same trusted project path for every command.

```sh
python3 -m kazeni --repo /path/to/project code --window --lease 900
```

This returns a task ID. Omit `--window` on a headless host. To bind an agent to this task, add a stdio server in the client with the Kazeni checkout as its working directory. Replace `ID` with the returned value.

```sh
python3 -m kazeni --repo /path/to/project mcp --allow-code --task ID --allow-input
```

For clients without a working directory setting, use the absolute path to the [stdio launcher](../scripts/kazeni-mcp) as the executable. A sample client configuration follows. Adapt the enclosing configuration to your client.

```json
{
  "mcpServers": {
    "kazeni": {
      "command": "/absolute/path/to/kazeni/scripts/kazeni-mcp",
      "args": ["/path/to/project", "--allow-code", "--task", "ID", "--allow-input"]
    }
  }
}
```

For a new headless VM started by the agent, omit `--task ID` and add `--lease 900` to the server arguments. The first `submit_task` binds that server process to one task. Use its ID to reconnect after a client restart. A coding server only lists its own session. The [report and inspection modes](tasks.md) retain their separate repository-wide access.

Give the coding agent a task such as the following.

> Use only Kazeni tools. Call list_tasks. If the list is empty, submit_task once. Wait until task_status is running. Use guest_exec to run the tests, fix the failing formatter and rerun the tests. Show the diff, then call finish_coding. Leave the host checkout untouched.

Configure the client to disable unrelated host shell and file tools when you need guest-only execution. A prompt alone cannot enforce that boundary. Only connect clients authorised to see the project's committed contents, command output and screenshots. A client using a hosted model may send those to its provider.

## Controls

Each tool below takes `task_id` plus the arguments shown. The coding server also provides `list_tasks`, `submit_task`, `task_status`, `task_screenshot` and `cancel_task`.

| MCP tool | Additional arguments | Local CLI after the repository option |
| --- | --- | --- |
| `guest_exec` | `command` | `exec ID 'git status --short'` |
| `request_package` | `package` | `request ID tree` |
| `desktop_key` | `key` | `key ID super+k` |
| `desktop_type` | `text` | `type ID 'hello'` |
| `desktop_click` | `x`, `y` in screenshot pixels | `click ID 14 16` |
| `finish_coding` | None | `finish ID` |

`--allow-code` grants arbitrary Bash commands as the guest's `live` user. Each command starts in the checkout with a fresh shell. The command limit is 16 KiB, the timeout is 20 seconds and combined output is truncated at 32 KiB. Check the returned exit code. The optional `--allow-input` exposes keyboard and mouse tools through QEMU. Omitting it hides those tools. Shell access can still affect the guest desktop because it runs as the same user. Keyboard input supports US characters, up to 256 per call. Examples include `super+ret`, `esc`, `spc` and `ctrl+c`. Use a fresh screenshot before clicking. Frames refresh about once per second between actions and may be stale during execution.

Open Kitsu with **Super+K** or the fox in the bar. It shows the commit, command count and most recent action. **Pause agent** blocks subsequent agent commands, input and export once acknowledged. It does not stop a running command or freeze the VM. Resume locally in Kitsu. On a headless VM use the owner's CLI `screenshot`, `key` and `click` commands to operate the panel. Kitsu is a convenience control inside the guest. Use host `cancel ID` to terminate a task you no longer trust.

## Package decisions

Only `tree` and `ripgrep` are available. The builder downloads them with pacman, checks Arch package integrity and embeds the archives and their digests in the trusted image. Requests appear in `task_status.pending_package`. A separate host operator makes the matching decision.

```sh
python3 -m kazeni --repo /path/to/project status ID
python3 -m kazeni --repo /path/to/project approve ID tree
```

Use `deny ID tree` to decline. One request may be pending. Resolve it before exporting. MCP has no approval tool. A dedicated root-only guest port accepts only the bundled names. The guest service verifies the archive digest and runs pacman against the local file. No network, host package changes, arbitrary package URLs, signing keys or general root shell are exposed through this service. The host CLI is trusted. Keep it outside the agent's available tools.

## Review and cleanup

`finish_coding` exports a binary-capable Git diff against the initial snapshot, including guest commits, new files and ignored files. Remove build products, caches and secrets before finishing. The limit is 512 KiB. An oversized patch can be reduced and retried. The worker saves a final screenshot and removes the VM after the configured hold. Wait for successful cleanup before reading the patch.

```sh
python3 -m kazeni --repo /path/to/project wait ID
python3 -m kazeni --repo /path/to/project patch ID > proposed.patch
python3 -m kazeni --repo /path/to/project screenshot ID > desktop.png
git -C /path/to/project apply --check < proposed.patch
```

Review the untrusted patch against the recorded commit before applying it. Kazeni stores it as opaque bytes and never applies it automatically. Committed secrets are included in Git snapshots. Command text may appear in Kitsu, the terminal and retained screenshots. See [resource and retention limits](tasks.md#lifetime-and-trust-boundaries).

Run `make coding-test` to verify the MCP path in a disposable repository without a model subscription. It checks guest command execution, a denied and an approved package, desktop input, screenshot capture, patch export, unchanged host files and VM cleanup. Test with trusted code and images. This development preview has not undergone independent containment review.
