# Storage

Kazeni can show how much disk space its private state directory uses and remove files that finished work no longer needs. Removal is a separate, reviewed step. These commands need no Git checkout and cover every project that shares the state directory.

```sh
python3 -m kazeni storage status
python3 -m kazeni storage plan --days 30 > plan.json
python3 -m kazeni storage reclaim --file plan.json
```

For a custom state directory, add `--state-dir PATH` after `storage`.

## Check usage

`status` reports free space, totals by category and project, and the automatic cleanup policy. Sizes are allocated disk blocks, so a sparse VM disk counts only the space it occupies.

| Category | Contents | Removal |
| --- | --- | --- |
| `vm` | VM working files left in a closed task | Reviewed or automatic |
| `partial` | Interrupted writes and downloads, untouched for at least a day | Reviewed or automatic |
| `cache` | CI dependencies, exported artifact copies and [shared CI caches](ci.md#manage-caches), which can be fetched or made again | Reviewed or automatic |
| `containers` | Layers of [container images](ci.md#approve-container-images) that no approved image or unfinished run uses | Reviewed |
| `ci` | CI logs and artifacts | Reviewed, under the project's saved [retention policy](retention.md) |
| `screenshots` | The last screenshot of a closed task | Reviewed |
| `patches` | Exported patches | Reviewed, after you apply the patch |
| `active` | Files of open tasks | Never |
| `worktrees` | Agent worktree checkouts | Never |
| `records` | Task and objective records, credentials, settings, usage and everything else | Never |

A category total includes files that are still protected. Use `plan` to see what can be removed now.

## Review and reclaim

`plan` changes nothing. It lists up to 256 items, largest first, with their sizes, an expiry ten minutes away and a token. `remaining` counts the items that did not fit. `--days` sets how long ago a task must have closed, or how old a cached file must be. The default is 30 days. Partial and cached files are always at least one day old. For a shared CI cache, the age counts from its last use. Entries of queued and running jobs are never offered.

`reclaim` accepts that exact plan. It checks every item again while holding the task's locks. An item that changed, came into use or gained a reference since the plan is left alone and listed in `skipped`. Removal cannot be undone. If an error interrupts the removal of a VM directory, some of its files may already be gone. Make a new plan to remove the rest.

These are never offered:

- Tasks that are queued, running, suspended, resuming or being cleaned up, and closed tasks with a checkpoint or sealed snapshot.
- Any task mentioned by an objective, CI run, workflow, dispatch, handoff, worktree, review or publication record, by an open task, or as part of a team.
- Patches without a record that you applied that exact export. Every Kazeni interface leaves this record when it applies a patch. Patches applied before 0.47 have none.
- Tasks from older versions that did not record a task mode.

If a record cannot be read, its project is listed under `unavailable` and nothing in it is offered. The shared CI dependency cache is also kept in that case. Kazeni does not follow links, leave the state directory or its filesystem, or touch files with another owner.

A task whose worker stopped unexpectedly can keep its VM files while it is still recorded as open. Kazeni leaves those files alone until the task closes.

## Automatic cleanup policy

The policy is off by default. When enabled, it covers only `vm`, `partial` and `cache` files older than its minimum age, and only while free space is below its threshold.

```sh
python3 -m kazeni storage policy
python3 -m kazeni storage policy --enable --free-mib 10240 --days 7
python3 -m kazeni storage policy --disable
```

A task waiting for a VM slot and the [queue worker](objectives.md) both check the policy. A check that finds too little space scans at most once every five minutes, and stops removing files once free space reaches the threshold. With no waiting task or queue worker, nothing runs.

## Development images

ISO images built from a source checkout are in its `out/` directory, outside the state directory. `storage images` lists their sizes and marks the current default image. It is read-only, and no Kazeni storage command deletes them.

```sh
python3 -m kazeni storage images
```

## Automate with HTTP or MCP

The [Studio control plane](studio-api.md) offers the same operations to a private local owner client. All four need `--allow-admin` and `--allow-private`. The last two also need `--allow-write`.

| Operation | Arguments |
| --- | --- |
| `connect_storage` | none |
| `connect_plan_reclaim` | optional `days` |
| `connect_reclaim` | `items` (the planned item IDs), `days`, `expires_at` and the token as `reviewed` |
| `connect_storage_policy` | `enabled`, `free_mib`, `days` and the policy `stamp` from `connect_storage` |

A client with write access can create its own plan and token. Leave out write access if a person must decide.

## Browser

An invitation with `--scope studio --scope resources` adds **Host resources** to the [Remote Studio](remote-studio.md) overview. It shows free memory and disk space, VM slots and the queue, the reason new VMs are held back, and Kazeni storage by category. Storage totals refresh about once a minute.

The panel is read-only and shows totals for the whole host, without paths or project names. It needs a project-wide invitation. Existing invitations do not gain it, and the browser cannot reclaim space.
