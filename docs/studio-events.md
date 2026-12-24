# Watch Studio status

Use the Studio `events` operation with `--allow-private` to follow saved status for the current project. Studio exposes the same feed through `studio --allow-private watch`, the HTTP Server-Sent Events endpoint at `GET /v1/studio/events`, and the MCP `studio_events` tool. See [Studio interfaces](studio-api.md) for access and connection details.

A poll accepts an optional `cursor` and a `limit` from 1 to 100. The default is 50. Save the returned cursor after processing the page, then use it for the next poll. Poll immediately while `more` is true. An empty page with `more: false` means you have read through the last observation available to that poll.

| Response field | Meaning |
| --- | --- |
| `cursor` | Opaque project-local position for the next request, accepted up to 4096 characters. Use it as supplied. |
| `items` | Status observations in sequence order. Older observations may describe a state that has since changed. |
| `more` | Another page was available when the response was formed. |
| `reset` | This is an initial request, or the cursor is invalid, belongs to another project, or has fallen behind retention. Replay restarts at the oldest retained observation. Clear any accumulated view or reload the relevant Studio lists if you need current state after a reset. |

Each item has an integer `sequence`, a `kind`, and a local record `id`. Status items have a `state` selected from a fixed vocabulary. An unfamiliar value appears as `unknown`. A `removed: true` item means a record left the monitored set.

| Kind | Additional status fields |
| --- | --- |
| `session` | `outcome` and `agent_state` may be null. `approval`, `question`, and `waiting` indicate requests or saved wait states. |
| `dispatch` | The state comes from the controller's last saved remote dispatch record. |
| `ci` | `jobs` maps saved job states to counts. |

Polling updates a private journal under the project's Kazeni state directory. The journal retains the last 1024 observations across calls and processes. Each poll monitors up to 128 records per kind, selected by the modification time of their primary status files. Records can leave that set when newer records displace them. Unchanged records are identified by their file metadata without opening their JSON again. A simultaneous poll can read the last journal update while another caller samples the project.

The observations come from snapshots of local files. Transitions between samples can be missed, and records being replaced, unreadable or larger than 8 MiB may lag until a later sample. The journal samples only local files and does not reconcile interrupted processes. When you select a worker, the controller requests each page over the pinned connection. Worker pages omit saved dispatch records, so a page may be empty even when more records follow. It exposes fixed status values, IDs, counts and flags. Titles, paths, prompts, questions, package names, worker names, job names, logs and errors are excluded.

## Follow changes

```sh
python3 -m kazeni --repo . studio --allow-private watch --once
python3 -m kazeni --repo . studio --allow-private watch --cursor "$cursor"
```

The first command prints a single page. Set `cursor` to its returned value. The second prints a JSON line on connection and when changes arrive. Use Ctrl+C to stop.

For HTTP, start `python3 -m kazeni --repo . studio --allow-private --only events serve` and set `socket` to the printed path. Omit the header for the initial connection.

```sh
curl --no-buffer --unix-socket "$socket" -H "Last-Event-ID: $cursor" http://localhost/v1/studio/events
```

Each `studio` event contains one JSON page and uses its cursor as the event ID. Ignore idle comment lines. An open stream checks roughly once a second when caught up. If the connection closes, check the grant and reconnect with the last processed ID. For MCP, call `studio_events` with `{}` initially, then pass the last cursor in `{"cursor":"..."}`. Each call returns one page.
