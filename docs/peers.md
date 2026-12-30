# Register a Mission Control worker

A Kazeni peer listener serves one approved local project. Install OpenSSL on both machines and connect them to the same Tailscale network. Obtain the worker's IPv4 address with `tailscale ip -4`. Start an owner-operated listener on the worker for each project you want to expose. Use a distinct port for each listener on the same machine.

Open [Kazeni Connect](connect.md) to review device fingerprints, change Studio grants or revoke a registration.

For remote CLI, MCP and HTTP clients, [grant selected Studio operations](studio-peer.md) after registration. Studio grants are independent of agent, desktop and CI permissions.

## Exchange public identities

On both the controller and the worker, run the following command using that machine's local repository path.

```sh
python3 -m kazeni --repo /path/to/project peers identity
```

The command creates a project identity on first use and prints the public certificate path and its SHA-256 fingerprint. Exchange the public PEM certificates. Independently confirm both fingerprints over a trusted channel, such as a voice call or a previously verified messaging account. Keep the private keys in the project state directories. A project identity expires after one year. To replace it, stop its listener, move the old identity directory to a private location, generate a fresh identity, and repeat registration on the other machines.

## Register both endpoints

On the worker, register the controller's public certificate and independently confirmed fingerprint.

```sh
python3 -m kazeni --repo /path/to/worker/project peers register controller \
  /path/to/controller-public.pem CONTROLLER_SHA256
```

Inbound registrations receive the `status` scope. The worker owner can explicitly add any of `--scope view`, `--scope manage`, `--scope approve`, and `--scope control` to grant additional operations. Grant only the scopes required by the controller.

These scopes never allow CI. To let a controller run named workflows on this worker, add a separate grant with `peers grant-ci`. See [Dispatch CI to a registered worker](distributed.md).

On the controller, register the worker's certificate and independently confirmed fingerprint, replacing the example address with the worker's Tailscale IPv4 address.

```sh
python3 -m kazeni --repo /path/to/controller/project peers register build-worker \
  /path/to/worker-public.pem WORKER_SHA256 --address 100.64.10.1 --port 9457
```

Start the listener on the worker. If the [Kazeni firewall](settings.md#firewall) is on, add the **Mission Control peer** exception in System settings and set it to the listener's TCP port. Keep **Tailscale only** as the source.

```sh
python3 -m kazeni --repo /path/to/worker/project peers serve --port 9457
```

The listener binds to the local IPv4 address reported by `tailscale ip -4`. Both sides authenticate with TLS 1.3 and check the opposite certificate against their respective registration. Every request is checked against the worker's current registrations and scope grants. For local testing, add `--loopback` to the listener and use `--address 127.0.0.1 --loopback` for the controller's worker registration.

Use `peers list` to inspect registrations. Use `peers revoke NAME` on the worker to remove access or on the controller to remove a worker destination. Revocation applies before the next request is dispatched. Native desktop streams check both registrations for each frame and end when either registration is removed. Replacing the registration on the controller requires reopening the viewer, even when the certificate and address are the same. Dispatched operations can complete after revocation or a connection timeout. To change a registration, revoke it and register it again with the desired address, certificate, or scopes. If Mission Control uses a custom state directory, pass `peers --state-dir /path/to/state` before the subcommand on that machine.
