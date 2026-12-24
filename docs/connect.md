# Kazeni Connect

Open **Workers → Kazeni Connect** in Mission Control or press **Ctrl+K** and type **Connect**. From the Kazeni desktop, use **Super+A** and select **Kazeni Connect**. The project name appears beside the title. Hover over it to check the full path.

| View | What you can do |
| --- | --- |
| [Devices & permissions](connect-devices.md) | Verify a certificate fingerprint, inspect grants, change Studio permissions or revoke a registration. |
| [Live activity](connect-activity.md) | Follow local session, dispatch and CI updates. Open a registered worker's feed explicitly. |
| [Client profiles](connect-profiles.md) | Save a scoped Studio connection for T3 Code or Solenta. Review JSON and test MCP tool discovery. |

Use **Ctrl+1**, **Ctrl+2** and **Ctrl+3** to switch views. **Ctrl+R** reloads the current view from disk and can discard unsaved profile edits. **Esc** closes the dialog.

## Connect a second computer

1. On both computers, choose **Add device…** and follow [worker setup](worker-setup.md). Exchange public certificates and verify both fingerprints independently. The controller registers an outbound worker with its Tailscale IPv4 address. The worker registers the controller as inbound.
2. On the worker, start the project listener using the command in the wizard. Connect never enables a Tailscale service or starts a listener automatically.
3. On the controller, use **Test connection** in the wizard. The initial peer registration allows status requests. To share the worker's activity, select the controller on the worker, choose **Add Studio grant**, check **Events**, then review and apply.
4. On the controller, choose **Live activity**, select the worker and press **Open feed**. To share the same feed with a local coding client, create a profile targeting that worker with only `events` and **Allow private reads**.
5. On the worker, choose **Clear Studio grant** to withdraw Studio access. **Revoke device** removes the entire local registration and attached grants. A request already in progress may finish. Running jobs continue.

These controls manage project peers. [Browser pairing](remote.md) has its own lifetime. CI dispatch, agent dispatch and shared model grants keep their existing controls. Deleting a profile does not withdraw settings pasted into a client. Remove them in the client or withdraw the corresponding worker grant.

## Use the CLI, HTTP or MCP

The [Studio interface](studio-api.md) hides Connect administration unless the local owner explicitly supplies `--allow-admin`. Every Connect operation also requires `--allow-private`. State changes and connection tests require `--allow-write`. Use `--only` to give an owner-operated process the smallest necessary set. Admin access cannot target a worker or use a session restriction. Client profiles cannot include admin tools.

List registrations with the CLI or expose only that listing over one of the other interfaces.

```sh
python3 -m kazeni --repo . studio --allow-admin --allow-private --only connect_devices call connect_devices
python3 -m kazeni --repo . studio --allow-admin --allow-private --only connect_devices serve
python3 -m kazeni --repo . studio --allow-admin --allow-private --only connect_devices mcp
```

With the HTTP server running, send `POST /v1/studio/operations/connect_devices` with `{}` over its Unix socket. The MCP tool is `studio_connect_devices`. To follow activity, use the existing [events operation and streaming interfaces](studio-events.md) with private read access. They do not require admin access.

| Operations | Inputs and effects |
| --- | --- |
| `connect_identity` | Create the project identity if needed. Return its public PEM certificate and SHA-256 fingerprint. |
| `connect_register` | Send `name`, public PEM text as `certificate` and the independently verified 64-digit lowercase hex `fingerprint`. Include `address` and optionally `port` for an outbound worker. Omit both for an inbound controller. |
| `connect_devices`, `connect_probe` | Page through registrations with optional `offset` and `limit`. Pass a worker's `name` and `stamp` to probe its project over mutual TLS. |
| `connect_grant`, `connect_clear_grant`, `connect_revoke` | Supply the reviewed device's `name` and `stamp`. A replacement grant also needs `operations` and accepts a local `session` ID. Reload after every change. |
| `connect_choices`, `connect_profiles` | List eligible operations and workers, or saved profiles and their current stamps. |
| `connect_save_profile` | Supply `name`, `client` (`t3` or `solenta`), `target` (`local` or worker name), `operations`, `allow_private`, `allow_write` and optional `session`. Updates require `profile_id` and `stamp`. Set `repin` to true only after reviewing a replacement worker. |
| `connect_export`, `connect_test`, `connect_delete_profile` | Provide `profile_id`. Test accepts the reviewed `stamp` and delete requires it. Test starts the saved command and lists tools without calling them. |

## Run the loopback trial

Run `make mission-setup` and `make connect-live-test` on a Linux host with OpenSSL. The trial uses a temporary Git repository, two independent project identities and an ephemeral loopback listener. It checks status, both client commands, activity updates, withdrawal of a grant and rejection of an old command after re-registration. It saves offscreen captures in `out/connect-*.png`. Real client imports and a two-host tailnet remain separate trials.
