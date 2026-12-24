# Run a sequential workflow across remote workers

[Remote coding agents](agent-dispatch.md) · [Remote patch handoffs](remote-handoff.md) · [Remote fleets](remote-fleet.md) · [Worker registration](peers.md)

Kazeni 0.33 and later can run a reviewed chain of two to six coding stages on registered workers. You plan every stage before launch. Each stage names one worker, a title and a task. All stages share one reviewed base commit. The first stage is an ordinary [remote dispatch](agent-dispatch.md). Each later stage is a [patch handoff](remote-handoff.md) of the previous stage's verified export. Its worker starts a fresh VM at the same base commit and applies that patch before the agent's first turn. The final export is cumulative against the base commit.

A detached coordinator advances the workflow one stage at a time. You can close the terminal or Mission Control while it runs.

## In Mission Control

Open **Ctrl+K → Remote workflows** or **Workers → Dispatch agent → Workflows…**. Select each numbered stage to choose a worker and write its task. Use **+ Stage** to append another. Consecutive stages need different workers. **Check workers** checks the current commit and grants without sending tasks.

Choose **Review…** and verify the base commit, worker fingerprints and task order. With the automatic transfer box clear, **Start first stage** runs only the first task. In **Runs**, select a finished stage and choose **Open dispatch → Review patch** to inspect its work. **Allow transfers…** authorizes all remaining cumulative transfers in this run. **Hold transfers** pauses future sends. A patch already sent stays with its recipient.

