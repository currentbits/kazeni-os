# Studio control plane

Kazeni 0.48 exposes Studio operations through an HTTP API on a private Unix socket, a stdio MCP server and the `kazeni studio call` command. All three read one shared operation registry, so names, input schemas, access flags and results are the same in each. The Studio MCP server is separate from the task MCP server (`kazeni mcp`) and from the CI interfaces (`kazeni ci api`, `kazeni ci mcp`). These clients never open a TCP listener. An optional [registered worker](studio-peer.md) receives requests through its existing peer listener.

Each server acts on the Git project given by `--repo` and on the Kazeni state directory given by `--state-dir`. Review conversation text, patches, previews and workflow content as untrusted data.

## Access flags

Every server and command starts in read-only mode for non-sensitive data.

| Operation kind | Required flags |
| --- | --- |
| Read | none |
| Sensitive read | `--allow-private` |
| Write | `--allow-write` |
| Sensitive write | `--allow-write` and `--allow-private` |

[Connect administration](connect.md#use-the-cli-http-or-mcp) also requires `--allow-admin`. Without it these operations are absent from discovery and dispatch, even with both private and write access. Administration is local to the owner project and cannot be combined with `--worker` or `--session`. Exported client profiles always exclude administration.

The listing (`tools`, `GET /v1/studio/operations` and MCP `tools/list`) shows only the operations the current flags permit. The MCP server never lists or accepts a forbidden tool. The HTTP API and CLI reject a forbidden operation with a permission error that names the missing flags. The operation layer checks the same flags again.

## Limit a client

Each repeated `--only` adds an operation to this client's list. These filters also apply to discovery and streaming. They cannot enable a private read or write without its flags. To expose only one session's conversation and read-only preview to a trusted MCP application, replace the example ID with the local session's 24 hex digits.

```sh
python3 -m kazeni --repo . studio --allow-private \
  --session 0123456789abcdef01234567 --only conversation --only preview mcp
```

Local `--session` allows only the matching session's thread metadata, draft, conversation, reply, preview, export and [desktop controls](studio-controls.md). A package decision also needs `--only package_decide`, because the agent in that session could otherwise approve its own request. Listings, team messages, cancellation and applying a patch can affect other work and are excluded. Use `--only` to narrow this further. The server checks every request. These switches restrict the interface you start. A program with full shell access as your user can start a different interface.

To target a registered worker, first [grant operations on that worker](studio-peer.md). Then add `--worker NAME` before `tools`, `call`, `watch`, `serve` or `mcp`. The client connects only to that registration. A failed connection never falls back to local execution.

```sh
python3 -m kazeni --repo . studio --worker lab --allow-private tools
python3 -m kazeni --repo . studio --worker lab --allow-private --only events watch
python3 -m kazeni --repo . studio --worker lab --allow-private --only sessions serve
```

The HTTP socket remains on the controller. Peer grants apply independently of any desktop, CI or coding grant. Restart long-running clients after changing grants to refresh their advertised operations. Revocation takes effect on the worker before the next request.

[Worker profiles](connect-profiles.md#pinned-workers) include `--worker-generation` with the exact registration ID. Studio verifies it before discovery. A missing or replaced registration prevents the command from connecting.

## Operations

Run `python3 -m kazeni --repo . studio --allow-private --allow-write --allow-admin tools` to print the full registry and JSON input schemas. Each operation takes one JSON object. Lists with `offset` and `limit` start at zero and return up to 100 items per page.

| Area | Shared operation names |
| --- | --- |
| [Recent Studio projects](studio-projects.md) (admin) | `connect_projects`, `connect_remember_project`, `connect_forget_project` |
| [Project backlog and recovery](objectives.md#manage-a-project-backlog) (admin) | `connect_backlog`, `connect_update_backlog`, `connect_plan_resume_objective`, `connect_resume_objective` |
| [Host storage](storage.md#automate-with-http-or-mcp) (admin) | `connect_storage`, `connect_plan_reclaim`, `connect_reclaim`, `connect_storage_policy` |
| [Managed spending](usage.md#manage-limits-from-the-owner-interfaces) (admin) | `connect_budget`, `connect_plan_budget`, `connect_set_budget`, `connect_plan_prices`, `connect_set_prices` |
| [Objectives](objectives.md#automate-an-objective) (admin) | `connect_objectives`, `connect_objective`, `connect_plan_objective`, `connect_start_objective`, `connect_cancel_objective`, `connect_objective_review`, `connect_dispatch_objectives`, `connect_plan_publish`, `connect_publish` |
| [Browser access](remote-studio.md#automate-invitations) (admin) | `connect_browser_invite`, `connect_browser_grants`, `connect_browser_dashboard`, `connect_browser_revoke` |
| [Remote development](#remote-development) (admin) | `connect_files`, `connect_read_file`, `connect_save_file`, `connect_guest_terminal`, `connect_plan_agent`, `connect_launch_agent` |
| [Reviewed Git changes](#remote-development) (admin) | `connect_git_status`, `connect_git_diff`, `connect_git_update_index`, `connect_git_review_commit`, `connect_git_commit` |
| Connect devices (admin) | `connect_devices`, `connect_identity`, `connect_register`, `connect_probe`, `connect_grant`, `connect_clear_grant`, `connect_revoke` |
| Connect profiles (admin) | `connect_profiles`, `connect_choices`, `connect_save_profile`, `connect_delete_profile`, `connect_export`, `connect_test` |
| [Agent Command Centre](agent-command-centre.md#automate-the-overview) | `command_overview` (local private read) |
| Sessions and fleet | `sessions`, `capacity`, `timeline`, `cancel` |
| Activity and requests | `events`, `pending_requests`, `workers` |
| Local CI | `ci_runs`, `ci_status` |
| Desktop lifecycle | `desktop_status`, `suspend`, `resume` |
| Desktop control | `desktop_take`, `desktop_release`, `desktop_key`, `desktop_type`, `desktop_click`, `package_decide` |
| [Agent Studio library](agent-studio.md) | `threads`, `thread`, `update_thread` |
| Chat and desktop | `conversation`, `live_conversation`, `reply`, `team`, `broadcast`, `preview` |
| Workflow editor | `workflows`, `validate_workflow`, `save_workflow`, `delete_workflow` |
| Agent and fleet launch | `plan_launch`, `launch` |
| Export review | `patch`, `review_patch`, `apply_patch` |
| Git changes | `git_status`, `git_diff`, `git_update_index` |
| Project context | `memories`, `save_memory`, `delete_memory` |
| Local workspaces | `workspace_list`, `workspace_create`, `workspace_rename`, `workspace_notes`, `workspace_delete` |
| Sharing and comparison | `workspace_offer`, `workspace_publish`, `workspace_unpublish`, `workspace_available`, `workspace_preview`, `workspace_pull` |
| Coordinator recovery | `remote_runs`, `set_recovery`, `recover` |

Only `sessions` and `capacity` are available by default. Every current write requires **both flags**. Grant them only to a trusted owner client. They allow starting VMs, sending messages, changing saved data, sharing notes, applying patches, changing the Git index, taking desktop control and deciding package requests. Keep this socket and server out of agent guests. A review token checks that the inputs match the reviewed data. A client with write access can obtain its own token. Use a read-only client if the owner must make the final decision elsewhere.

### Return to an agent

Use `connect_projects` to list the owner's recent checkout paths and selected conversation IDs. `connect_remember_project` records the server's own checkout and accepts an optional `session` from that project. `connect_forget_project` forgets the current checkout without deleting any sessions. All three require private local administration. The last two also require write access. They do not change the server's project or grant access to another checkout.

`live_conversation` needs private access and a local session ID. The result adds a provisional `partial` string to `conversation`. It works with a matching local session filter. Poll for updates, replacing the previous text each time. The MCP name is `studio_live_conversation`. Existing worker grants exclude these four operations.

```sh
python3 -m kazeni --repo . studio --allow-private --allow-admin call connect_projects
python3 -m kazeni --repo . studio --allow-private call live_conversation --json '{"session":"0123456789abcdef01234567"}'
```

For individual local model launches, the optional `stream` flag defaults to true. Use the same setting during review and launch. See [server compatibility](agent-stream.md#server-compatibility).

### Save a draft

1. Call `threads` with optional `query`, `include_archived`, `offset` and `limit`. Summaries include `has_draft`. The text stays out of the list.
2. Call `thread` with the 24-character local `session` ID. Review the returned `draft` and `stamp`.
3. Call `update_thread` with the same `session`, the reviewed `stamp` and one or more of `title`, `draft`, `pinned` and `archived`. An empty title restores the original title. An empty draft clears the saved text. If the stamp changes, read the current version before resolving the conflict.

All three operations require `--allow-private`. Writes also require `--allow-write`. A local session filter permits only the individual read and update. Registered workers cannot request these operations. The corresponding MCP tools are `studio_threads`, `studio_thread` and `studio_update_thread`.

### Build and launch a workflow

Save the following as `graph.json`. The two independent assignments feed the third, whose output goes to the lead. The API uses zero-based indexes for `needs`. Each assignment can depend only on earlier assignments, and a patch cannot feed multiple successors.

```json
{
  "workflow": {
    "title": "Release notes",
    "prompt": "Check the final notes against the implemented changes.",
    "children": ["Summarize fixes", "Summarize features", "Combine the two drafts"],
    "needs": [[], [], [0, 1]],
    "limit": 16,
    "minutes": 30
  }
}
```

```sh
python3 -m kazeni --repo . studio --allow-private call validate_workflow --file graph.json
python3 -m kazeni --repo . studio --allow-private --allow-write call save_workflow --file graph.json
```

The save result contains `template_id` and `stamp`. Provide both fields alongside `workflow` for updates, or just those two fields to delete. Templates appear in the [visual editor](agent-workflows.md) for the same project and state directory.

For a fleet, pass `{"model":"your-local-model","template_id":"<saved ID>","team_chat":true}` to `plan_launch`. For one chat-enabled agent, pass `{"model":"your-local-model","prompt":"Check the release notes","turns":8,"minutes":15}`. The optional `endpoint` defaults to `http://127.0.0.1:11434/v1`. Studio automation currently accepts local HTTP loopback model servers only. It accepts no provider credentials.

Review the returned commit, model, prompts, deadline and context. To start, send the original arguments to `launch` with the returned `token` in an additional `reviewed` field. A changed commit, template or included context requires a fresh review. Check `sessions` before retrying an interrupted launch. Repeating an accepted launch can start another VM.

### Follow the session and review changes

1. Use the returned `id` as `session`. Fetch `conversation`, then send `reply` with that session, the current non-null `turn` and your `text`. Stale turns are rejected. A local session ID has 24 hex digits. A 32-digit dispatch ID routes conversation, reply, cancellation and patch requests to its pinned worker.
2. While watching a running local coding VM, call `preview` with `session`. Retry after about a second while `pending` is true. Read `captured_at` and base64 PNG `data` on success. Stop polling when the view closes. Team history and broadcasts use a chat-enabled fleet leader's session.
3. For a successful local export, examine the files and diff from `review_patch`. Use `apply_patch` with `session` and the token as `reviewed` to modify the working tree. This leaves the index and HEAD unchanged.
4. Choose a changed path from `git_status`. Review `git_diff` with `path` and `staged:false` to stage a change, or `staged:true` to unstage it. Pass the same pair and the token as `reviewed` to `git_update_index`. Recheck the diff if it changed.

### Context and remote workflows

- Search `memories` by `query`. Supply `title`, `text` and optionally `pinned` to `save_memory`. To edit or delete, include `memory_id` and its latest `stamp`. Pins affect interactive defaults. Automated launches include only explicit `memory_ids` and require both `workspace_id` and `include_notes:true` to send workspace notes.
- Create a workspace with `name`. Pass its ID in `workspace` and its current `revision` to rename, replace `notes` or delete. For [workspace sync](workspace-sync.md), review `workspace_offer` before publishing and `workspace_preview` before pulling. Each write takes the original arguments and the returned token as `reviewed`. Listing available versions, comparing and pulling contact the named worker.
- Inspect `remote_runs` before changing [coordinator recovery](remote-workflow.md#automatic-recovery). Set `enabled` for the project, then separately with a `run_id` for each selected run. The `recover` operation performs one scan. Restarted coordinators can contact registered peers.

## Command line

```sh
python3 -m kazeni --repo /path/to/project studio tools
python3 -m kazeni --repo /path/to/project studio call sessions
python3 -m kazeni --repo /path/to/project studio --allow-private call conversation --json '{"session":"..."}'
python3 -m kazeni --repo /path/to/project studio --allow-private --allow-write call reply --file reply.json
```

`--file -` reads the arguments from standard input. A successful call prints the JSON result and exits 0. A failure prints `{"error": ..., "status": ...}` to standard error. The exit status is 3 when access flags are missing and 1 for other failures. `--image` selects the desktop image that operations use when they start a session.

## Unix socket HTTP API

```sh
python3 -m kazeni --repo /path/to/project studio serve
```

The server binds `studio-<first 24 characters of the project hash>.sock` in the Kazeni state directory. That directory must be owned by the caller with mode `0700`. The socket has mode `0600`, and the server checks the peer UID on each connection. The socket path is fixed to the state directory. If it exceeds the Linux limit of 107 bytes, choose a shorter `--state-dir`. A graceful exit removes the socket. The server accepts up to 12 concurrent connections, including four event streams. It serializes project operations while letting streams wait independently. With `--worker`, the socket name uses a hash of the project and worker name. Use the printed path for that target.

```sh
socket="$HOME/.local/state/kazeni/studio-<hash>.sock"  # Use the path printed by serve.
curl --unix-socket "$socket" http://localhost/v1/studio/operations
curl --unix-socket "$socket" http://localhost/v1/studio/operations/sessions \
  -H 'Content-Type: application/json' --data '{"limit":10}'
```

| Request | Result |
| --- | --- |
| `GET /v1/studio/events` | Server-Sent Events with optional `Last-Event-ID`. Requires access to `events`. |
| `GET /v1/studio/operations` | `{"operations": [...]}` with the permitted operations and their input schemas. |
| `POST /v1/studio/operations/{name}` | The operation result. An empty body means `{}`. |

Request bodies must use `application/json` and are limited to 64 KiB. Only `connect_save_file` allows a 1 MiB JSON envelope for escaped text. Query parameters, chunked bodies and requests with an `Origin` header are refused. Errors return `{"error": message}` with one of these statuses.

| Status | Meaning |
| --- | --- |
| 400 | Invalid JSON, duplicate keys, schema mismatch or an invalid value |
| 403 | Missing access flag or a browser origin |
| 404 | Unknown endpoint, operation or target |
| 405 | Wrong method for the endpoint |
| 413 | Request body over the operation limit |
| 415 | Body is not `application/json` |
| 429 | Four event streams already open |
| 500 | Internal failure. File system details are not returned. |

## Stdio MCP server

```sh
python3 -m kazeni --repo /path/to/project studio mcp
python3 -m kazeni --repo /path/to/project studio --allow-private --allow-write mcp
```

The server reports itself as `kazeni-studio`. Each permitted operation appears as a tool named `studio_<operation>` with the same input schema. Write tools have `readOnlyHint: false`. Results arrive as JSON text and, for protocol version 2025-06-18 and later, as `structuredContent`. A ready preview sends metadata and a native MCP image block, with the full JSON object in structured results. Operation failures return `isError: true` with the same message the HTTP API would send. Messages are limited to 65 KiB.

## Limits

JSON input nests at most 32 levels. Duplicate keys, `NaN` and `Infinity` are refused. A result can be at most 8 MiB of JSON. Desktop PNGs are limited to 4 MiB before base64 encoding.

## Remote development

Use [Remote Studio](remote-studio.md) for a paired browser. The following owner operations run through the local CLI, private HTTP socket and stdio MCP. Use `--allow-private --allow-admin` for the `connect_*` operations below. Saving, launching, staging, unstaging, committing and all terminal operations also require `--allow-write`. The usual `plan_launch`, `launch`, `patch`, `review_patch` and `apply_patch` permissions are unchanged.

| Operation | Arguments and result |
| --- | --- |
| `connect_files` | Optional `query` and `offset` return up to 100 tracked paths, the total and the offset. |
| `connect_read_file` | Supply `path` to get the relative path, text and current `stamp`. |
| `connect_save_file` | Send those same fields with the edited text. Returns the new stamp. A stale stamp fails. |
| `connect_guest_terminal` | Supply `session` and `action`. Use `open` to receive `handle`, `screen` and `running`. Pass the handle to `poll`, `write` or `close`. Only `write` takes `data`, up to 4096 UTF-8 bytes. |
| `connect_browser_dashboard` | Pass the `device` from `connect_browser_grants`. Returns only the projects and sessions covered by that grant. Unavailable projects retain their name and ID. |
| `connect_plan_agent` | Specify `provider` (`local`, `openai`, `anthropic`), `model`, `prompt`, `turns` (1–40), `minutes` (1–60) and optional `title`. Only local models may specify `endpoint`. Returns the commit, model, provider and review token. |
| `connect_launch_agent` | Repeat the plan arguments with the token in `reviewed`. Hosted launches use the owner vault and can incur charges. |
| `connect_git_status` | Optional `offset` pages through 50 visible tracked changes at a time. Returns branch, commit, recent history and any blocking condition. |
| `connect_git_diff` | Pass `path` and `staged` to review the file patch. |
| `connect_git_update_index` | Repeat the diff arguments with its token in `reviewed`. Pass `staged: false` to stage an unstaged change or `staged: true` to unstage a staged change. |
| `connect_git_review_commit` | Pass `message`. Check the returned staged patch, author, branch, parent commit and message before proceeding. |
| `connect_git_commit` | Repeat the message with the review token in `reviewed`. Returns the new local commit ID. |

For example, run the following command to review a file. The same arguments work with `POST /v1/studio/operations/connect_git_diff` and the MCP tool `studio_connect_git_diff`.

```sh
python3 -m kazeni --repo /path/to/project studio --allow-private --allow-admin \
  call connect_git_diff --json '{"path":"README.md","staged":false}'
```

The owner interfaces recheck review tokens against the current inputs. Browser reviews also expire after five minutes and are single-use. After an interrupted write, check the project or session state before repeating it.

Keep a single HTTP server or MCP process alive across terminal calls. For an interactive shell from the CLI, use the following command from a TTY of at least 80 columns and 24 lines. Press **Ctrl+]** to leave.

```sh
python3 -m kazeni --repo /path/to/project studio --allow-private --allow-admin --allow-write terminal TASK_ID
```
