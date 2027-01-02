# Signed desktop widgets

Kazeni 0.62 includes a preview of signed, declarative widgets. The example shows how many local jobs are running and queued in the project selected in Mission Control. You can try it offline from **System settings → Extensions**.

**Upgrading from 0.61 to 0.62.** The 0.61 examples expire at 0.62. The new examples use a new preview signing key. An older installation stays in your account but stops reporting counts. Choose **Remove** to clear it and its old permission, then inspect the bundled example and grant access again.

## Install and grant access

1. Select **Job queue v1** in the offline examples and choose **Inspect example**. To inspect a file you already have, use **Open widget bundle**.
2. Review the publisher, signing identity, key fingerprint, version, compatible Kazeni versions and requested permissions. Select **Install** to save the verified bundle.
3. Choose **Enable** and confirm access to local running and queued job counts. Installation starts with the widget disabled and access withheld.
4. In the appearance bar editor, include **Queue widget** among your optional items. In Mission Control, select a project and start local jobs. The widget shows the two counts from that project's local controller. With no selected project the counts are zero.

The bar uses one control supplied by Kazeni and only shows the two integers. It hides the widget while the session is locked, presenting, sharing or recording. Disposable agent desktops have no widget access. Prompts, project names, remote job status and task controls stay outside the widget interface.

## Update, roll back and remove

- **Update** by inspecting **Job queue v2**. The review shows whether permissions changed. Installing it keeps v1 available for rollback and carries forward the existing enablement and grant because the reviewed permission is the same.
- **Test a refused update** by inspecting the bundled **Job queue update requesting clipboard access**. The signature is valid. The review shows added clipboard access and offers only **Close**. The active widget, permission choices and rollback copy are preserved.
- **Roll back** to the previous verified, compatible release. Review its details and confirm. Kazeni keeps the current permission choice when the previous version used the same permission. A rollback consumes the saved copy, and a revoked grant stays revoked.
- **Disable** to hide an installed widget and stop reading its counts. **Revoke access** also clears its permission. Enabling after a revocation requires consent again. The bar clears its display on the next sample.
- **Remove** to clear both saved versions and consent. The local jobs continue running.
- **Disable all extensions** to stop every extension for your account. After **Allow extensions**, explicitly enable any widget you want to use.

## Offline recovery

The installed bundle, rollback copy and permission choices live in one atomically replaced file under `$XDG_STATE_HOME/kazeni/extensions/` (default `~/.local/state/kazeni/extensions/`). If a write is interrupted before replacement, the old file remains active. A rejected or malformed update leaves the previous state intact. The feed verifies the active bundle again each time it is asked for counts.

Start the desktop session with `KAZENI_NO_EXTENSIONS=1` in its environment to suppress extension feeds and rendering for that session. Open Settings in the same session to remove a broken widget or roll back. If the saved file itself is malformed, **Reset damaged extension state** clears both copies and their permission choices and leaves extensions disabled. These steps use the installed key and local files and work offline.

## Preview format and data boundary

The shipped `.kazeni-widget` files are small UTF-8 JSON bundles with a manifest and an Ed25519 signature. The signature covers every manifest field, encoded as compact ASCII JSON with sorted object keys, no spaces between separators, and JSON escapes for non-ASCII characters. Duplicate keys, extra fields, unknown signers, unsupported controls or permissions, and incompatible bundles are refused. The preview trusts a single pinned public key shipped with Kazeni. The example signing key was ephemeral. Bundle declarations select the built-in queue control and supply display metadata for review.

The desktop invokes `/usr/bin/python -I /usr/share/kazeni/extension_feed.py`. Standard output contains a single JSON object with `enabled`, `running` and `queued`. If access is disabled, verification fails or the local source cannot be read, it returns `{"enabled":false,"running":0,"queued":0}`. With consent, the feed reads local controller task status and checks supervisor locks without changing the jobs. The format has no script, QML, native code, command, path or network fields.

The feature is limited to this preview widget and its offline example bundles. The public marketplace, general extension SDK and independently onboarded publishers remain outside the preview.
