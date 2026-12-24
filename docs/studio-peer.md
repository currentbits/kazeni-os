# Grant Studio access to a controller

A worker owner can let a registered controller call a small set of [Studio operations](studio-api.md) on this worker's project. Requests use the pinned [peers](peers.md) TLS connection. The worker checks the grant again for every call.

Studio access has its own grant. The `status`, `view`, `manage`, `approve` and `control` scopes never allow it, and neither do CI or agent grants.

## Before you start

Register the controller on the worker and the worker on the controller, then start `peers serve` on the worker. See [Register a Mission Control worker](peers.md).

## Grant operations

On the worker, name each operation the controller may call.

```sh
python3 -m kazeni --repo /path/to/worker/project peers grant-studio controller \
  --operation sessions --operation events --operation conversation
```

The command prints the saved grant. If you run it again, the new grant replaces the old one. The following operations are eligible.

| Operation | Access |
|---|---|
| `sessions` | Lists local sessions. Remote dispatch IDs are left out. |
| `capacity` | Reads host capacity and counts. |
| `events` | Pages local session and CI status changes with a cursor. Remote dispatch entries are left out. |
| `conversation`, `reply` | Reads a local session's chat turn or answers it. |
| `preview` | Requests a fresh frame from a running local coding desktop. |
| `patch` | Reads a successful local export. |
| `team`, `broadcast` | Reads a local fleet's team chat or sends a message to it. |
| `cancel` | Requests cancellation of a local task or fleet. |
| `git_status`, `git_diff` | Reads the worker checkout's changes. Nothing is written. |
| `workflows`, `validate_workflow` | Lists saved templates or checks a graph. |

You can't grant operations that contact other computers, take remote dispatch IDs, attach memories or workspace notes, launch agents, or write to the repository or project library. The worker refuses session IDs other than the 24-character IDs of its own local sessions.

## Limit a grant to one session

Add `--session` to confine the grant to a single local session.

```sh
python3 -m kazeni --repo /path/to/worker/project peers grant-studio controller \
  --session 0123456789abcdef01234567 --operation conversation --operation reply
```

A session grant can include only `conversation`, `reply`, `preview` and `patch`. Each call must name exactly that session. Listings, `events`, `team`, `broadcast` and `cancel` can't be limited to one session, because they show or affect other sessions, so they need a grant without `--session`.

## Revoke access

```sh
python3 -m kazeni --repo /path/to/worker/project peers revoke-studio controller
```

Revocation applies to the next call. If you revoke a grant while a call is running, the worker withholds the result. `peers revoke controller` also removes the Studio grant with the registration. `peers list` shows current grants.

## What the controller sees

On the controller, replace `lab` with the worker registration name. These examples assume a grant for listing sessions and reading events.

```sh
python3 -m kazeni --repo . studio --worker lab --allow-private tools
python3 -m kazeni --repo . studio --worker lab call sessions
python3 -m kazeni --repo . studio --worker lab --allow-private watch
```

When the controller connects, the worker reports the grant. The controller offers an operation only if the worker granted it, the controller's own Studio version knows it and both sides agree on its write and private flags. The controller's `--allow-write` and `--allow-private` flags still apply.

The controller pins the worker's exact registration when it connects. If the worker is revoked, re-registered or moved to another address while the connection is open, every later call fails until the controller reconnects.

The worker reports only the error category. Details stay on the worker.
