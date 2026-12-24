# Discover Kazeni workers on a tailnet

Open **Mission Control → Workers → Discover…** or choose **Discover workers** from **Ctrl+K** to find candidate devices in this computer’s Tailscale inventory. Discovery runs only while the dialog is open, with a refresh every 20 seconds. **Refresh now** reads the local inventory again.

## Label worker devices

The 0.32 image includes Tailscale. The user must start the service and sign in before discovery can read an inventory. Connect the controller and worker to the same tailnet. Ask a tailnet administrator to define `tag:kazeni-worker` under `tagOwners` in the tailnet policy and apply it to the worker device from the Tailscale Machines page. Tagging a device changes its Tailscale identity and can affect which policy rules apply. [Tailscale device tags](https://tailscale.com/docs/features/tags)

The worker must be visible to the controller in `tailscale status --json` and have a Tailscale IPv4 address. A tag identifies a candidate device. The device owner decides which project listener to serve and which grants to issue. [Tailscale status](https://tailscale.com/docs/reference/tailscale-cli#status)

## Review a candidate

1. Select an online candidate and choose **Review registration…**.
2. Confirm the displayed name and IPv4 address with the worker owner. Enter the port of the correct project listener. The form starts at port `9457`.
3. Choose the worker’s public PEM certificate and enter the SHA-256 fingerprint independently confirmed with the owner. Select **Register**.
4. Follow [peer setup](peers.md#register-both-endpoints) for the corresponding inbound registration, worker listener and project grants. Use **Probe selected** on the Workers page to check an authenticated connection.

The tailnet status describes the device’s connection to Tailscale. Discovery reads the local Tailscale service and makes no probes of worker listeners, port scans or certificate requests. All connections to a registered worker still use the existing pinned certificate and project grants.

Offline devices and devices with expired keys can appear in the list. If the Tailscale service becomes unavailable, previously displayed candidates are marked stale. Discovery accepts registration only from a fresh online candidate. For a known endpoint, **Workers → Register…** opens the standard manual form directly.

## List candidates from a terminal

```sh
python3 -m kazeni discover
```

The command prints a JSON array with the device name, Tailscale IPv4 address, status and last-seen timestamp when supplied by Tailscale. An empty inventory prints `[]`. A missing, stopped or unresponsive local Tailscale service produces an error and a nonzero exit status. To register from the terminal, use [the existing peer registration command](peers.md#register-both-endpoints).