Use **Resume** after a coordinator stops unexpectedly, or opt in to [automatic recovery](#automatic-recovery). **Cancel run** requests cancellation of the active task and prevents later stages from starting. The [fleet timeline](fleet-dashboard.md) shows related dispatches and handoffs.

## Plan and launch

Save the stages in order in a JSON file.

```json
[
  {"worker": "alpha", "title": "Parser", "prompt": "Add a TOML parser for the settings file."},
  {"worker": "beta",  "title": "Tests",  "prompt": "Add tests for the parser and fix any failures."},
  {"worker": "gamma", "title": "Docs",   "prompt": "Document the new settings format."}
]
```

```sh
python3 -m kazeni remote-workflow check --stage-file stages.json --commit 0123…full-sha
python3 -m kazeni remote-workflow launch --stage-file stages.json --commit 0123…full-sha \
  --title "Settings parser" --wait 1800 --allow-automatic-transfer
```

`check` asks each named worker what it accepts, without submitting anything. `launch` repeats that check, saves the workflow and starts the coordinator. Use `--foreground` to coordinate in the current terminal.

The review rules are:

- Two to six stages. Each stage names a registered worker. Two consecutive stages must use different workers, because a handoff never returns to its source worker. A worker may appear again later in the chain.
- Each worker's certificate pin and endpoint are saved at review time. A worker whose registration changes later is never used.
- The base commit must exist in this project and appear in every stage worker's reviewed grant.
- Every stage after the first needs an existing [handoff grant](remote-handoff.md#what-the-recipient-worker-owner-controls) (`--allow-handoff`) on its worker. The check refuses a plan without it.
- The first task can be up to 16 384 bytes. Later tasks can be up to 16 228 bytes, which leaves room for the handoff note.
- A paused or full worker passes the check. The coordinator waits for it.

## Automatic patch transfer needs your opt-in

The patches that later stages receive do not exist when you plan the workflow, so nobody has reviewed them. The workflow sends them only after you opt in to automatic transfer. Pass `--allow-automatic-transfer` to `launch`, or run:

```sh
python3 -m kazeni remote-workflow transfer <workflow-id> --enable
python3 -m kazeni remote-workflow transfer <workflow-id> --disable
```

Without the opt-in, the first stage runs and the workflow then holds (`held`). Enabling transfer on a held workflow restarts its coordinator. Disabling it takes effect before the next transfer is submitted, even if the patch has already been fetched. A transfer that was already submitted keeps running. The workflow records each change with a timestamp in `transfer_log`.

The successor still applies the patch only inside its own fresh VM. Treat every stage's output as untrusted code before you apply or publish the final patch.

## How it works

1. **First stage.** The coordinator checks the pinned worker's capacity and submits the task with `agent_dispatch`. The dispatch ID is written to the workflow before the request is sent.
2. **Transfer.** When a stage finishes, the coordinator fetches its export over the saved pin. The export must match the size and SHA-256 digest that the worker reported. The fetch opens a handoff owned by this workflow (`workflow_id`).
3. **Next stage.** The coordinator checks that the next worker is still eligible, records the stage as `submitting` and calls `remote_handoff.submit`. It passes the digest it fetched and the pinned registration.
4. **Repeat** until the last stage finishes. `patch` returns the last stage's export, which contains the changes from every stage.

Workflow handoffs appear on the [live topology](fleet-dashboard.md) and in `peers handoff-list` like other handoffs.

### Waiting for capacity

A stage waits while its worker is paused, at its grant's concurrency limit, out of host capacity or unreachable. The wait starts when the stage becomes ready and lasts at most `--wait` seconds (60 to 21 600). It restarts when you enable transfer on a held workflow. A stage still waiting at the limit becomes `expired`.

### Failures stop the workflow

The workflow stops at the first stage that fails, is cancelled or expires. Later stages become `skipped` and are never sent. These conditions fail a stage at once, without waiting:

- The worker's pin or endpoint changed, or the worker is no longer registered.
- The worker no longer grants patch handoffs, or no longer lists the base commit.
- The agent failed, or finished without exporting a patch.
- The previous stage's patch failed verification or was empty.
- Three attempts were confirmed as not started.

If a stopped stage had already fetched a patch without sending it, the workflow discards that review. You can then fetch the previous stage's patch and [hand it off manually](remote-handoff.md).

### Uncertain delivery

Submissions follow the [dispatch reconciliation rules](agent-dispatch.md#dispatch-from-the-controller). A lost connection or malformed reply leaves the stage `unknown`. The coordinator never submits it again until the worker confirms what happened. If the worker never claimed the ID, the controller tombstones it, the stage returns to `waiting` and the attempt counts towards the limit of three. A missing local dispatch or handoff record keeps the stage `unknown`, because a missing record cannot prove that nothing started.

The coordinator is resumable. A restarted coordinator reconciles any `submitting` or `unknown` stage through its handoff or dispatch record before it sends anything.

### Manual handoffs stay separate

Manual handoffs keep working as before. A workflow and a manual handoff never share a review:

- If you already have an open manual handoff of a stage's export, the workflow stops at the next stage and leaves your handoff untouched.
- While the workflow owns an open handoff, `peers handoff-fetch` of the same source is refused, and `handoff-submit` and `handoff-discard` of that handoff are refused too. `handoff-status` and `handoff-cancel` remain available.

## Automatic recovery

Kazeni 0.34 can restart a workflow coordinator that stopped while its run was still `running`, for example after a crash, a reboot or a coordinator timeout. Recovery is off unless you turn it on in two places:

- **For the project.** In **Runs**, check **Allow automatic recovery of stranded runs in this project**, or run `remote-workflow recovery-setting --enable`. The setting is stored in `remote-workflow/recovery.json` with a timestamped log. `--disable` turns it off. `recovery-setting` with no flag prints the setting.
- **For each run.** Check **Restart this run's coordinator automatically if it stops** before you review, or pass `--allow-automatic-recovery` to `launch`. To change it for an existing run, use **Auto-recover** or **Stop auto-recovery** in **Runs**, or run `remote-workflow recovery <workflow-id> --enable|--disable`.

Runs created before 0.34 have no recovery setting and are never recovered automatically. **Resume** still works for them.

Mission Control scans local workflow records when it opens a project and once per minute while that project stays open. `remote-workflow recover` runs one scan from the terminal. A scan reads local files only and contacts no worker. It restarts a coordinator only if all of these are true:

- The project setting and the run's setting are both on.
- The run is `running`. Runs that are held, finished, failed or cancelled are left alone.
- No coordinator or one-off pass holds the run.
- Any backoff period has passed. The first restart can happen at once. After that the wait starts at 60 seconds and doubles each time, up to one hour.

After five restarts without progress, recovery stops for that run and shows a note in **Runs**. A run makes progress when a stage changes state or a restarted coordinator keeps running for five minutes. To try again, use **Resume**, or turn the run's recovery off and back on. Only one scan runs at a time, so overlapping ticks or a second Mission Control window do nothing.

Recovery only restarts the coordinator, and the coordinator follows its usual rules:

- A `submitting` or `unknown` stage is reconciled with its worker and is never sent again, because the worker may already have accepted it.
- A held transfer stays held until you allow transfers.
- A run with a cancellation request is restarted only to finish cancelling.

Each run records `automatic_recovery`, along with `recovery` details: restart counts, the last restart and the next allowed restart, whether its retries ran out, a status note and the toggle log.

## Follow and cancel

```sh
python3 -m kazeni remote-workflow list
python3 -m kazeni remote-workflow status <workflow-id> [--refresh]
python3 -m kazeni remote-workflow run <workflow-id>
python3 -m kazeni remote-workflow cancel <workflow-id>
python3 -m kazeni remote-workflow patch <workflow-id> [--stage N] [-o cumulative.patch]
```

`status` reads local state only. `--refresh` runs one coordination pass when no coordinator is active. `run` restarts the coordinator in the foreground after a reboot. Only one coordinator can hold a workflow at a time. `cancel` stops stages that have not started and cancels the running agent. If a coordinator is active, it applies the cancellation on its next pass. `patch --stage N` returns the export of a finished stage. Stages are numbered from 1.

The coordinator exits when the workflow finishes, stops or holds. If no deadline is set, it also exits after the stages' combined wait and lease time. Use `run` or `status --refresh` to continue an unfinished workflow.

## Python API

`kazeni.remote_workflow` provides `check`, `plan`, `launch`, `start`, `run`, `step`, `load`, `workflows`, `set_transfer`, `cancel`, `patch` and `coordinating`. The recovery functions are `recovery_settings`, `set_recovery_setting`, `set_recovery` and `recover(mission)`. `recover` returns one `{id, action, reason}` entry per run, where `action` is `started`, `backoff`, `exhausted`, `skipped` or `failed`. `load` and `workflows` read local state only and leave out the task text. Stages use these states:

- Before submission: `pending`, `waiting` and `held`.
- During submission: `submitting` and `unknown`.
- While the agent runs: `starting`, `queued` and `running`.
- When the stage has ended: `finished`, `failed`, `cancelled`, `expired` and `skipped`.

## Records

Workflows are stored in `remote-workflow/` under the controller's task directory with mode 0600, because they contain the reviewed tasks. Each stage records its worker, pin, endpoint, the task digest, its dispatch and handoff IDs, the digest of the patch it received and of the patch it exported, its attempts and its recent state history. First-stage dispatch records also name the workflow and the stage.

## Limits

- Stages run strictly in sequence. Fan-out and joins are not supported.
- Every stage uses the same base commit. Rebasing between stages is not supported.
- Each stage runs on one named worker. Choosing among several workers for one stage is not supported.
- GPU requirements are not applied to workflow stages.
- Validation across physical machines and a KVM trial with a real model remain open.
