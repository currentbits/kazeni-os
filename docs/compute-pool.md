# Run a coding task on a compute pool

**Experimental since 0.60.** Give Kazeni one coding assignment. It tries the current machine first, then an approved worker if local resources are busy. Follow the same request in Mission Control and a project-scoped MCP client. The task gets one disposable Linux VM and a bounded model session. You decide whether to apply its patch.

The pool is off by default. A preview never submits an assignment, reserves a slot, queues work or calls a model. [Manual dispatch](agent-dispatch.md) works independently. A real two-machine T3 Code trial remains open.

## Set up the pool in Mission Control

Kazeni 0.62 adds a setup dialog. On 0.61, use the [command line](#start-locally). Both paths use the same project approvals.

1. Select the project. For remote placement, [register the worker and arrange a grant](#approve-a-worker-for-previews) for the checked-out commit first.
2. Open **Fleet → Compute pool → Set up pool**. Choose **Local only**, **Use approved workers when busy** or **Preview approved workers only**. In the last two modes add up to four workers in preference order. For submissions, choose the controller model, turn limit and lease.
3. Choose **Review setup**. This asks the selected workers about capacity and grants. Check the full commit, certificate fingerprints, addresses, models and limits. A hosted model can receive project material and incur charges. Use **Edit setup** to change the selection. **Enable pool** checks the worker terms again and saves the reviewed choices.
4. Choose **Preview capacity** to see where a new assignment could start. Use **Disable pool** to stop new placements under that approval. Existing requests stay available for follow-up.

### Start from a coding form

In the ordinary coding agent form, **Launch** still uses the local form settings. If submissions are approved for the current commit, enter the assignment and choose **Review pool placement**. Only the title and instructions carry over. The pool uses its own reviewed models, credentials and limits. Workspace notes and pinned memories stay out of the draft.

Check the destinations in the review. You can restrict this assignment to the current computer. A dirty checkout needs explicit confirmation to omit uncommitted changes. **Submit one task** starts placement. If the approval changes, reopen the form and review it again. If a submission reply is lost, keep the same request ID.

Select a request to see why it waited or moved to a worker. Queue age updates locally. **Check status** asks for the latest result. The last worker reply is the controller's time of receipt of a verified task response. A timeout leaves that time unchanged. An unanswered request can still be running.

## Start locally

Run these commands from the Kazeni source tree with an absolute path to the Git checkout you want to check.

```sh
project=/path/to/project
python3 -m kazeni --repo "$project" pool preview --local-only
python3 -m kazeni --repo "$project" pool status
```

A new project is local-only. The explicit `--local-only` switch skips all peer requests even when remote previews are enabled. Status reads the active approval from private project state.

Check the full commit in the output. Staged, unstaged or untracked changes block a preview. After reviewing what would be omitted, use `preview --committed-only` to consider only the checked-out commit. This does not stage, stash or copy changes.

## Approve a worker for previews

1. Use [peer registration](peers.md) to pin the machines' certificates. Each needs its own checkout of the same project at the same commit. Discovery gives no permission.
2. On the worker, [grant the controller agent access](agent-dispatch.md#what-the-worker-owner-controls) for the full commit. That grant also allows manual dispatch. The worker owner chooses the model destination, concurrency, turn limit and lease. The worker keeps its own credentials.
3. On the controller, review one to four registered workers. Repeat `--worker` in preference order. Review sends a capacity request with the project's Git root commit IDs and the pool protocol version. It sends no prompt, project files or credentials.

```sh
python3 -m kazeni --repo "$project" pool review --worker builder
```

Check the certificate fingerprint, address, port, commit, model, destination and limits. A loopback model URL refers to the worker. A future coding assignment could share project content with the chosen provider. Only standard loopback API paths, the on-device model and the supported fixed cloud destinations are eligible.

4. Copy the `review` value from that output and enable this exact selection. A new review replaces the pending one. The active selection stays in effect until you enable its replacement or disable the pool.

```sh
python3 -m kazeni --repo "$project" pool enable REVIEW_ID
python3 -m kazeni --repo "$project" pool preview
python3 -m kazeni --repo "$project" pool preview --gpu require --min-vram-mib 8192
```

The review ID is single use. A new commit needs a new review. The controller checks each approved pin and address before connecting and checks the worker's current grant and model terms on each preview. Use `pool disable` to forget both the active selection and any pending review. To remove the worker's separate authorization for manual dispatch, revoke the agent grant on the worker.

## Read the decision

| Decision | Meaning |
| --- | --- |
| `local` | The [scheduler](scheduling.md) sees room here, including any required GPU. Local capacity takes priority. |
| `remote` | Local work would wait and an approved worker reports room. The selected name appears in `worker`. |
| `wait` | No eligible destination currently reports room. Check the local and worker reasons before previewing again. |
| `blocked` | Resolve the project, checkout, policy or scheduler issue first. A remote worker cannot bypass a controller quota. |

Worker probes run in parallel. The reported `age_s` includes the whole batch. A batch that takes 15 seconds or longer is stale. Paused workers, changed approvals, missing grants, incompatible versions and different commits cannot qualify. Both sides must support pool protocol 2 with durable claims and the submit, status, abandon, cancel and patch operations. Preview approvals from the earlier experiment need a new review.

Both machines account for queued jobs, project quotas, CPU, memory, disk and [host pressure](desktop-pressure.md). Add `--device-model` for local on-device inference. Remote estimates use the worker's model grant. Among eligible workers, [GPU preference](gpu-scheduling.md) comes first, then free slots and finally review order. Even `--gpu reserve` only checks availability here. The estimates can change before a real start.

A busy controller can start new remote work only while it has at least 1 GiB of available memory within the tighter host or cgroup limit and 512 MiB of free space for pool state. Severe memory pressure also holds new offloads. The controller checks again after contacting workers. The assignment waits until enough resources return. Existing claims remain available for status and cancellation through their original destination.

## Enable assignments

A worker-only review authorizes previews. To allow submissions, name the model to use on the controller as well. This example uses a local OpenAI-compatible endpoint. Replace the model name with one the endpoint serves. Omit `--worker builder` for local work only.

```sh
python3 -m kazeni --repo "$project" pool review --worker builder \
  --local-model qwen-coder --endpoint http://127.0.0.1:11434/v1 \
  --max-turns 16 --lease 3600
python3 -m kazeni --repo "$project" pool enable REVIEW_ID
```

Check **both** model destinations and the full commit before enabling the review. The local provider can also be `device`, `openai` or `anthropic`. Use `--provider` with the corresponding model name. Cloud credentials come from each machine’s own [vault](vault.md). A cloud provider may receive the prompt and relevant committed material and charge for the request. The worker's limits are independent of the controller model's limits.

Open **Fleet → Compute pool** in Mission Control to check capacity, review and submit an assignment, refresh a request, cancel it or inspect the verified patch. You can also use the command line.

```sh
commit=$(git -C "$project" rev-parse HEAD)
request=$(python3 -c 'import secrets; print(secrets.token_hex(16))')
printf '%s\n' "$request"
python3 -m kazeni --repo "$project" pool submit "$request" --commit "$commit" \
  --prompt 'Correct the greeting in greeting.sh and run sh check.sh.'
python3 -m kazeni --repo "$project" pool list
python3 -m kazeni --repo "$project" pool show "$request"
python3 -m kazeni --repo "$project" pool patch "$request"
```

Use `pool cancel "$request"` to stop a pending or active request. A completed result wins if the task finished before cancellation. `pool disable` clears placement approval. Unsent tasks can no longer start under that approval. Existing tasks keep their original destination for status, cancellation and patch retrieval. Keep the peer registration and grant available until those tasks finish.

### What happens if a connection drops

Keep the request ID. Retry the **same submission with the same ID** or check its status. Changing the assignment under that ID is refused. A new ID means a new task.

- **Queued.** The controller remembers the assignment privately and revisits local capacity first. The default placement deadline is 600 seconds. Set `--timeout` from 1 to 3600 seconds. A queue runner can continue after the client exits. After a host restart, list the tasks or check a request to resume pending work. A queued task can expire or be cancelled without a launch.
- **Checking original worker.** The controller recorded the destination before sending. A missing reply or an empty status cannot trigger a second launch. The worker must confirm a durable refusal or record that the request can never start there before the controller tries another destination. After a durable refusal, the same worker can qualify again following a 30-second pause and a fresh capacity check. The new claim has its own internal ID and the task keeps the original request ID. An unreachable worker can leave the task unresolved beyond the placement deadline. Restore its original registration and grant to reconcile it.
- **Cancellation pending.** The controller remembers the cancellation. It checks the original worker until the outcome is known. A disconnected machine cannot confirm cleanup.
- **Finished.** A patch is checked against the request, worker identity, commit, byte count and SHA-256 receipt, then checked for applicability using an isolated Git index. A changed HEAD marks it stale. Inspect the patch before applying it yourself. A successful check says nothing about whether the code is safe to run.

Local state includes the prompt while it waits for placement, the task title, reviewed destinations and request history. Treat the state directory as private. A controller restart must use the same project checkout, state directory and identity. Do not copy or delete active request records.

## Use a project-scoped MCP client

You can test the local command before adding it to T3 Code. Run this from the Kazeni source tree using the Python environment that will serve the connection.

```sh
python3 -m kazeni --repo /absolute/path/to/project pool check-client
```

The check starts a local stdio server and verifies its identity and advertised tools. It does not call any tools, contact workers, change T3 Code settings or start a model. Use the returned `configuration` for this project only. The default exposes just the preview. To export task tools, approve submissions for this commit and run the check with `--tasks`. This connection can start billable work and read patches. Keep its configuration private because it contains local paths. For a custom state directory put `--state-dir /absolute/path` between `pool` and `check-client`.

In a new T3 Code session call `kazeni_pool_preview` and compare the reported commit with your project. The local check alone cannot verify the client's configuration or a remote worker.

For a separate [T3 Code project connection](clients.md#t3-code), use a Python environment with this development version of Kazeni installed. Set the command to its absolute Python executable and supply these arguments, replacing the project path.

```json
["-m", "kazeni", "--repo", "/absolute/path/to/project", "pool", "mcp"]
```

This starts with only `kazeni_pool_preview`. The server binds to the specified project. It filters worker addresses, fingerprints, model settings and unrecognized reasons from the result. To allow a trusted client to submit billable work and read patches, append `"--tasks"` to the argument list. The client cannot change approvals.

| Tool | Input |
| --- | --- |
| `kazeni_pool_preview` | No arguments |
| `kazeni_pool_submit` | A new 32-character lowercase hexadecimal `request_id`, full `commit` and `prompt` |
| `kazeni_pool_list` | No arguments |
| `kazeni_pool_status`, `kazeni_pool_cancel`, `kazeni_pool_patch` | The original `request_id` |

For a dirty checkout, review the changes before explicitly setting `committed_only` to true. Use `local_only` for a task that must stay on the controller. The [guest connection](clients.md) is separate. Ordinary T3 Code conversations are never routed through this server.

## Rehearse the failure cases

Run `python3 -m unittest -v tests.test_pool_jobs tests.test_pool_placement tests.test_scheduler tests.test_host_pressure` to exercise admission with simulated CPU, RAM and disk readings. The tests use the real scheduler and a loopback worker to check the local reason under each limit, simultaneous saturation, automatic queue recovery, project quotas, controller headroom and claim reconciliation. They use simulated VM starts and leave desktop latency measurement to the [installed system trials](reliability.md#measure-the-desktop-under-load).

On an x86-64 KVM host with the current guest image, run `make mission-setup` and `make pool-live-test`. The rehearsal uses a disposable Git fixture, a scripted model, two loopback identities and a real scheduler reservation. It drops a reply after worker acceptance, reopens the controller, counts claims and VM boots, checks the patch in a separate clone, cancels a second task and returns to local execution. It does not establish two-machine performance.
