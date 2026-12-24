# Dispatch coding agents to registered workers

[Worker registration](peers.md) · [Distributed CI](distributed.md) · [Workers](workers.md) · [Security](security.md)

You can [filter or rank workers by GPU](gpu-scheduling.md). After an agent finishes, [continue its patch on another worker](remote-handoff.md) with the recipient's permission.

For multiple tasks, see [remote fleets](remote-fleet.md). For optional conversations, see [remote chat](remote-chat.md).

Kazeni can start a coding agent on a registered worker instead of on the local host. Dispatch is opt-in on both sides. The request travels over the existing pinned, mutually authenticated TLS 1.3 peer channel. The agent runs in a private VM on the worker, and the controller can later retrieve the exported patch.

**Status.** Grants, refusals, routing, ownership checks, reconciliation and patch retrieval pass loopback tests that use stand-ins for VM sessions. A trial on physical workers networked over a tailnet remains open, as does a trial that makes real model calls.

## Use Mission Control

Open **Workers → Dispatch agent**. If the pool is empty, choose **Open Workers** and register a worker. The receiving machine also needs the separate agent grant below. Select the boxes beside the workers you trust with this task. **Check capacity** contacts the selected workers, or all registered workers if none are selected. Opening the dialog alone reads local records.

Enter the assignment, choose **Review task** and check the full commit, addresses and certificate fingerprints. The chosen worker can send the assignment and relevant project content to its configured model. **Dispatch agent** sends the task to one eligible machine. Ties use the order shown in the pool. Reopen the form if the local commit has changed.

Open **Dispatched** and select a row to refresh its status, request cancellation or review and save a finished patch. A task whose delivery is uncertain needs a status check before you send another copy. **This worker** shows inbound records by controller fingerprint and lets the worker owner pause or resume new assignments. Existing agents continue.

For a local rehearsal with two loopback peers, run `make mission-setup` and `make agent-dispatch-live-test` on a Linux KVM host with the current ISO. The trial uses a scripted local model. It pauses one worker, requests a task through Mission Control, retrieves a patch from the other worker and verifies that revoking the grant prevents another download.

## What the worker owner controls

A peer registration does not let a controller start agents, even with every desktop scope. Only a separate inbound agent grant allows it, and that grant is independent of the CI grant. The grant fixes:

- **Model configuration.** The worker owner chooses the provider, the model and, for `local`, the OpenAI-compatible endpoint. The controller cannot choose or override them. A request that carries `provider`, `model`, `key` or any other unexpected field is refused.
- **Credentials.** For `openai` and `anthropic`, the worker reads the key from its own [vault](vault.md) at launch. Controllers never send credentials, and none are stored in the grant or returned in replies. A missing key is a definite refusal.
- **Reviewed commits.** The grant lists up to 32 full commit SHAs. The requested commit must be on that list, must exist in the worker's checkout and must be the worker's checked-out `HEAD`. The worker never fetches code from a request.
- **Project.** The grant records the project's root commits. The controller's checkout must have the same root commits.
- **Limits.** Concurrent agents for this controller (1–4), model turns (1–40) and VM lease (300–21600 seconds). The worker's own scheduler capacity also applies. A device-model grant forecasts capacity with the device model reserved.
- **Pause or drain.** `agents-pause` refuses new dispatches from every controller. Agents that are already running continue. `agents-resume` accepts dispatches again.

```sh
# On the worker, after registering the controller as an inbound peer
python3 -m kazeni --repo /path/to/worker/project peers grant-agents controller \
  --provider local --model qwen2.5-coder --endpoint http://127.0.0.1:11434/v1 \
  --commit 0123…full-sha --max-agents 2 --max-turns 16 --lease 3600
python3 -m kazeni --repo /path/to/worker/project peers agents-pause
python3 -m kazeni --repo /path/to/worker/project peers agents-resume
python3 -m kazeni --repo /path/to/worker/project peers agents-inbound
python3 -m kazeni --repo /path/to/worker/project peers revoke-agents controller
```

Revoking the grant or the registration stops new dispatches. Agents that are already running are not cancelled.

## Dispatch from the controller

```sh
python3 -m kazeni peers agent-capacity --worker builder --worker spare
python3 -m kazeni peers agent-dispatch --worker builder --worker spare \
  --commit 0123…full-sha --prompt-file task.md --title "Fix README"
python3 -m kazeni peers agent-status <dispatch-id>
python3 -m kazeni peers agent-cancel <dispatch-id>
python3 -m kazeni peers agent-patch <dispatch-id> -o result.patch
python3 -m kazeni peers agent-list
```

The controller asks each selected worker for capacity in parallel. It then submits to the worker with the most free slots. When two workers have the same number of slots, the order in the worker list decides. Workers that are paused, full, unreachable, missing the commit or bound to another project are skipped. Before a submission is sent, the controller saves it with a random dispatch ID.

- **Definite refusal.** The worker started nothing, so the controller tries the next candidate.
- **Uncertain outcome.** The connection was lost after the request was sent, or the reply was malformed. Dispatch stops with exit code 2, and the record stays `unknown`. It is never submitted to another worker. `agent-status` reconciles it. If the worker has no claim, the controller tombstones the dispatch ID so that a delayed copy can never start. The record then becomes `not-started`.
- **Repeated submission.** A submission with the same ID returns the existing claim and does not start a second agent.

A launch that fails after the worker created a session directory is also reported as uncertain. The worker records it as `failed` for owner review.

## Status and patches

The states are `submitting`, `unknown`, `starting`, `queued`, `running`, `finished`, `failed`, `cancelled` and `not-started`. `finished` requires both a successful VM outcome and a finished agent loop. A clean shutdown after a failed or stopped agent is reported as `failed`.

Claims on the worker are keyed by the controller's certificate fingerprint. A different controller cannot see, cancel or download another controller's dispatch, even when it holds its own agent grant. A finished status includes the patch size and SHA-256. `agent-patch` verifies both after download. The patch limit is 512 KiB.

Agent requests may use frames of up to 24 KiB to carry a task of up to 16 KiB. [Shared inference](shared-model.md) has a separate 256 KiB request limit. Other operations keep the 8 KiB request limit. Submissions, refusals, cancellations, exports and pause changes are appended to the worker's private `access.jsonl`.

## Python interface

The Qt UI and live tests use `kazeni.agent_dispatch`:

| Side | Call |
|---|---|
| Worker | `peers.grant_agents(mission, name, provider=, model=, commits=, endpoint=None, max_agents=1, max_turns=16, lease=3600)`, `peers.revoke_agents`, `set_accepting(mission, bool)`, `accepting(mission)`, `inbound(mission)` |
| Controller | `capacity(mission, workers, expected=None)`, `dispatch(mission, workers, commit=, prompt=, title="", expected=None)`, `status`, `cancel`, `patch`, `records`, `load` |
| Errors | `Ambiguous(OSError)` with `.record`, `NoWorker(LookupError)` with `.attempts`, `PermissionError` and `ValueError` |

`expected` maps each worker name to `peers.destination(mission, name)` as the owner reviewed it. A worker whose pin or endpoint changed since then is skipped. `workers.registrations()` rows include an `agents` grant, and `workers.permissions()` describes it.
