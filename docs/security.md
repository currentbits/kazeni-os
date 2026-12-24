# Security and remote access

See the [December 2026 isolation review](isolation-review.md) for what was checked, what changed and which limits remain.

[Documentation](README.md) · [Runtime](architecture.md) · [Distribution](distribution.md)

The implemented 0.9 preview is described in the [remote guide](remote.md), [worker registration](peers.md) and [vault guide](vault.md). The following sections describe the broader target security model and release gates.

## What we protect

Protect the owner's desktop, repositories, private network, signing keys, credentials and other agents. Treat repository contents, pull requests, browser pages, model output, extensions, recalled memories and CI logs as potentially hostile. A compromised worker must be revocable without exposing the whole fleet. An administrator with unrestricted host root can bypass local policy, so that grant carries the risk of losing the host.

| Principal | Default authority | Explicit elevation |
| --- | --- | --- |
| Observer | Authorised project status and redacted events | Desktop viewing per session |
| Agent | Assigned private checkout and task tools | Guest administration, approved network destinations, child budgets |
| CI job | One revision, declared inputs and artifact output | Protected deployment credentials only after release policy checks |
| Trusted maintainer | Named project and maintenance actions | Specific persistent changes on approved hosts |
| Owner | Enrolment, policy, approvals and recovery | Optional delegation of host administration to a trusted agent |

## Local isolation

- For untrusted code and agents with guest root, prefer disposable VMs with patched hypervisors, limited device access, private disks and no host control sockets. Containers share the host kernel. Reserve rootless containers for explicitly permitted workloads. If required isolation is unavailable, queue or reject the task.
- Keep host input devices, compositor sockets, clipboard, home directory, SSH agent, container engine and management network private. Deny private address ranges, link-local metadata and peer traffic by default. Enforce egress at the worker outside the guest, including IPv6 and DNS. Permit scoped access to a package mirror, repository or project service as needed.
- Hold secrets in an encrypted vault. Prefer a broker that performs a specific operation. Issue short-lived credentials scoped to one target when direct access is necessary. A process with guest root can read secrets delivered to that guest. Keep release keys, protected variables and personal tokens out of untrusted jobs.
- Host operations use a privileged helper with typed requests. A request to install a package specifies the host, repository and package set. Validate authorisation at execution time. Permit persistent preauthorisation for trusted administrators with explicit scope, expiry and revocation. Require a separate owner decision for direct host root.
- A child, extension or scheduled task cannot increase its authority through delegation. Approvals bind the exact action, target, requester, inputs and expiry. Show them in trusted host UI outside the guest display.

## Remote connection choices

Ship with remote access off. Local recovery must work even when network providers are unreachable.

1. **Recommended private access.** Enable [Tailscale device approval](https://tailscale.com/docs/features/access-control/device-management/device-approval) and HTTPS through [Serve](https://tailscale.com/docs/features/tailscale-serve). Check for broad existing grants, including the [initial allow-all policy](https://tailscale.com/docs/concepts/device-visibility). Provide a reviewed policy diff granting approved operators access only to the gateway. Test denial from an ordinary peer. Keep public sharing disabled.
2. **Self-hosted coordination.** Offer [Headscale](https://headscale.net/) for operators managing their own network. Check enrolment, policy and certificate capabilities separately before enabling it.
3. **Optional browser access.** Create [Cloudflare Access policies before publishing a Tunnel route](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/). Validate the token issuer, signature, audience and expiry at the origin or trusted connector. Block direct origin access. Explain the provider's role in handling traffic.

Require application login independently of network reachability. Prefer passkeys and enforce multifactor authentication for remote administration. Pair devices with short-lived single-use challenges. Show current sessions and provide immediate revocation. Use fresh authentication for host administration, remote reinstall and credential changes. Keep SSH, guest displays, worker APIs, inference servers and the privileged helper off the public gateway.

## Session and control rules

- Workers authenticate with individual certificates over mutually authenticated channels. Enrol using a one-time token and operator-confirmed machine identity. Authorise each job separately. Lost workers stop receiving work, lose credentials and expire existing leases locally.
- Follow [MCP authorisation guidance](https://modelcontextprotocol.io/specification/latest/basic/authorization) for remote HTTP. Validate the token audience and scope. Never forward a client bearer token to another service. Restrict browser origins and protect cookie-authenticated requests against cross-site forgery.
- Start streams in view-only mode. A single input lease arbitrates the human and the agent. Taking over pauses agent input. Handing back requires an explicit action. On disconnect leave input paused until resumption or timeout. Disable clipboard transfer and recording by default.
- Record actor, delegation chain, policy decision, target, timestamp and outcome. Redact secrets before persistence. Set retention by project, allow audit export and keep recordings separate from ordinary logs. Do not collect raw keystrokes.

## Containment tests

A release must demonstrate that an untrusted pull request cannot read host credentials, a guest cannot reach a sibling desktop, a revoked phone loses an open stream, an expired approval cannot be replayed and a child cannot exceed the parent budget. Test malicious project instructions, forged callbacks, offline lease expiry and interruption during cleanup.

Provide a local emergency stop that blocks dispatch, invalidates active grants, terminates reachable environments and lists disconnected workers pending expiry. Preserve audit evidence. Restoring operation requires an owner action and a reconciliation pass.
