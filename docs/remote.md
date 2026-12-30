# Private Mission Control

Remote access is off by default. Mission Control can open a coding desktop on a registered worker. The Tailscale Serve gateway also provides a browser dashboard for one trusted project at a time. It shows recent CI outcomes, starts manual coding sessions or report VMs, follows live desktops and resolves guest package requests. CI submission stays on the [local CI API](ci-api.md). The browser has no endpoint for host commands, provider credentials or enrolment.

Use [Remote Studio](remote-studio.md) at `/studio` for project switching, agent chat and guest desktop control. It requires a separate Studio invitation. The instructions below cover the Mission Control dashboard at `/` and the shared gateway.

## Open a worker desktop in Mission Control

1. [Register the controller and worker](peers.md) for the project, then start the project’s peer listener on the worker. On the worker, grant the controller `view` to watch desktops. Add `control` to grant pointer and keyboard input.
2. On the controller, open the project in **Mission Control → Workers → Peers**. Use **Refresh workers** or **Probe selected** to load sessions from the registered workers.
3. Select the worker and a running standalone coding session. Choose **Open desktop**. Both peers verify the certificate registered for this project. The viewer stays with the worker address, certificate and session you selected.

The viewer opens read-only. Current workers stream up to five captures per second over one pinned TLS connection. Capture returns to the cadence requested by any other viewers when the native viewer closes. A coding VM stops taking recurring screenshots when its viewers have been idle for about three seconds. Older workers use the existing screenshot polling at about one update per second. With both grants, choose **Take control** to request the guest’s exclusive input lease. Click inside the image to send a left click, choose a shortcut and press **Send key**, or enter up to 96 US keyboard characters and press **Type text**. Taking control pauses new agent commands while existing guest processes can continue. If the feed stalls, the viewer blocks input until it receives a fresh capture. For streaming viewers, the worker also checks freshness before delivering input to the guest.

Choose **Release control** or close the viewer to hand input back. Only guest input renews the lease. If the connection drops, the worker expires the lease 60 seconds after the last input. Removing the registration on either machine ends the active feed. Frames already displayed or guest actions already delivered cannot be recalled. Older workers can supply frames with a `view` grant. Native control requires a worker that reports the session type and effective grants.

## Start a gateway

On the Linux host, install Tailscale, sign in, enable tailnet HTTPS and review your access rules. Restrict the gateway port to approved people and devices. Check existing broad grants and machine shares. Use a dedicated Serve port with no existing handler. Keep Funnel off. Review [Tailscale Serve and identity headers](https://tailscale.com/docs/features/tailscale-serve) and [the CLI reference](https://tailscale.com/docs/reference/tailscale-cli/serve). The installed CLI must support Unix socket targets. A tagged client without a user login cannot pair.

Run the commands from a trusted Kazeni checkout. Use the same repository and private state directory for each command. A custom state directory goes after `remote` and before its subcommand.

```sh
python3 -m kazeni --repo /path/to/project remote serve --port 8443
```

The [Kazeni firewall](settings.md#firewall) covers host listeners, including a [peer listener](peers.md). Tailscale Serve handles the browser connection inside Tailscale. Running the Serve command publishes the gateway under your tailnet access rules.

This starts a private Unix socket only. Inspect the printed HTTPS origin and run the printed `tailscale serve` command in another terminal when ready. Alternatively, `remote serve --port 8443 --publish` launches the foreground Serve process directly. Stop both foreground processes when finished. After a forced exit, verify the previous gateway has stopped before removing its stale socket from the private state directory.

## Pair a browser

From a separate terminal, issue a single-use invitation for the exact Tailscale login. Give the code privately to its intended user. Keep it out of URLs, shell history and messages to agents.

```sh
python3 -m kazeni --repo /path/to/project remote invite alice@example.com --minutes 30 --scope view --scope control --task TASK_ID
python3 -m kazeni --repo /path/to/project remote list
python3 -m kazeni --repo /path/to/project remote revoke DEVICE_ID
```

Open the printed HTTPS origin on the intended device and enter the code within two minutes. Access expires 1–480 minutes after invitation creation. The browser keeps the session token in memory. Reloading Mission Control requires another invitation. [Remote Studio](remote-studio.md#reconnect) has a separate option to remember a trusted browser. Sign out to revoke the token. The owner can revoke pending invitations and active sessions by ID. Requests check the login and token each time, including before returning a frame. Revocation blocks subsequent operations. Work already dispatched can complete. VM leases continue independently.

| Grant | Allowed operations |
| --- | --- |
| Default | Session IDs, states, pending package names, worker capacity, current revision and recent CI results |
| `--scope view` | Read a live guest screenshot approximately once per second |
| `--scope control` | With view permission, take the input lease, click, type and send shortcuts inside a running coding VM |
| `--scope approve` | Approve or deny one pending bundled package request using its unique request ID |
| `--scope manage` | Launch an offline coding or report VM at the displayed HEAD for 15 minutes, or cancel a standalone session |

Grants cover the selected project on one worker. Prefer `--task TASK_ID` for one desktop. This hides unrelated tasks and CI runs and blocks new launches. Use `--worker NAME` to select a [registered peer](peers.md). The gateway checks browser grants and pins the destination certificate. The peer independently checks its inbound controller registration and permissions. If the worker is offline, an operation fails. Recheck status before retrying a timed-out operation.

**Control is powerful.** A user with input access can type shell commands in the guest. The initial view sends no input. Taking control blocks other Kazeni input and new agent commands while preserving the running process. Existing guest processes can continue. Release explicitly to hand back, or wait 60 seconds from the last input. A disconnected operator's lease expires on the worker. The separate Kitsu guest pause remains in effect. Direct access to a local QEMU window remains trusted.

## Scope of the preview

The gateway expects Tailscale Serve to provide the identity header over a private Unix socket. It rejects mismatched browser origins and hosts. Run it under a trusted Linux account. Same-user processes and root can bypass these local boundaries. Pairing is a login-bound expiring bearer credential, without device attestation, passkeys or a second administrator challenge. The owner controls invitations and revocation locally. This preview has no public internet mode, automatic project replication, shared scheduling across machines, remote vault administration or video recording.

The project state directory contains `access.sqlite` with grant metadata and hashed codes and tokens, plus `access.jsonl` with invitation, pairing, revocation and operation events. Audit records omit request bodies, key values, typed text and frames. Workers retain their usual local task records. The owner manages retention.

`make remote-live-test` uses temporary project identities, a private Unix socket, simulated Serve headers and a mutually authenticated loopback worker to drive a real KVM guest. It checks the native frame stream and verifies that the native viewer and browser agree on exclusive input, then launches and cancels a separate report from Workers. It needs the Mission Control environment, OpenSSL, KVM, firmware and the Kazeni ISO. It does not publish to a tailnet.
