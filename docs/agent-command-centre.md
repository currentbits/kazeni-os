# Agent Command Centre

Open **Command Centre** in Mission Control, or use **Ctrl+K → Agent Command Centre**. On the Kazeni desktop press **Super+A** and search for the same command. Choose a Git project if prompted. The [Project overview](command-centre.md) still opens first on a normal launch and includes Kitsu chat.

The header shows counts for this computer. **New agent** opens the local launch form. Starting a guest still requires a reviewed configuration. **Ctrl+R** refreshes the current view and **Esc** closes the window.

| Shortcut | View | What you can do |
| --- | --- | --- |
| **Ctrl+1** | [Agents](command-session.md) | Select a session, read its conversation, answer the current turn and choose **Watch** for a live desktop. |
| **Ctrl+2** | [Approvals](command-inbox.md) | Review a bundled package request, jump to a question or inspect a proposed delegation. |
| **Ctrl+3** | [CI](command-ci.md) | Check recent workflow runs and job results. **Open in Mission** opens the selected run and logs. |
| **Ctrl+4** | Workers | Check an endpoint and certificate, open a registered worker or manage devices with [Kazeni Connect](connect.md). |

## Work locally

Sessions that need attention come first, followed by open work and then closed history. Use the arrows below the list to move through pages of 100. The list preserves your selected session when its position changes within a page. **Open session** returns to the full local controls, including input and change review. **Watch** streams a read-only preview. It never takes the desktop input lease.

Approvals and CI always belong to this computer. A package decision applies to a single request ID. Use **Back** to cancel a review. To answer a question, choose **Open conversation**, check the turn and send a reply. Follow-up agent requests open the original Mission Control review. The CI view shows up to 100 recent runs.

## Work on another computer

1. Use [Kazeni Connect](connect.md) to register both ends. On the worker, grant this controller only the required [Studio operations](studio-peer.md).
2. In **Workers**, verify the address and certificate fingerprint, then choose **Open worker**. Browsing the list makes no network requests.
3. For project-wide browsing, grant `sessions` and the desired subset of `conversation`, `reply` and `preview`. For one session, grant `conversation` or `preview` scoped to its exact ID. Include `reply` to allow replies with conversation access. The controller can open that session without permission to list others.
4. Choose **Go local** to return to this computer. A failed connection, changed grant or replaced registration clears the worker view. Review the connection before opening it again.

The remote view uses a worker's own local session IDs. Saved dispatch history and transfers remain in [Fleet dashboard](fleet-dashboard.md). Desktop input, package decisions and CI in this window remain local.

## Automate the overview

Use the [Studio interfaces](studio-api.md) with private read access. The overview reads one local project without contacting any registered worker. Session rows include a title, mode, state, attention indicator and conversation availability. Conversation text and images require their own operations.

```sh
python3 -m kazeni --repo . studio --allow-private --only command_overview call command_overview --json '{"limit":20}'
```

The HTTP route is `POST /v1/studio/operations/command_overview`. The MCP tool is `studio_command_overview`. All three return `active` (running local sessions) and three pages named `sessions`, `requests` and `ci`. Each page has `items`, `total` and `offset`. The shared `limit` defaults to 50 and accepts 1–100. Use `offset`, `request_offset` and `ci_offset` independently. Pass a 24-character session ID as `focus` to select the page containing it.

Use `conversation`, `reply`, `preview`, `pending_requests`, `package_decide`, `ci_runs` and `ci_status` for the individual actions. Writes require explicit write access. For a registered worker, use the individually granted operations with `--worker NAME`. The overview is unavailable to workers and single-session clients.

## Verify the window

Run `make mission-setup`, then `make mission-test` for offscreen tests. With the development ISO and KVM, `make studio-ops-live-test` also exercises an isolated VM, compares the overview across three transports, opens the session on a loopback controller with a single-session grant and backs out of a package decision before the HTTP test approves it.
