# Dispatch CI to registered workers

[CI guide](ci.md) · [Worker registration](peers.md) · [Security](security.md)

Kazeni can send a whole CI workflow to one registered worker or schedule its jobs across several registered workers. Both modes are opt-in. The controller plans the workflow locally and requests execution over a pinned, mutually authenticated TLS 1.3 channel. Executing these jobs locally requires a separate local CI run.

The worker owner keeps control. A peer registration with every desktop scope still cannot start CI. Only an explicit inbound CI grant allows it. That grant names the workflows the controller may run and a trusted local ref that supplies their definitions. The worker never downloads code from the request. The exact commit must already be in the worker's own checkout or mirror.

## Grant inbound CI on the worker

First [register both endpoints](peers.md#register-both-endpoints). On the worker, grant CI to the controller's inbound registration:

```sh
python3 -m kazeni --repo /path/to/worker/project peers grant-ci controller \
  --workflow verify.yml --workflow-ref refs/heads/main --max-runs 1
```

- `--workflow` names a file in `.kazeni/workflows/`. Repeat it for each workflow, up to 16. A workflow is accepted only if it lists the `manual` trigger.
- `--workflow-ref` is a ref resolved in the worker's repository each time a run is submitted. Its version of the workflow is the one that runs, whatever the submitted commit contains. Choose a protected branch or a tag you control.
- `--max-runs` caps how many dispatched runs this controller can have starting or running at once, from 1 to 4. The default is 1.
- `--job-commit` enables individual jobs for one reviewed full commit SHA. Repeat for up to 32 commits. When present, this allowlist also limits whole-workflow dispatches. Both modes share the same run limit. Reissue the grant with the commits you want to keep to update the allowlist.

Grants live next to the registration in the worker's private state directory. `peers list` shows them. `peers revoke-ci controller` removes a grant. `peers revoke controller` removes the whole registration. Revocation applies to the next request. It does not stop a run that has already started. Cancel that run locally on the worker with `ci cancel RUN_ID`.

Start the listener with the Linux runner image that dispatched jobs should use. [Register a Windows image](windows.md#manage-images) on the worker to accept Windows jobs. The worker stops offering `windows-x64` when that image is missing, changed or expired. Set `KAZENI_WINDOWS_IMAGE`, `KAZENI_CI_POLICY`, `KAZENI_MAX_VMS` and the OVMF variables in the listener's environment as you would for a local run. The worker's coordinator inherits only those variables.

```sh
python3 -m kazeni --repo /path/to/worker/project peers serve --port 9457 \
  --image /path/to/kazeni-0.62.0-x86_64.iso
```

## Send a whole workflow to one worker

Make the commit available on the worker first, for example by pushing it to the mirror the worker pulls from. Then run:

```sh
python3 -m kazeni ci dispatch verify.yml --ref HEAD --workflow-ref origin/main \
  --worker build-1 --worker build-2
```

The controller plans the workflow with `--workflow-ref` to compute the workflow digest it expects. Use the local ref that tracks the worker's trusted ref. If you omit it, the workflow comes from the commit itself. The worker accepts only an identical workflow digest.

Workers are tried once each, in the order given:

1. The controller asks for the worker's capacity. It skips a worker if the worker is unreachable, refuses, is at its run limit, has no free VM admission slot, lacks memory or KVM, lacks a platform the workflow needs, or has not granted this workflow.
2. It writes a local dispatch record, then submits the commit, workflow filename, workflow digest and a fresh dispatch ID.
3. The worker checks the grant, resolves its trusted workflow ref and checks that the exact commit exists. It compares workflow digests, platforms and capacity again. Then it atomically claims the dispatch ID and starts a detached coordinator.

If the worker refuses, no claim exists and nothing has started. The controller moves to the next worker. If every worker refuses, the command reports each reason and exits nonzero. If the connection fails after the submission was sent, or the worker reports an unexpected error, the outcome is uncertain. The command stops routing, prints the record in state `unknown` and exits with status 2. Run `ci remote status ID` before dispatching again.

The command prints the record and exits once the worker accepts it. Add `--wait` to follow the run until it finishes. With `--wait`, the exit status is zero only for success.

## Schedule jobs across workers

Review the exact code commit and the workflow definition. Make the commit available in each eligible worker's own checkout or mirror. On each eligible worker, add its full SHA to the inbound CI grant.

```sh
python3 -m kazeni --repo /path/to/worker/project peers grant-ci controller \
  --workflow verify.yml --workflow-ref refs/heads/main --max-runs 1 \
  --job-commit "$REVIEWED_COMMIT"
```

Set `REVIEWED_COMMIT` to that same full SHA in the controller shell. List the workers that you want to make eligible for this run.

```sh
python3 -m kazeni --repo /path/to/controller/project ci dispatch verify.yml \
  --distributed --ref "$REVIEWED_COMMIT" --workflow-ref origin/main \
  --worker build-1 --worker build-2 --wait
```

The controller expands the matrix and records the graph and selected worker certificates. A job becomes eligible when every job in its `needs` list succeeds, including every matrix variant of a required job. A failed prerequisite skips its dependents. For ready jobs, the scheduler prefers workers with fewer active jobs from this run and uses the order you provided for ties. Each worker checks that it has the exact commit, granted workflow, matching workflow digest, and the platform and capacity to start the selected job. The worker takes the job's steps, artifacts and dependency names from its trusted workflow revision. The inbound grant authorizes the controller to choose individual jobs at the approved commits and to enforce their order.

Ready jobs wait for temporarily busy or unreachable workers for up to their configured job timeout. A worker runs each accepted job with the normal CI lease and resource controls. `needs` controls order. Each job gets a clean checkout and its worker's own approved dependency cache. Retrieve artifacts with the commands below.

The command prints the parent dispatch ID immediately. The scheduler continues in a detached process. With `--wait`, the command also prints the final status, including each job's worker, dispatch ID and outcome. Cancellation marks pending jobs cancelled and requests cancellation on the original workers.

If a submission reply is lost, the scheduler checks the original worker using the original controller certificate before placing more jobs. It can try a new submission only after the original worker confirms a tombstone for the previous one. If the original worker cannot be reached to reconcile a claim, the run becomes `blocked`. If the local scheduler stops, the run shows `interrupted`. Run the following command to recover either state when the original workers are reachable.

```sh
python3 -m kazeni ci remote resume DISPATCH_ID --wait
```

An accepted job stays on its original worker. If its VM fails, that job fails. If a peer is removed or its certificate changes, the worker owner can still inspect or cancel the job locally.

## Follow a dispatched run

```sh
python3 -m kazeni ci remote list
python3 -m kazeni ci remote status DISPATCH_ID
python3 -m kazeni ci remote wait DISPATCH_ID
python3 -m kazeni ci remote logs DISPATCH_ID --job build
python3 -m kazeni ci remote artifact DISPATCH_ID build binary --output /tmp/binary
python3 -m kazeni ci remote cancel DISPATCH_ID
```

`list` reads local records. For per-job dispatches, `status` and `wait` read the scheduler's recorded job outcomes. Log and artifact requests contact each job's assigned worker. For a whole workflow, status and cancellation also contact the assigned worker directly. Peer requests use the certificates pinned at submission. A worker answers only for dispatches submitted by the same controller certificate.

A status shows the worker's run ID, the job states, the commit, the trusted workflow commit and digest, the image digests and the dependency pins. States are `starting`, `running`, `success`, `failed`, `cancelled`, `not-started` and `abandoned`. Logs are fetched in pages of up to 1 MiB. Artifacts are limited to 1 MiB per file, as in local runs. The controller checks the size and SHA-256 against the status before writing a new file. Cancelling before the run exists prevents it from starting. Cancelling later uses the normal CI cancellation.

**Reconciling an uncertain whole-workflow submission.** `ci remote status` asks the worker about the dispatch ID. If the worker has no claim for that ID, the controller asks it to record a tombstone and marks the dispatch `not-started`. A delayed copy of the submission is then refused. If the claim does exist, the record shows its real state.

**Failure handling.** A coordinator that exits before creating a run is reported as `failed` with its reason. One that dies afterwards leaves the normal [interrupted-run handling](ci.md#workflow-format) to fail the run and clean up its VMs. The worker's access log records every accepted or refused submission and every cancellation.

## What runs where

| Concern | Controller | Worker |
| --- | --- | --- |
| Commit | Resolves the ref and sends the full SHA | Requires the identical SHA in its own repository |
| Workflow | Sends the expected digest | Runs the definition from its trusted ref only if the digest matches |
| Inputs and images | None are sent | Uses its own image, Windows image and `KAZENI_CI_POLICY` |
| Logs and artifacts | Fetches them on demand | Stores them in its private state directory |
| Cancellation | Requests it | Applies it. The owner can also cancel locally |

## Limitations

- Per-job dispatch refuses a workflow whose jobs take [inputs from other jobs](workflows.md#pass-files-between-jobs), because it cannot move files between workers. Whole-workflow dispatch runs every job on one worker and accepts them.
- Per-job dispatch also refuses jobs with [service containers](workflows.md#run-service-containers) or a [container of their own](workflows.md#run-the-steps-in-a-container), because it cannot check that the workers approved the same images. Whole-workflow dispatch uses the images that the worker's owner approved and is refused if one is missing.
- An artifact larger than 4 MiB cannot be downloaded from another worker. Download it on the worker that ran the job.
- Per-job dispatch refuses jobs with [conditions, outputs or `needs` values](workflows.md#run-jobs-under-a-condition), because it starts a job only after success and moves no values between workers. Outputs, variables and conditions of steps work, because they stay inside one job.
- Update workers before you use new workflow fields. An older worker refuses a workflow with fields it does not know.
- Code is never transferred. Keep worker mirrors in sync with your own trusted process.
- The trigger is always `manual`. Forgejo deliveries still run on the machine that verifies them.
- Whole-workflow dispatch requires immediate worker admission. Per-job dispatch can wait for capacity within each job's admission timeout.
- `ci remote logs` returns completed output. Use `ci remote wait` and then fetch logs. Follow-mode streaming is not available.
- Revoking a grant blocks new requests, including status and cancel, but does not stop a run already started.
- The listener runs the worker coordinators as its own detached processes. Stopping the listener does not stop runs already accepted.
- The test suite exercises real repositories, loopback mTLS and detached coordinators. A live tailnet deployment on independent physical machines remains unverified.

## Local integration test

With the Mission Control environment, KVM, firmware and a built ISO, run `make dispatch-live-test`. Two independent loopback listeners serve separate Git clones and project identities. The first lacks a CI grant. The second runs a Linux job in a real disposable VM. The test checks the selected worker, commit, log, artifact contents and VM cleanup. It also checks that a second download uses the [artifact cache](artifact-cache.md) and receives fresh authorization from the worker without transferring the payload again. It does not publish a service to the network.

Run `make distributed-live-test` to grant both workers the same reviewed commit. The test schedules two independent Linux jobs and checks their separate placements, logs, artifact contents and VM cleanup.
