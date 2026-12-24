# Kazeni Connect profiles

Kazeni 0.37 lets the owner save named connection profiles for T3 Code and Solenta. A profile describes one [Studio MCP](studio-api.md#stdio-mcp-server) connection. It records the client, target, operation list, optional session and required access flags. Mission Control renders the saved profile as client settings for you to review, copy or export.

Kazeni does not edit client configuration, insert keys or tokens, start agents or change worker grants. You paste the reviewed settings into the client yourself.

## Build a profile

1. Open **Workers → Kazeni Connect → Client profiles** in Mission Control and choose **New profile**.
2. Enter a name and choose **T3 Code** or **Solenta**.
3. Choose **This computer** or a registered worker as the target.
4. Tick each Studio operation the client may use. Labels show which operations are `write`, `private` or `session`-scoped.
5. Optionally enter one local 24-character session ID. Every selected operation must then be session-scoped.
6. Turn on **Allow private reads** and **Allow writes** only when the selected operations need them. Kazeni refuses to save a profile that is missing a required flag or enables one that no selected operation needs.
7. Choose **Save**. The right-hand pane shows the exact saved settings.

Admin-gated operations are never offered in a profile. Worker targets offer only operations a worker can grant through [Studio peer access](studio-peer.md). The worker grant still decides which ones the connection receives.

## Review, copy and export

**Copy JSON** and **Export…** become available after saving. Export writes a new file and refuses to overwrite an existing one. T3 Code settings use the `mcpServers` object. Solenta settings use a list with `transport: "stdio"`. Both follow the [client export](clients.md) convention:

```sh
/bin/bash -c 'cd -- "$1" && shift && exec "$@"' kazeni-studio <kazeni checkout> <python> -m kazeni \
  --repo <project> studio [--state-dir DIR] [--allow-private] [--allow-write] \
  [--worker NAME --worker-generation GEN] [--session ID] --only OP [--only OP ...] mcp
```

## Test the connection

**Test connection** starts the exported command with only `PATH`, `HOME` and `XDG_STATE_HOME` in its environment. It completes the MCP `initialize` handshake and requests `tools/list`, then stops. It never calls a tool. The test fails if the server identity is not `kazeni-studio`, if it offers a tool outside the profile or if it offers no tools. If a selected operation is missing from the worker grant, the command can refuse to start. Check the grant and the operation list, then test again.

## Pinned workers

A worker profile records the worker registration's generation when you create it or change its target. Exported settings pass that value as `--worker-generation`. Studio compares it with the current registration before opening a remote connection.

If the worker is revoked or registered again, the profile is marked **re-pin needed**. Copy, export and testing are refused until you review the new registration, tick **Re-pin current worker registration** and save. Ordinary edits keep the previous pin. Clients you already configured with the old settings cannot connect to the new registration.

## Storage

Profiles are stored as one private JSON record per profile in `connect-profiles/` under the project's Mission Control state directory. The directory has mode `0700` and files have mode `0600`. Kazeni refuses to store profiles inside the checkout. Each save checks the version you loaded. A change or deletion in another window is reported as a conflict instead of being overwritten. A project keeps up to 50 profiles. Unreadable records are skipped and reported.

## Interfaces

`kazeni.connect_profiles` provides JSON-safe functions for Mission Control and the [shared operation registry](connect.md#use-the-cli-http-or-mcp).

| Function | Result |
| --- | --- |
| `list_profiles(mission)` | `{"profiles": [{id, stamp, name, client, target, operations, session, allow_private, allow_write, pinned, stale, stale_reason}], "problems": [...]}` |
| `save_profile(mission, profile, profile_id=None, stamp=None, *, repin=False)` | `{"id", "stamp"}` |
| `delete_profile(mission, profile_id, stamp)` | `{"deleted": id}` |
| `export_profile(mission, profile_id)` | `{id, stamp, name, client, client_name, server, config, settings, setup, warnings}` |
| `test_profile(mission, profile_id, timeout=10, *, stamp=None)` | `{"tools", "expected", "missing"}` |
| `choices(mission)` | Operation lists for local and worker targets, plus registered worker names |

Stale versions and changed worker registrations raise `connect_profiles.Conflict`.
