# Agent Studio

Open **Kazeni Agent Studio** from the desktop launcher or choose **Agent Studio** with **Super+A**. From source, run `make mission-setup` once and use `scripts/kazeni-mission --open agent-studio`. To start directly in a particular checkout, run the following command from the Kazeni source tree.

```sh
out/mission-venv/bin/python -m kazeni --repo /path/to/project agent-studio
```

## Connect from a Mac

Use [Remote Studio](remote-studio.md) to reconnect to a host session, answer the current turn or control a running guest from a paired browser. The desktop app and browser share the session. Saved desktop drafts stay on the host.

## Switch projects and return to a session

Use **Ctrl+O** to open a trusted Git folder. The project button and **Ctrl+K** list open and [recent projects](studio-projects.md). Each open checkout keeps its editor buffers, conversation, terminal and team selection in memory. Selecting another project stops the old project's desktop polling and releases manual input. Closing the application checks all open projects for unsaved file edits.

On restart, choose a project to reopen the last available conversation. The chooser does not open a checkout automatically. If the agent is still running, Studio reattaches to the same task. The guest keeps its original deadline. A closed session opens as history. Studio never restarts a guest, resumes a suspended VM, sends a saved draft or takes control on reconnect. Save drafts explicitly before quitting.

Use **Desktops** or **Ctrl+Alt+D** for [two live guest panes](studio-split.md). Choose **More** for workflows, review, Forgejo and the Command Centre. The embedded conversation tab is still available in the original Studio with **Ctrl+Alt+A**.

## Work on a task

1. Choose **New agent**. Review the project revision, model, task and limits. Leave conversation enabled to keep the thread in this project’s library. Starting a guest requires a committed revision, a Kazeni image and KVM.
2. Select a conversation on the left. Search by title, model, state or session ID. **Pin** keeps it near the top. **Archive** moves it to **Archived only**. Restore it there at any time. Archiving leaves the agent running.
3. Read the transcript in the middle. [Streaming text](agent-stream.md) from compatible local models is provisional until the response ends. **Ctrl+Enter** sends the message to the displayed turn. A reply can redirect a thinking agent. Check the target when the turn changes.
4. Choose **Save draft** to keep a local copy across restarts. Clearing the editor and saving removes that copy. Closed conversations support private notes in the same field. Use **F5** to check for changes from other clients. If an edit conflicts, copy any text you want to keep before choosing **Reload saved version**.
5. Choose **Files** in standalone Studio or **Project files** in the embedded workspace. Press **Ctrl+P** to browse the checkout. **Terminal** opens Studio’s existing terminal with its current session. Check the terminal target before running commands. Selecting a conversation does not open a shell or change the terminal target. **Ctrl+Alt+A** returns to the workspace.

The [conversation library](studio-threads.md) uses the project’s existing local session history. The transcript view shows the latest 80 conversation events. Removing session history removes that thread from the library. Saved titles and drafts are plain text outside Git. Keep credentials out of them.

## Work with a team or desktop

Choose [Teams](agent-studio-team.md), then **New team** to review parallel assignments. Enable team communication at launch to exchange posts. Select an individual member to follow its session. Broadcasts require review of the destination and message.

In [Desktop](agent-studio-desktop.md), choose **Watch** to see a local guest. Choose **Take control**, review the session and confirm to send keyboard and pointer input. Switching to Teams, leaving the workspace or minimising the window releases control. For other local coding desktops, use the desktop picker below the thread list.

For remote conversations, CI and package approvals, open [Agent Command Centre](agent-command-centre.md). The standalone application can keep multiple local projects open. There is no cross-device draft sync or automatic migration of T3 Code or Solenta history.

## Automate the same work

The [Studio CLI, HTTP and MCP adapters](studio-api.md) share one operation registry. Use `threads` for summaries, then `thread` for a draft and stamp. Pass that stamp to `update_thread` with just the fields you want to change. Stale edits fail. Use `conversation` and `reply` for agent messages. Saving a draft never submits it to the model.

```sh
python3 -m kazeni --repo . studio --allow-private call threads --json '{"limit":10}'
```

For parallel agents, review a saved workflow with `plan_launch` and start it with `launch`. Read team posts with `team` and send an owner message with `broadcast`. [Desktop operations](studio-controls.md) require the same review and control lease as the GUI. Terminal windows and editor navigation remain local UI features. The Studio API has no general host-shell operation.
