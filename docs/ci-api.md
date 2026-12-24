# Owner-local CI interfaces

The CI HTTP API and CI MCP server operate on the Git repository and Kazeni state directory selected at startup. They use the same run IDs and job records as the CLI and Mission Control. The [CI guide](ci.md) covers the workflow format and runner setup.

Both servers start in read-only mode. Pass `--allow-run` to enable workflow submission, retries and cancellation. The owner selects the Linux image and host policy at startup and [registers Windows images](windows.md#manage-images) with the CLI. Plan and run accept a committed workflow filename and a local Git revision. Downloads read an artifact by run, job and name and verify its recorded integrity before returning the bytes. Review repository content, workflow commands, logs and artifacts as untrusted data.

Runs start asynchronously and return their ID once the coordinator records the run. Poll status for completion. Each server can coordinate up to four runs concurrently, subject to the separate shared VM budget. A run started through the server receives a cancellation request when its server exits cleanly. The CLI and Mission Control can still inspect its saved record. Reading an interrupted run invokes the CI engine's normal recovery.

## Unix socket HTTP API

Run the server on the Linux host as the owner. It binds a Unix-domain socket with mode `0600` in a directory owned by the caller with mode `0700` and checks the caller UID on each connection. An optional `--socket` chooses the path. By default, the socket is `ci-<first 24 characters of the repository hash>.sock` in the Kazeni state directory. Use an existing private directory and a shorter socket path if the Linux pathname limit is reached.

```sh
install -d -m 700 "$HOME/.local/state/kazeni-sockets"
socket="$HOME/.local/state/kazeni-sockets/project.sock"
python3 -m kazeni --repo /path/to/project ci api --socket "$socket"
```

From another terminal, pass the same socket path to the client.

```sh
socket="$HOME/.local/state/kazeni-sockets/project.sock"
curl --unix-socket "$socket" http://localhost/v1/ci/runs
curl --unix-socket "$socket" http://localhost/v1/ci/plan \
  -H 'Content-Type: application/json' --data '{"workflow":"verify.yml","ref":"HEAD"}'
```

| Request | Inputs and result |
| --- | --- |
| `POST /v1/ci/plan` | Optional JSON `workflow` and `ref` strings default to `verify.yml` and `HEAD`. Returns the resolved manifest. |
| `GET /v1/ci/images` | Returns `images`, the Windows runner images with their `name`, `state`, `active`, `edition`, `tools`, `expires_at`, `days_left` and any `message`. File paths are left out. Read-only. |
| `GET /v1/ci/caches` | Returns `entries`, the [shared caches](ci.md#manage-caches) of this project, with the total `bytes` and the limits. File locations are left out. Read-only. |
| `GET /v1/ci/containers` | Returns `containers`, the approved container images with their `reference`, `digest`, `bytes`, `source`, `added_at`, `in_use` and `state`. Read-only. Adding and removing images is limited to the command line. |
| `POST /v1/ci/import` | JSON `workflow`, a filename in `.github/workflows/`, and optional `ref` and boolean `partial`. Returns the translated `yaml`, a `report` and `complete`. `yaml` is null if a part that affects the result cannot be translated, unless `partial` is true. Writes nothing. See [compatibility](actions-compatibility.md). |
| `GET /v1/ci/runs` | Optional `offset` and `limit` query parameters. Default page size 50, maximum 100. Returns `runs` and `next_offset`. |
| `GET /v1/ci/runs/{run_id}` | Returns the run record with per-job state. A job that declares [outputs](workflows.md#pass-values-between-jobs) has them in `outputs` once it has ended. They come from the guest, so treat them as untrusted text. A `skipped` job has the reason in `error`. |
| `GET /v1/ci/runs/{run_id}/logs` | Optional `job` and `offset` query parameters. Returns available `entries` and `next_offset`. |
| `GET /v1/ci/runs/{run_id}/artifacts/{job}/{name}` | Returns the verified bytes as a binary attachment, up to 32 MiB. |
| `POST /v1/ci/runs` | Requires `--allow-run`. Uses the same inputs as plan and returns HTTP 202 with a run summary. |
| `POST /v1/ci/runs/{run_id}/cancel` | Requires `--allow-run`. Sends the cancellation request and returns the current run summary. |
| `POST /v1/ci/runs/{run_id}/retry` | Requires `--allow-run`. Returns HTTP 202 with a new run summary and reuses the saved source and workflow revisions. Optional JSON `failed: true` [reuses the successful jobs](ci.md#retry-only-what-failed). A retry stays local. |

POST bodies use `application/json` and are limited to 8 KiB. Log responses page through JSON-encoded entries with a 192 KiB budget per page. Long lines may span consecutive entries. An offset starts at zero and `next_offset` is null at the end of the current list or logs. For a live run with concurrent jobs, read logs by job because the combined output can change order as steps finish. A graceful server exit removes the socket. If a forced exit leaves a socket file, remove it before restarting once the prior server has stopped.

## Stdio MCP

Configure a local MCP client to launch the following command and keep its stdin and stdout connected to the client.

```sh
python3 -m kazeni --repo /path/to/project ci mcp
```

For both servers, place optional `--state-dir /path/to/state` between `ci` and the server subcommand. The MCP client discovers tools through `tools/list`.

| MCP tool | Arguments |
| --- | --- |
| `ci_plan` | Optional `workflow` and `ref`. |
| `ci_import` | `workflow` and optional `ref` and `partial`. Returns the same result as the HTTP request and writes nothing. |
| `ci_list` | Optional `offset` and `limit`. |
| `ci_images` | None. Lists the Windows runner images as in the HTTP API. |
| `ci_caches` | None. Lists the shared caches as in the HTTP API. |
| `ci_containers` | None. Lists the approved container images as in the HTTP API. |
| `ci_status` | `run_id`. |
| `ci_logs` | `run_id` and optional `job` and `offset`. |
| `ci_artifact` | `run_id`, `job` and `name`. Returns `name`, `encoding` and base64 `data`. Limited to 1 MiB. Use the HTTP API or the CLI for larger files. |
| `ci_run` | Optional `workflow` and `ref`. Available with `--allow-run`. |
| `ci_cancel` | `run_id`. Available with `--allow-run`. |
| `ci_retry` | `run_id` and optional boolean `failed`, which reuses the successful jobs. Available with `--allow-run`. |

Tool inputs are limited to 8 KiB per protocol message. List and log tools use the HTTP pagination format. Artifact downloads are returned to the calling client, which chooses whether and where to save them.
