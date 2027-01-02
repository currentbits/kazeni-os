# Compute pool handoff trial

Use this runbook to test the 0.62 development branch on two independent Linux x86-64 KVM hosts. Host A runs T3 Code, the controller and local guests. Host B runs the worker and remote guests. The project is disposable and inference uses a scripted loopback model on each host. T3 Code uses its own MCP-capable provider to call the pool tools. The independent trial remains open until both hosts and T3 Code complete the checks below. Automatic placement remains experimental.

## Prepare the hosts

On both hosts, use the same Kazeni source revision and guest ISO, check KVM access and follow [peer setup](peers.md) to connect the hosts over a private tailnet. Confirm that A can reach the trial listener on B and that both have enough free memory and disk to run a guest. Plan to restart A during the trial. Use a host where a restart is acceptable.

From the Kazeni source checkout on each host, run the following. Record the trial path privately so you can set it again in other terminals and after the restart. Compare the printed fixture commit on both hosts. Check the ISO returned by the last command and compare its digest across the hosts. Commands in new terminals use the same variables and functions, with the original trial directory.

```sh
make mission-setup
py="$PWD/out/mission-venv/bin/python"
tool="$PWD/scripts/pool_trial.py"
trial="$(mktemp -d "$HOME/kazeni-pool-trial.XXXXXX")/trial"
commit=$("$py" "$tool" "$trial" init)
printf '%s\n' "$commit"
"$py" -c 'from kazeni.controller import IMAGE; print(IMAGE)'

pool() { "$py" -m kazeni --repo "$trial/project" pool --state-dir "$trial/state" "$@"; }
peer() { "$py" -m kazeni --repo "$trial/project" peers --state-dir "$trial/state" "$@"; }
sample() { "$py" "$tool" "$trial" inspect "$@"; }
new_request() { "$py" -c 'import secrets; print(secrets.token_hex(16))'; }
```

On each host run the model in a dedicated terminal. The test uses port 17435 on loopback. Keep the model running while guests use it and restart it on A after the controller restart.

```sh
"$py" "$tool" "$trial" model --port 17435
```

Run `peer identity` on each host. Exchange the **public** certificates and compare fingerprints over a trusted channel. The commands below use the received certificate files and fingerprints. Permit the worker's port over the tailnet for A.

On B, register the controller, grant the fixture commit, and keep the listener running. The grants allow one guest at a time with a 300-second lease.

```sh
peer register controller "$controller_cert" "$controller_pin"
peer grant-agents controller --provider local --model trial \
  --endpoint http://127.0.0.1:17435/v1 --commit "$commit" --max-turns 40 --lease 300
"$py" "$tool" "$trial" serve
```

On A, open the fixture checkout in T3 Code. Make sure a new project's local-only preview makes no claims and launches no guests. Register B, review the exact commit, worker and model limits, then enable that review. The address uses B's Tailscale IPv4 and the listener's default port is 9457.

```sh
pool preview --local-only
peer register builder "$worker_cert" "$worker_pin" --address "$worker_tailnet_ip"
pool review --worker builder --local-model trial \
  --endpoint http://127.0.0.1:17435/v1 --max-turns 3 --lease 300
pool enable "$review_id"
pool check-client --tasks
```

