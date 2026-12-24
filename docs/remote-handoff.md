# Hand off a remote agent's patch to another worker

[Remote coding agents](agent-dispatch.md) · [Remote fleets](remote-fleet.md) · [Worker registration](peers.md) · [Mission Control handoffs](mission.md#approve-a-follow-up)

Kazeni 0.32 can continue a finished [remote dispatch](agent-dispatch.md) on another registered worker. You fetch the source agent's verified patch, review it, write the next task and send the patch to a different worker. That worker's fresh VM starts at the same base commit and applies the patch inside the guest before the agent's first turn. The new export is cumulative against the original base commit.

## In Mission Control

Open **Workers → Dispatch agent → Dispatched**. Refresh the source agent's status and choose **Hand off…** once a finished patch is available. Inspect the changed files, diff and digest. Select another registered worker, verify its fingerprint, then choose **Check worker**. Write instructions and select **Send patch and task**.

The recipient appears under **Dispatched** and on the [live topology](fleet-dashboard.md). Choose **Reconcile** if delivery is uncertain. After the agent finishes, refresh its status and select **Review patch**. Each further manual handoff requires a new review. A [remote workflow](remote-workflow.md) can instead receive advance approval for future transfers in its sequence. Manual and workflow reviews are kept separate. An open manual review blocks automatic transfer from that dispatch.

## How it works

1. **Fetch.** `handoff-fetch` refreshes the source dispatch and downloads its patch. It uses the certificate pin and address saved in the dispatch record. The download must match the size and SHA-256 digest the worker reported. The controller keeps a private copy (mode 0600) and opens a handoff in `review`. Fetching the same source again returns the same open handoff, even when two fetches run at once.
2. **Review.** `handoff-show` prints the record, the changed files and the exact patch. Treat the patch as untrusted code.
3. **Choose a worker.** `handoff-capacity` lists the selected workers. Each one is marked eligible or shown with a reason. The source worker is never eligible. A worker needs the separate handoff opt-in, the base commit in its reviewed list and free capacity.
4. **Submit.** `handoff-submit` needs the digest of the patch you reviewed, the successor task and one or more workers. The controller checks again that the stored patch and the source record still match that digest. It then dispatches one agent with the same base commit. The task can be up to 16 228 bytes. The worker appends a short note telling the agent to inspect the inherited diff.
5. **Follow.** `handoff-status`, `handoff-cancel` and `handoff-patch` work like their `agent-*` counterparts. `handoff-patch` returns the recipient's export, which includes the inherited changes.

The recipient worker uses its own grant for the provider, model, turns and lease. As with any dispatch, the controller never sends a provider, model or credential. The source conversation, packages and processes are not transferred. Only the reviewed patch and your new task are sent.

## What the recipient worker owner controls

Handoffs need an explicit opt-in on top of the normal [agent grant](agent-dispatch.md#what-the-worker-owner-controls):

```sh
python3 -m kazeni --repo /path/to/worker/project peers grant-agents controller \
  --provider local --model qwen2.5-coder --endpoint http://127.0.0.1:11434/v1 \
  --commit 0123…full-sha --allow-handoff
python3 -m kazeni --repo /path/to/worker/project peers handoff-inbound
```

Without `--allow-handoff`, the worker refuses both staging and handoff submissions. The base commit must be on the grant's reviewed list and present in the worker's repository. The checked-out `HEAD` may differ, because the handoff VM is prepared at the exact base commit. The other grant checks still apply: project identity, pause, concurrency and host capacity.

A patch can be larger than one peer message, so the controller uploads it in 16 KiB chunks, in order, under the new dispatch ID. The worker checks the grant, project and commit before it writes any bytes. It also enforces these limits:

- At most 512 KiB per patch, verified against its SHA-256 digest when complete.
- At most one pending upload per allowed concurrent agent, for each controller certificate.
- At most 4 MiB of pending uploads across all controllers, and at least 64 MiB of free disk left.
- Uploads expire after one hour. Only the controller certificate that started an upload can continue or use it.

A staged upload alone never starts anything. The agent starts only after an `agent_submit` that names the staged digest. Once the dispatch claim exists, the worker deletes the staged copy. Repeating the same submission returns the existing claim. A submission with a different digest is refused.

## Uncertain delivery and recovery

Handoffs use the [dispatch reconciliation rules](agent-dispatch.md#dispatch-from-the-controller):

- **Definite refusal.** Examples are a worker without the opt-in, a refused upload, a changed registration or a launch that created no session. Nothing started, so the controller tries the next selected worker. If none accepts, the handoff returns to `review` with the reasons.
- **Uncertain outcome.** The connection was lost after the submission was sent, the reply was malformed or the linked record went missing. The handoff becomes `unknown` and keeps its dispatch ID. It cannot be submitted again or discarded. `handoff-status` reconciles it. If the worker never claimed the ID, the controller tombstones it, which also removes any staged copy. The handoff then returns to `review`, and the attempt is listed under `previous`. You can then submit it again yourself.

## Commands

```sh
python3 -m kazeni peers handoff-fetch <dispatch-id> [-o reviewed.patch]
python3 -m kazeni peers handoff-show <handoff-id>
python3 -m kazeni peers handoff-capacity <handoff-id> --worker spare --worker gpu-box
python3 -m kazeni peers handoff-submit <handoff-id> --worker spare --worker gpu-box \
  --prompt-file next.md --title "Add tests" --patch-sha256 <reviewed-digest>
python3 -m kazeni peers handoff-status <handoff-id>
python3 -m kazeni peers handoff-cancel <handoff-id>
python3 -m kazeni peers handoff-patch <handoff-id> -o cumulative.patch
python3 -m kazeni peers handoff-list
python3 -m kazeni peers handoff-discard <handoff-id>
```

`handoff-submit` exits with status 2 on an uncertain outcome. `handoff-discard` removes a handoff that has no active or uncertain agent. The dispatch records stay.

## Records

The controller keeps handoffs in `agent-handoff-out/` under its task directory. Each record identifies the source dispatch, worker, fingerprint and base commit. It also stores the patch size, digest and file summary, your task and title, and the linked dispatch and its state. The linked dispatch record also names the handoff and the patch digest. On the worker, the VM session records `restored_from: remote:<dispatch>` and the patch digest.

## Limits

- One recipient per submission. Fan-out to several workers is not supported.
- The base commit is the source dispatch's commit. Rebasing onto a newer commit is not supported.
- A chain of handoffs keeps the same base commit. Each patch is cumulative.
- Physical multi-host validation and a KVM trial with a real model remain open.
