# Remote coding fleets

**Status: preview in 0.31.** Scheduling runs against the existing [remote coding agent](agent-dispatch.md) protocol and is covered by scripted-worker tests. A multi-host tailnet trial has not been run yet.

A remote fleet sends two to six independent, reviewed assignments to the approved workers you select. Kazeni places each assignment on a worker with free capacity that has granted the assignment's exact commit. Each worker still applies its own grant. That grant fixes the provider, model, turn limit, lease and the reviewed commits it accepts.

## Review and launch

In Mission Control, press **Ctrl+K** and choose **New remote fleet**. Select up to eight registered workers and fill in each task. Use **+ Add task** to add another assignment. Review the current project commit, worker identities and all prompts, then choose **Schedule fleet**. Set a placement wait of 1 to 360 minutes. The worker's separate lease applies after placement.

Open **Dispatch agent → Fleets** to check progress after closing the dialog. You can cancel one assignment or the entire fleet. Choose **Resume scheduling** if the coordinator stopped. **Open agent** takes you to the individual dispatch, where you can review its patch or [open a conversation](remote-chat.md) if enabled. A remote fleet does not combine or apply patches. To combine and verify them on the controller, [run an objective on remote workers](objectives.md#run-assignments-on-other-workers).

The [GPU policy](gpu-scheduling.md) applies to all assignments. After a successful task, choose **Open agent → Hand off…** to [continue its patch on another worker](remote-handoff.md).

### Command line

Write the assignments as a JSON list:

```json
[
  {"title": "Parser", "prompt": "Add tests for the parser edge cases", "commit": "<full SHA>"},
  {"title": "Docs", "prompt": "Document the new flag", "commit": "<full SHA>"}
]
```

```sh
python -m kazeni remote-fleet launch --worker builder --worker laptop \
    --assignment-file fleet.json --title "Parser work" --wait 1800
```

Each commit must exist in the local project. Kazeni records the certificate pin and endpoint of every selected worker at review time. If a worker's registration changes after review, Kazeni does not use that worker. `--wait` sets how long Kazeni tries to place each assignment. When that time runs out, assignments that were never placed become **expired**.

`launch` starts a detached coordinator and returns at once. Use `--foreground` to coordinate in the current terminal instead.

## Follow progress

Assignment indices in the CLI start at zero.

```sh
python -m kazeni remote-fleet list
python -m kazeni remote-fleet status <fleet>            # local state only
python -m kazeni remote-fleet status <fleet> --refresh  # one scheduling pass, unless a coordinator is running
python -m kazeni remote-fleet patch <fleet> <index> -o part.patch
```

| State | Meaning |
| --- | --- |
| waiting | Not placed yet. A paused or full worker, or one without the commit, is skipped and reported with its reason. |
| starting, queued, running | Accepted by the named worker. |
| unknown | The submission may or may not have reached the worker. Kazeni does not submit it again until the worker reports what happened. |
| finished, failed, cancelled, expired | Terminal. A finished assignment includes the size and SHA-256 digest of its patch. |

The fleet is **finished** when every assignment finished. It is **partial** when some finished and others did not, **failed** when none finished, and **cancelled** after a fleet-wide cancel.

## Delivery guarantees

- Kazeni saves the dispatch ID to the fleet file before it sends any request. If the coordinator exits at any point, the next pass can reconcile the assignment.
- An uncertain submission is checked with the worker. If the worker has no claim for that ID, Kazeni tombstones the ID so a delayed request can never start. Only after that is the assignment queued again, with a limit of three attempts.
- A definite refusal starts nothing. The assignment waits for the next pass, possibly on another worker.
- One coordinator lock per fleet means only one process at a time changes dispatch state. While a coordinator is running, `status --refresh` and `cancel` send nothing themselves.

## Cancel

```sh
python -m kazeni remote-fleet cancel <fleet>            # whole fleet
python -m kazeni remote-fleet cancel <fleet> --index 1  # second assignment
```

A waiting assignment is cancelled at once and never starts. For an active or unknown assignment, Kazeni asks the worker to cancel it. If the worker cannot be reached, the request stays flagged and the coordinator retries it on each pass.

## Python API

`kazeni.remote_fleet` provides `plan`, `launch`, `start`, `step`, `run`, `load`, `fleets`, `cancel`, `coordinating` and `patch`. `plan` accepts `grants`, a map from each worker to the provider, model, turn limit, lease and chat setting the owner reviewed. A worker that reports a different grant is not used. `load` and `fleets` read local files only and are safe to poll from a UI. `step`, `run` and `cancel` can contact workers, so call them off the GUI thread.
