# Manage an objective

An objective turns a goal into a reviewed team launch for one project. The team works from one Git commit, exports a combined text patch and can run CI on that patch. The coordinator lives on the Linux worker. It continues when the tab closes or the gateway stops.

## Invite a browser

Set up the [private gateway](remote-studio.md#pair-a-browser) and use the same host account, checkout and state directory. Choose a tool-capable local model.

```sh
python3 -m kazeni --repo /path/to/project remote invite alice@example.com \
  --scope studio --scope agent --scope review --scope objectives \
  --model YOUR_LOCAL_MODEL --endpoint http://127.0.0.1:11434/v1
```

This project-wide grant permits reading **all** objectives in the project, starting and cancelling teams, running eligible CI workflows and reviewing exports. Existing invitations gain no permissions. The same scopes apply to any additional projects in the invitation. Grant access only to trusted collaborators.

The owner can also [authorize hosted inference](remote-studio.md#use-a-hosted-model). Each member uses the fixed provider and model. The provider can receive source code, task text and command output, and each turn can cost money. Limits apply per objective. A grant can start more than one objective.

## Approve a plan

1. Open **Objectives** in the project. Choose **New objective**. Enter a short title, a goal and a way to check success.
2. Keep the default implementation and testing assignments or write two to four distinct assignments. The automatic split uses predefined roles. Each agent receives the goal. In sequence, the next worker sees earlier changes. In parallel, workers start independently from the base. Give parallel workers separate files to reduce conflicts.
3. Choose 1–60 minutes for the team's shared lease and up to 40 total model turns. Each worker and the lead need at least one turn. The lead receives any remainder. The host schedules VMs according to available resources, so waiting for VM capacity after dispatch counts toward the lease.
4. Optionally enter a committed workflow filename such as `verify.yml`. Leave it blank to skip automatic CI. Inspect the workflow at the chosen commit before approving it.
5. Optionally queue the objective, allow one repair or request a local branch. All three are off by default. Repair and branch creation require CI. The browser needs the additional `branch` scope to request the branch.
6. Review the model, goal, assignments, base commit, limits, automation and jobs. Approve once. Browser approvals expire after five minutes. If a launch response is interrupted, check the list before trying again.

Open a team member to inspect its session. The lead integrates the worker exports inside another guest. **Cancel** asks the coordinator to stop outstanding team work or CI. Signing out or revoking a device blocks future requests. Work that was already approved can continue. If the coordinator is interrupted, check the original sessions and CI runs before starting a replacement.

## Run assignments on other workers

**Status: preview.** Scripted-worker tests cover this path. On 22 December 2026 the live trial passed on the 0.47.0 image with two loopback workers on one host. It covered a combined patch with CI and a local branch, and a patch conflict. No multi-host tailnet trial has been run.

The owner can send an objective's assignments to [registered workers](peers.md) and combine the results on this machine. Each worker needs its own copy of the project checked out at the approved commit, and an [agent grant](agent-dispatch.md#what-the-worker-owner-controls) that lists that commit. Add the names as `workers` when planning. An empty list keeps the whole team on this host.

```sh
python3 -m kazeni --repo /path/to/project studio --allow-admin --allow-private \
  call connect_plan_objective --json '{
    "title":"Improve empty search results",
    "goal":"Display the search term when nothing matches and add regression tests.",
    "assignments":["Update the search view.","Add regression tests in tests/test_search.py."],
    "strategy":"parallel", "turns":12, "minutes":30,
    "provider":"local", "model":"YOUR_LOCAL_MODEL", "workflow":"verify.yml",
    "workers":["builder","laptop"]
  }'
```

Planning contacts every selected worker. The review lists its name, certificate pin, endpoint, commit, provider, model, turn limit, lease and chat setting. The source at that commit is used on those machines, and they receive the goal and assignments. Their model providers can receive that text too. The review token covers all of these details. Resume a paused worker before planning, because it does not report its grant.

- **Assignments** must be independent. Choose `parallel`. `sequence` is refused with remote workers.
- **Placement** uses [remote fleet scheduling](remote-fleet.md#delivery-guarantees). The worker with the most free capacity is preferred. A paused or full worker, or one holding new guests for lack of memory, is skipped until it reports capacity.
- **Changes after review** exclude a worker. Kazeni compares its registration, pin, endpoint, commit list and grant with the review immediately before each submission. A grant edited in the moment between that check and the submission is not detected.
- **Limits.** `minutes` covers placement and remote work. The combining guest then gets its own lease of the same length. `turns` applies to the combining agent. Each worker's grant sets the turn limit and lease for its assignment.

Returned patches are untrusted. Kazeni checks each digest and applies the same size, format and path limits as CI verification before saving the patch as a team session. When every assignment has finished, one disposable guest on this machine applies the patches in assignment order and the lead agent reviews the result. CI, repair, branch creation and publication then work as usual on the combined patch. The host checkout is not used.

If one worker fails, the others finish and their verified patches are kept. If patches conflict, the objective fails and names the assignment that did not apply. Open the team sessions to review the individual patches. Cancelling before placement sends nothing. Cancelling later asks each worker to stop. If a worker cannot be reached within two minutes of cancellation or the time limit, the objective ends and tells you which worker to check. Its own lease still applies.

`connect_objective` returns `workers` and a `remote` record with the fleet ID and each assignment's worker, dispatch, state and note. It does not include pins or endpoints. The fleet also appears in `remote-fleet list`, where you can cancel its outstanding work after an interruption.

Browser grants cannot choose workers. They can view the worker names and states of an objective the owner started.

## Resume queued work

A queued plan waits up to 24 hours before dispatch. The team lease begins at launch. By default Kazeni tries the oldest waiting plan first and runs one queued objective per checkout at a time. It checks the original checkout identity, commit, model settings and workflow again. Cancel the queued item explicitly to withdraw approval. Revoking a browser does not cancel approved work.

Submission starts a local dispatcher. To resume waiting items after restart, enable the optional user service on an installed worker with the default state directory.

```sh
systemctl --user enable --now kazeni-objectives.service
```

The service runs while the owner's user manager is active. For a source installation or a different state directory, run `python3 -m kazeni remote --state-dir /path/to/private/state queue-worker` under that account. Only waiting items resume. If a team may have started, inspect its sessions and CI before deciding whether to launch again.

## Manage a project backlog

Add `--scope backlog` to an objective invitation to view the running queued team and up to 50 waiting approvals in dispatch order. Choose **Pause** before adding several objectives to prevent immediate dispatch. Use **Move to front** on a waiting item, then **Resume** to let the worker process approved plans independently. Each plan is pinned to its own reviewed base. One objective’s branch does not become the next objective’s checkout.

Pausing does not stop running teams, prevent direct launches or extend the 24-hour approval window. The order and pause state survive restarts. A stale change is refused. Refresh before trying again. To withdraw a single approval, cancel that objective. The optional `budget` scope adds a [read-only spending view](usage.md#manage-limits-from-the-owner-interfaces).

## Recover a coordinator

With the `recover` scope, open an interrupted objective and choose **Review recovery** when available. Check the original team, commit and export or CI result, then choose **Approve recovery**. Kazeni can wait for an existing team, use a completed lead export or reconcile the original completed CI result. Initial verification can start once if the record proves it had not begun. It needs a usable Windows image if the workflow has Windows jobs.

For [remote assignments](#run-assignments-on-other-workers), recovery reads the saved dispatch records. It reconciles an uncertain delivery with its worker and sends it again only if that worker confirms it never started. Assignments that were never sent can still be placed within the original time limit. The combining guest starts once if no such guest was created before the interruption.

Recovery never starts a replacement team, repeats an uncertain CI run, requests a paid repair, creates a branch or publishes. Cancelled work, incomplete launches and ambiguous checkpoints require manual inspection. Check original sessions and runner state before considering a new launch. A failed guest with no recoverable export cannot be recreated from an objective record alone.

## Check the result

CI reads the workflow from `.kazeni/workflows/` at the approved base. It requires a manual trigger and local Linux or Windows jobs without secrets or private dependency inputs. One workflow can use both. Each job gets the same base and the exact combined patch. CI uses the workflow's own job timeouts after the team finishes. A normal CI retry cannot reproduce an objective check without its export.

Windows jobs need a [usable Windows image](windows.md#manage-images) on this machine, even when assignments run on other workers. Planning is refused if the image is missing, changed or expired. The queue checks it again before the team starts, and CI checks it before each guest. If the image becomes unusable while the team works, the objective stops before CI and keeps the export. Fix the image, then [recover the objective](#recover-a-coordinator). The agents themselves always work in Linux guests. The host [builds the patched source](windows.md#check-a-patch) for Windows jobs.

Only complete, nonempty Git text patches within the [patch review limits](studio-api.md) are supported. The verifier rejects edits to `.kazeni`, `.kazeni-deps` and the workflow and action directories of GitHub, Forgejo and Gitea. The host checkout and index stay untouched.

Choose **Review export** to inspect the diff and copy the pull request draft. The draft includes the objective, assignments, CI status, base commit and patch digest. A failed check can still produce a draft. Read the result and remove private project details before sharing it. A changed export requires a new review. Applying a patch requires separate `apply` access and confirmation in **Changes**. Use the [Git view](remote-studio.md#review-git-changes) or your normal workflow to commit. Alternatively, use the verified branch flow below.

When **repair** is enabled, one failed check can start a fresh guest with the original export, failed job names and bounded step exit information. It has up to eight additional model turns and 15 minutes. A hosted model can incur additional charges. A completed repair gets one new run of the same workflow. It counts as passed only if every job and step that had failed ran again and succeeded, because a patch can change a value that a [condition](workflows.md#use-expressions) depends on. CI can also pass with skipped jobs in the first run. The page and the pull request draft then name them. Inspect both runs and the latest diff. If branch creation was selected, successful CI creates `kazeni/objective-<session>` at the verified export with the approved commit as its parent. A branch conflict leaves the export available for review.

## Publish a pull request

On the worker, configure one HTTPS destination per project. Choose `github` or `forgejo` and supply an owner/repository URL without a `.git` suffix. The command prompts for a repository write token. Use a narrowly scoped token and keep it out of command arguments. The owner can also pipe it with `--stdin`. Kazeni uses a separate local age identity in private project state.

```sh
python3 -m kazeni --repo /path/to/project remote publisher-set github https://github.com/OWNER/REPO --base main
```

Add both `--scope branch` and `--scope publish` to an objective invitation only for a trusted publisher. Review the verified patch and edit the title and description. Check the exact destination, base, branch, files and text before confirming. This sends project data externally and can trigger remote CI. The configured base must still point at the approved commit and the remote branch must be new. The service checks the remote tree and parent. The remote commit ID can differ from the local ID.

GitHub publication supports SHA-1 repositories and regular or executable files. Forgejo publication supports regular non-executable files. A partial or interrupted write blocks another attempt for that objective. Inspect the remote branch and pull requests before taking further action. Run `python3 -m kazeni --repo /path/to/project remote publisher-clear` to remove the destination and stored token. This leaves existing remote changes in place.

## Automate an objective

These [Studio operations](studio-api.md) require local owner access with `--allow-admin --allow-private`. Queue changes, recovery, starting, dispatching, cancelling and publishing also require `--allow-write`. HTTP uses `POST /v1/studio/operations/OPERATION` on the owner socket. MCP uses the same name prefixed with `studio_`.

```sh
python3 -m kazeni --repo /path/to/project studio --allow-admin --allow-private \
  call connect_plan_objective --json '{
    "title":"Improve empty search results",
    "goal":"Display the search term when nothing matches and add regression tests.",
    "assignments":[], "strategy":"sequence", "turns":24, "minutes":30,
    "provider":"local", "model":"YOUR_LOCAL_MODEL", "workflow":"verify.yml"
  }'
```

| Operation | Input and result |
| --- | --- |
| `connect_plan_objective` | Use the fields above. Optional fields include `workflow`, the local model's `endpoint` the list of `workers` and the booleans `queue`, `repair` and `branch`. An empty assignments array uses two default roles. The result includes a review token. |
| `connect_start_objective` | Repeat the original arguments, adding `reviewed` with that token. Returns the lead `session` ID. |
| `connect_objectives` | Optional `offset` lists up to 20 project objectives, newest first. |
| `connect_objective` | Pass `session` for progress, team members, job states and the CI run ID. |
| `connect_cancel_objective` | Pass `session` to request cancellation. Check progress until the objective ends. |
| `connect_objective_review` | Pass `session` for the pinned patch, digest, base commit, PR title and body. |
| `connect_backlog` | Read `paused`, `active`, `revision`, `total` and the first 50 waiting `items`. |
| `connect_update_backlog` | Pass the latest `revision` and `action` of `pause`, `resume` or `first`. Include `session` for `first`. |
| `connect_plan_resume_objective` | Pass a recoverable `session` for review text and a token. |
| `connect_resume_objective` | Send the same `session` and the token as `reviewed`. |
| `connect_dispatch_objectives` | No arguments. Try the oldest waiting objective once. Returns whether more work is pending. |
| `connect_plan_publish` | Send `session`, `title` and `body` for the verified local branch. Read the returned review and token. |
| `connect_publish` | Repeat the reviewed session, title and body with the token in `reviewed`. On success, returns the remote branch, commit and pull request link. |

Titles accept 120 characters. The goal accepts 4096 UTF-8 bytes and each assignment accepts 1536. Use `sequence` or `parallel`. The owner can set `objectives`, `agent` and `review` to true with a fixed model in `connect_browser_invite`.

## Test locally

Run `python3 -m unittest discover -s tests -p 'test_objective*.py'` with PyYAML installed. For a live trial, build the image, run `make mission-setup`, configure [Chromium and Playwright](remote-studio.md#test-without-publishing) and run `make objective-live-test` on a KVM host. The trial uses a throwaway Git project, a scripted model and a simulated Tailscale identity. It checks queued dispatch, sequential handoffs, a failed check, repair, the rerun, local branch, draft review, the original checkout and guest cleanup. It publishes nothing.

### Try remote workers

Run `QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python scripts/objective-remote-test.py` on a KVM host with the built image. Two loopback peers use separate checkouts, state directories and certificates. The trial checks both remote guests, the combining guest, CI, the local branch, unchanged checkouts and cleanup. Add `--conflict` to check a patch conflict. All guests share the host, so assignments can run one after the other when memory is short.

For separate tailnet machines, prepare the same project on each one. The command prints an identical commit on every machine.

```sh
# On every machine
python3 scripts/objective-remote-test.py --prepare /path/to/trial

# On each worker, after exchanging identities and registering the controller
python3 -m kazeni --repo /path/to/trial peers grant-agents controller --provider local \
  --model trial --endpoint http://127.0.0.1:8099/v1 --commit PRINTED_COMMIT --max-turns 3
python3 -m kazeni --repo /path/to/trial peers serve
python3 scripts/objective-remote-test.py --serve-model 8099   # in another terminal

# On the controller, using the state directory whose identity the workers registered
python3 scripts/objective-remote-test.py --repo /path/to/trial --state-dir /path/to/state \
  --worker alpha=100.64.10.1:9457 --certificate alpha=alpha.pem --fingerprint alpha=ALPHA_SHA256 \
  --worker beta=100.64.10.2:9457 --certificate beta=beta.pem --fingerprint beta=BETA_SHA256
```

Follow [worker registration](peers.md) to exchange and confirm the certificates. Omit `--certificate` and `--fingerprint` for a worker that is already registered. The controller cannot inspect guest cleanup on another machine, so check it there. This multi-host procedure has not been run.
