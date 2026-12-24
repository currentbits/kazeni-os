# Sync a workspace between computers

Kazeni can copy a saved workspace name and its project notes between clones with the same Git roots. Use this to bring a brief from your laptop to a workstation or return updated notes. Each publication is for one specific controller and one saved version.

## Share a saved version

1. [Connect the computers](worker-setup.md). The computer with the notes runs the worker listener. The receiving computer registers that worker and the sender registers the receiver as an inbound controller. Check each certificate fingerprint separately.
2. On the sender, save your notes in **Workspaces**. Open **Sync workspaces… → Share with a controller**. Select the recipient and the workspace. Check the recipient fingerprint, name and saved text. Keep credentials and confidential material out of these notes.
3. Choose **Publish version…** and confirm. The worker now allows that controller to read this version on request. The grant stores a digest and revision. It does not duplicate the notes in the peer registry. Each controller can have up to 16 grants.
4. Choose **Stop sharing** to revoke access. Editing, renaming or deleting a workspace also makes the published version unavailable. Review and publish again after editing. Copies already downloaded remain on the receiving computer.

## Compare and save

On the receiver, open **Ctrl+K → Sync workspaces → From a worker**. Select the worker, check the fingerprint, then choose **Find workspaces**. This returns names and version identifiers. Select a workspace and choose **Compare copies** to read the notes. Inspect the text before using it as model context.

**Save local copy** creates the workspace with the same stable ID. A later sync compares by ID. If the copies differ, **Replace local copy…** requires confirmation and overwrites both saved fields. Copy out local edits you want to keep first. A different workspace with the same name blocks the import. Rename one and repeat the comparison. Kazeni rechecks both versions and the worker registration before saving. An edit during review requires a fresh comparison.

Each direction requires its own worker registration and publication. There is no background replication or remote write access. Checkout files, Git history, working changes, sessions, active selections, [agent memory](agent-memory.md), credentials and permission grants remain on their respective hosts. Imported notes require the regular **Include memory** choice and review before an interactive launch.

## Command line

Run these commands from the respective checkouts. Substitute your registered peer names and the workspace ID. Review the complete output before copying a token. The offer and preview output includes the notes, so avoid saving it in shared logs.

On the sender, publish to the inbound controller named `desk`.

```sh
python3 -m kazeni workspace-sync local
python3 -m kazeni workspace-sync offer desk "$workspace_id"
python3 -m kazeni workspace-sync publish desk "$workspace_id" --reviewed "$offer_token"
```

On the receiver, compare and pull from the registered worker named `laptop`.

```sh
python3 -m kazeni workspace-sync available laptop
python3 -m kazeni workspace-sync preview laptop "$workspace_id"
python3 -m kazeni workspace-sync pull laptop "$workspace_id" --reviewed "$preview_token"
```

To stop sharing, run `python3 -m kazeni workspace-sync unpublish desk "$workspace_id"` on the sender.