Use the review ID from `pool review` for `review_id`. Add the `kazeni-pool` command and arguments returned by `check-client` to **this project** in T3 Code under **Settings → Tools**. Start a new MCP-capable session. Call `kazeni_pool_preview` with `{}` and compare the full commit with the fixture. The trial uses this project connection throughout. The [T3 Code client setup](clients.md#t3-code) and [pool tool list](compute-pool.md#use-a-project-scoped-mcp-client) describe the connection.

## Move a task to B and restart A

1. On A, reserve its one desktop-first scheduler slot in a separate terminal with `"$py" "$tool" "$trial" reserve --seconds 900`. Release it with Enter when indicated below. The reservation consumes a slot without opening a guest. In T3 Code, run the preview again and require `remote` with `builder` and zero local slots.
2. On A, generate `request=$(new_request)`. Give the request ID privately to B. Stop B's ordinary listener with Ctrl+C and restart it using `"$py" "$tool" "$trial" serve --drop-reply "$request"`. The fault applies to that request. It drops the first accepted reply and holds further reconciliation for that claim until the listener restarts. The worker model and VM supervisor stay up.
3. In T3 Code call `kazeni_pool_submit` with that `request_id`, the full `commit`, `timeout` of 600 and the exact prompt `Change greeting.sh to print ready, then run check.sh.` Save these fields privately for the replay. Require the response to show the original ID, the local wait reason, `builder` and `checking`. B's listener prints `{"fault": "accepted_reply_dropped"}` once. `sample worker "$request"` on B must report one claim. Save the initial controller sample with `sample controller "$request"` on A.
4. Restart A while the worker holds replies. Reopen the same fixture, using its original state and project connection. Restart A's model and re-reserve A's slot for the later cases. Ask T3 Code for `kazeni_pool_status` with the original ID and require `checking`. Check for zero task sessions on A. Restart B's listener with plain `serve`, then repeat the exact submission in T3 Code using the original ID and fields. Require the same worker claim and task on subsequent checks.
5. On A, capture the first placement observation with `sample controller "$request" --wait-placed` after restoring the listener and replaying the submission. Wait for `finished` through T3 Code. Open `kazeni_pool_patch` and inspect the greeting change. Independently validate the pool receipt and apply the patch in a throwaway clone with `"$py" "$tool" "$trial" verify "$request"`. Run `sample controller "$request"` on A and `sample worker "$request"` on B. Require zero starts on A, one claim and one start on B, completed cleanup, and an unchanged fixture on both hosts.

## Repeat with failures

Use a fresh ID from `new_request` for each case. Use the same exact greeting prompt and 600-second placement window unless the case says otherwise. Keep the controller slot reserved until the paused-worker test releases it. If the reservation ends, re-establish it between cases and confirm zero local slots before submitting again. After each case, collect `sample controller "$request"` and `sample worker "$request"`, and compare the cumulative `total_vm_starts` with the previous sample on each host.

| Case | Action | Required result |
| --- | --- | --- |
| Cancel a running guest | Submit `Wait for the operator to cancel this assignment.` through T3 Code. Wait until the worker sample shows `running: true`, then call `kazeni_pool_cancel` using the request ID. | One worker claim and one worker start. Check `cancelled` through T3 Code, worker cleanup within 60 seconds of cancellation and no export. A starts zero guests. |
| Incompatible worker | Restart the listener on B with `serve --incompatible`. Preview and submit through T3 Code. Cancel the queued test before starting the normal listener again. | Preview shows an unsupported pool capability, submission waits, and the request has zero claims and starts. This case injects a different protocol version into the worker's real TLS capacity response. |
| Mismatched commit | On B create a detached empty commit using the commands below. Preview and submit through T3 Code, then cancel while queued. Restore B to the fixture commit before the next case. | Preview reports that the worker HEAD differs. Zero claims and starts. `fixture_unchanged` is false on B during the deliberate mismatch and true after restoration. |
| Revoked grant | On B run `peer revoke-agents controller`. Preview and submit through T3 Code, then cancel while queued. Reissue the exact original grant before the next case. | No eligible worker and zero claims and starts. A private `pool preview` can confirm the peer's permission refusal. |
| Expired VM lease | Submit `Keep this disposable assignment running until its lease expires.` and wait for the worker VM to start. Keep A reserved and let the 300-second worker lease end. | One worker claim and one worker start, then controller `failed` and worker outcome `expired`. Require zero controller starts, no patch and worker cleanup within 60 seconds of lease expiry. |
| Expired placement deadline | On B run `peer agents-pause`. On A submit the greeting prompt with a 10-second placement window and leave A reserved. | The queued request reaches `expired` and starts no guests on either machine. |
| Paused worker and automatic recovery | Leave B paused. Submit the greeting prompt through T3 Code and require `queued`. Run `sample controller "$request" --wait-placed` in a separate terminal, then release the reservation on A with Enter. Avoid T3 Code or CLI status and list calls on the request until the observer returns. | The journal moves to local execution on its own. Require one controller start, zero new worker claims or starts, a verified patch and cleanup. Afterward run `peer agents-resume` on B. |

On B, create and restore the deliberately different commit. Run the middle trial before the final checkout.

```sh
git -C "$trial/project" checkout --detach "$commit"
git -C "$trial/project" -c user.name='Kazeni Trial' -c user.email=trial@example.invalid \
  commit --allow-empty -m 'Create a different worker HEAD'
# Run the mismatch case, cancel the queued job, then restore B.
git -C "$trial/project" checkout --detach "$commit"
```

For completed work, call the matching T3 Code status and patch tools before running the fixture verifier. Inspect both checkouts with `git status --porcelain` and `git diff --cached --exit-code`. During the cancellation and lease trials, also check that the worker sample reports no patch and that both samples report `all_clean: true` once settled.

## Record and clean up

Record the source revision, guest image digest, T3 Code version, date, and whether the two hosts are physical machines. For each case record the result, the placement observation time where available, launch and claim counts per host, patch verification and cleanup. On A, `placement_observed_s` is the time from submission to confirmed placement observation, and `request_age_s` is the time from submission to a later sample. These times include any deliberate reply hold and restart. Cleanup after guest completion or lease expiry uses the clock on the host that ran the guest. Time cancellation from the cancel call until the worker sample reports cleanup. Record anything you could not measure as unmeasured.

Share only the JSON from `inspect` and `verify` and a short case summary with host labels A and B. These commands emit counts, timings, fixed states and fixture checks. Keep raw T3 transcripts, CLI JSON, stderr, addresses, public key pins, request IDs, state directories and model or peer logs private. Record separate results for physical 16 GB desktop tests.

Cancel any outstanding requests with their original IDs. Keep the model, peer registration and grant available until reconciliation and cleanup finish. Confirm all tracked requests are terminal and both hosts report `all_clean: true`. Then disable the trial pool on A, remove the trial project's connection from T3 Code, revoke the trial registrations and stop the trial listeners and models. The disposable directories can be removed after collecting evidence.

## Same-host KVM rehearsal

If B is unavailable, run `make mission-setup` and `make pool-live-test` on a KVM host. To choose the image and collect a shareable JSON result, run the command below. Give `--report` a new file each time. Add `--lease-expiry` to also run a worker guest until its 300-second lease expires.

```sh
out/mission-venv/bin/python scripts/pool-live-test.py \
  --image /absolute/path/to/guest.iso --report out/pool-live-result.json
```

The rehearsal uses one physical host, two temporary checkouts, pinned loopback TLS, a scripted model and a real scheduler reservation. It includes a submitting process that exits after the lost reply and a detached queue runner that recovers a request with the worker still paused. A successful run verifies the claim, boot and cleanup counts plus patch application in spare clones. This measures neither independent-host networking nor operation from T3 Code. Publish it as a same-host rehearsal and leave the independent trial open.
