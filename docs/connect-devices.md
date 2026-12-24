# Manage registered devices in Kazeni Connect

Open **Kazeni Connect → Devices & permissions** to view local registrations. A **Controller** connects to this computer. A **Worker** is a registered destination for connections from this computer. Selecting a device shows its full SHA-256 certificate fingerprint. A controller also shows its peer scopes and whether it has CI dispatch, agent dispatch or shared model access.

Use **Refresh** to read the current registry. Refresh does not probe or connect to a device. Use the [worker setup guide](worker-setup.md) for certificate verification and connection testing.

## Give a controller Studio access

1. Select the controller and choose **Add Studio grant** or **Edit Studio grant**.
2. Check each [Studio peer operation](studio-peer.md) the controller needs. For a single local session, enter its 24-character ID. A session-specific grant allows conversation, reply, preview and patch only.
3. Choose **Review changes**. Check the controller's fingerprint and compare its existing operations and session restriction with the proposed grant.
4. Choose **Apply permissions** to save. To remove the Studio grant, use **Clear Studio grant** and confirm the removal.

These edits use the same Studio grant as `kazeni peers grant-studio` and `kazeni peers revoke-studio`. Peer scopes, CI, agent dispatch and shared model access have their own permissions.

## Revoke a device

Select the device, choose **Revoke device** and confirm after checking the fingerprint. Revoking a controller removes its local registration and the grants attached to it. Revoking a worker removes the local destination. Registration on the other computer is managed on that computer.

The registry checks the device and its permissions again when you confirm. If the registration or grants changed during review, the panel reloads the device list so you can review the new state.
