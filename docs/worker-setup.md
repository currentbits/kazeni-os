# Set up a worker in Mission Control

Open the project you want to connect. Choose **Workers → Kazeni Connect → Add device…** or **Ctrl+K → Set up a worker**. Both computers need Tailscale access to each other. Each listener serves one project.

## Connect to a worker

1. Choose **Connect to a worker**. Enter the worker’s numeric Tailscale IPv4 address and project listener port. To choose a tagged device, click **Find tagged workers**, select an online device, and confirm the address and port with its owner. Kazeni reads the local Tailscale inventory when you search and rechecks the selected device when you register. [Tailscale discovery](discovery.md)
2. Choose the worker’s public PEM certificate file. Enter the SHA-256 fingerprint that you confirmed separately with the owner, for example on a call. Use **Show public identity** to find this project’s public PEM path and fingerprint. The worker owner needs these to register the controller. Share the public PEM file and verify its fingerprint over a separate trusted channel. Keep the private key in the project state directory.
3. Choose **Review registration**. Check the name, address, port and pin, then choose **Register worker** to save them in this project’s local registry.
4. After the worker owner registers this controller and starts the listener, use **Test connection**. It sends a status request over mutually authenticated TLS to the pinned endpoint. If the check fails, verify that both computers are connected to the tailnet, both certificate pins are registered and the listener is available at the reviewed address and port. Retry the check here or use **Probe selected** from the Workers page later.

## Allow a controller to connect

1. Open the project on the worker. Choose **Allow a controller to connect here** and enter a name for the controller.
2. Exchange public PEM certificates and confirm both fingerprints independently. **Show public identity** creates the local project identity if needed. Review the controller’s certificate and choose **Register controller**. The registration allows the controller to read session status.
3. Use the listener command shown in **Next steps** when you are ready to accept connections. It uses port `9457` by default. Choose a distinct port for each project served from the same worker, and tell the controller owner which port to enter. [Peer listener setup](peers.md#register-both-endpoints)

## Enable additional access

To grant individual Studio operations, open [Kazeni Connect](connect-devices.md) on the worker and select the registered controller.

The worker owner grants only the access the controller needs. For manual VM launch or cancellation use `manage`, for desktop frames use `view`, for input use `view` and `control`, and for package approvals use `approve`. Review the instructions for changing an existing registration before revoking it, since this also removes separate grants. [Peer scopes](peers.md#register-both-endpoints) · [Revocation](workers.md#change-registrations)

CI, coding agents and shared models each have their own grant. [CI grants](distributed.md) · [Agent grants](agent-dispatch.md) · [Shared model grants](shared-model.md)
