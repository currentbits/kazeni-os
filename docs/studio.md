# Studio

[Mission Control](mission.md) · [Patch review](mission.md) · [Roadmap](roadmap.md)

Studio is a native development workspace in Mission Control. Use it to edit project files, review Git changes, prepare a task from Forgejo and follow an agent through patch review. The [full client](roadmap.md#sequence-after-the-first-milestone) remains in development.

## Agent Studio

For the standalone window with multiple projects and split desktops, open **Agent Studio** from the desktop launcher.

Choose **Agent Studio** in the Studio toolbar or press **Ctrl+Alt+A**. [Search and organize conversations](agent-studio.md), work with a parallel team and control a running guest. The workspace shares the current checkout and terminal with Studio.

## Open Studio

Choose **Kazeni Studio** in the desktop launcher, or run `scripts/kazeni-mission --open studio` from the source checkout. Choose a trusted Git project. Inside Mission Control, use the **Studio** sidebar button or press **Ctrl+K** and search for **Studio**.

[Home](studio-home.md) opens first unless Studio restores a file. Press **Ctrl+0** to see recent work, answer an agent or review a pending request. Choose [Plan a task](task-planner.md) to draft a workflow or [Agent profiles](agent-profiles.md) to reuse launch settings.

The **Files** tab shows the project tree on the left and the editor on the right. The **Changes** tab lists files that differ from `HEAD` and shows their diff in the read-only review pane. The tab title shows how many files changed. The **Forgejo** tab is off until you configure it. See [Forgejo issues and pull requests](#forgejo-issues-and-pull-requests).

## Orchestrate sessions

Press **Ctrl+9** or choose **Orchestration** on Home. Select a coding session to see its conversation, read-only desktop and exported diff together. Press **Ctrl+L** to filter by task, model or branch. Use the arrow keys to select a session and **Enter** to move to its conversation. **Ctrl+Shift+R** returns focus to the conversation, and **Ctrl+Enter** sends an eligible draft to the selected agent.

A running local desktop refreshes about once a second while Orchestration is visible in the active Studio window. Choose **Pause** to keep the current frame on screen and suspend capture requests. **Resume** requests a fresh frame. When a session exports a patch, select a file to inspect its diff. **Open review** switches to the existing agent patch controls for merge, worktree or apply review. Your open editor buffers stay in Studio.

Use **New agent…** to review a launch or **Workflows…** to edit the assignment graph from the Studio header. **Remote agents…** opens the registered-worker dispatch and review dialog. [Remote conversation](remote-chat.md) and [worker desktops](remote.md#open-a-worker-desktop-in-mission-control) retain their separate connection controls.

For an owner script or trusted MCP client, see [Studio operations](studio-api.md). You can inspect a launch plan on the command line, launch through HTTP and answer in Studio or over MCP using the same project and state directory.

## Work with agents

Choose **New agent…** or press **Ctrl+Shift+A**. Verify the local project and commit, enter the task and choose a model. Review the disclosure about what the model can see. The active [workspace](workspaces.md) is preselected and memory stays off until you opt in. **Launch agent** starts a private VM from that commit. If HEAD changes during review, launch stops and you can review the new commit.

Press **Ctrl+4** for **Agents**. [Conversation estimates](usage.md#conversation-estimates) update as the model reports usage. Find a run by name, model or Forgejo reference. Follow activity or request a stop. A successful session exposes its exported patch under **Agent patch**. Export leaves the host checkout unchanged. **Open session** leaves Studio after checking for unsaved edits, so you can use desktop controls or handle an approval in Mission Control.

Studio enables **Allow conversation and follow-up questions** by default for new individual agents. Clear it for an unattended task. Open **Conversation** to see messages, guest command summaries and the model’s progress. **Activity** retains the detailed command output.

- If the agent asks a question, type a reply and choose **Send** or press **Ctrl+Enter**. You can reopen Studio on this project to answer. The agent waits without making another model call. The original VM deadline keeps running.
- While the model is thinking, send a direction to replace the action it is preparing. The current model attempt still counts. A message accepted before dispatch suppresses the proposed action. It cannot interrupt a guest command that has already started.
- Each turn accepts one message of up to 4 KiB. Sending requires a remaining model turn. Replies go to the selected model and are saved in local session history. Only the original task and the latest eight exchanges, including tool results, stay in the model context. Keep credentials out of messages. Package and delegation approvals use separate controls.
- **Stop agent** leaves the VM available under its original lease. A successfully finished agent exports its patch and shuts down its VM. Completed conversations are read-only.

## Review and apply

For hands-off preparation, enable [automatic worktrees](worktree-lifecycle.md) at launch. Pin an automatic worktree in **Git → Worktrees…** to keep it through scheduled cleanup.

If your current branch has advanced, choose **Agent patch → Merge…** to [resolve text conflicts](studio-merge.md) and review the proposed files. To share the original export, load the destination in **Forgejo**, then choose **Agent patch → Draft pull request…**. [Check the remote base and proposed changes](studio-forgejo.md) before authorizing a write. The draft uses the original export, so subsequent local edits need their own review.

In **Fleet**, select a failed CI job and choose **Review failure…** to [open the reported source location](ci-diagnostics.md).

To keep multiple agent results open, choose **Agent patch → New worktree…** on each completed session. Review the files, name a new branch and choose **Create worktree**. Each worktree starts at its session’s original commit and contains the agent changes as local edits. Your primary checkout and unsaved editor tabs stay in place. Use **Git → Worktrees…** to find and manage these folders.

After a successful run, open **Agents → Agent patch → Review and apply…**. Save or reload unsaved editor changes first. Check the target checkout, commit, file list and full patch. **Apply to working tree** writes the reviewed changes after verifying the export again. See [supported patches and checkout requirements](studio-patches.md).

Review the results in **Changes**, then open [Git](studio-git.md) to inspect local branches and history, stage or unstage individual files, and review a local commit. Applying a patch leaves the index and HEAD unchanged. Committing requires separate confirmation. Nothing is pushed.

## Remember a finding

In **Agents**, highlight text in a conversation or the activity log and choose **Remember…**. With no selection, Studio offers the agent’s final summary when available. Edit and save the draft in [Agent memory](agent-memory.md). Choose **Choose memories…** on the next launch to review exactly what goes to each selected model. Workspace notes remain a separate choice.

For a new standalone agent or a reviewed handoff, you can also enable [one automatic restart](recovery-agents.md) if the VM exits before the first action. This option starts off. A replacement keeps the same task, turn limit and deadline.

## Work with a team

1. Choose **Workflows…** in the project header. [Connect assignments](agent-workflows.md#edit-the-graph) and choose **Review launch**. Check the assignments, lead review, models, budget and shared deadline.
2. Select **Enable team chat and direct questions in Studio** to share a thread. This is off by default and is chosen separately at each launch. Unattended fleets can run without chat.
3. In **Agents → Team**, post an update with **Send to team** or **Ctrl+Enter**. Agents can post to the team or [message, ask and reply to named teammates](agent-collaboration.md). The Team thread shows every post with its sender and recipient. Agents receive recent broadcasts and posts addressed to them on their normal model turns.
4. Choose a member and **Open direct chat** to reply or redirect one agent. A direct reply goes to that model only. The model can still repeat information in a shared note or leave it in a patch.

All selected providers can receive shared messages. Keep credentials and sensitive material out of them. Posts stay in the local project's session history, scoped to the fleet. Planned dependencies control which guests receive patches.

## Hand off an agent patch

Use the file view in patch review to select a line and **Add note**. After you close the review, **Hand off…** starts with an empty task. Choose **Insert review notes** to append the saved comments and summary for that exact patch. Edit or remove anything you want to keep private before launching. The note text can include quoted source lines.

Select a successful session in **Agents → Agent patch** and review the diff. Choose **Hand off…** to give another model a task using that export. Check the original revision, patch size, model, time and turn limits. Enter the new task, then choose **Launch successor**. You can cancel before launch.

Studio checks the selected patch against the saved export and starts a fresh VM from the original commit, even if the host branch has advanced. The new agent receives the patch and new instructions. Its provider can read the resulting files. Earlier messages and provider credentials stay out of the handoff. Workspace notes require a separate opt-in. The new agent can ask questions in **Conversation** and exports a cumulative patch. The host checkout stays untouched.

This action needs a nonempty export from a successful managed coding session. The source commit must still be available locally. When the original agent requests a follow-up during a run, the existing [approval flow](mission.md#approve-a-follow-up) uses the source deadline instead.

## Terminal and fleet

Use [Terminal](studio-terminal.md) to start or select a manual guest. Press **Ctrl+J** to show the same terminal below the editor. Choose **Open interactive shell** for a persistent Bash session, or use **Command runner** for a fresh shell per command. Open the [Fleet dashboard](studio-fleet.md) to see sessions, fleets, approvals, capacity and local CI. Choose **Reply in Studio** on a waiting agent to return directly to its conversation.

## Browse and edit

Studio keeps independent [editor buffers](studio-editor.md) for open files. Switching files preserves unsaved text, selections and undo history. Closing Studio in a named workspace saves relative paths and cursor positions in private local state. Reopening reads files through the same safety checks. No editor buffers are saved there. Deleting the workspace removes the saved positions.

- Use the arrow keys in the tree to move between files and folders. Press Enter to open a file or expand a folder. A single click does the same.
- Press **Ctrl+P** and type parts of a path to find a file. Press Enter to open the first match.
- The editor highlights Python, shell, C, JavaScript and configuration files. It shows line numbers and the cursor position. Tab inserts four spaces.
- Press **Ctrl+F** to find text in the open file. Enter and F3 move to the next match. Shift+Enter and Shift+F3 move to the previous match. The search wraps around the end of the file. Press Esc to close the find bar.
- In the **Changes** tab, select **All changes** or a single file. Choose **Open in editor** or press Enter to edit the selected file.

## Saving

Use **Save** or **Ctrl+S** for the current file, or **Save all** for all edited files. If one file cannot be saved, Studio still writes the others and shows the first failure. Saving leaves staging and committing to the owner.

Studio checks unsaved edits before reloading or closing. Before patch or commit review, it lists every unsaved file. **Cancel** keeps your drafts. **Discard** reloads the files immediately, even if you leave the review without applying a patch or committing.

- Studio records a SHA-256 hash of each file it opens. If another program changes the file before you save, Studio keeps your edits in the editor and refuses to save. Choose **Reload** to read the new version and discard your edits.
- Saving writes a temporary file in the same folder and replaces the target atomically. The existing file permissions are kept.

## How the project is protected

- The editor walks paths from the repository root, one folder at a time, without following symbolic links. Absolute paths, `..`, control characters and the `.git` directory are refused, so Studio cannot read or write outside the working tree.
- Symbolic links are listed with a **link** label but are never opened or followed. Fifos, devices, binary files, files over 2 MiB and text that is not UTF-8 are refused.
- The Changes view reads Git `status` and `diff`. Studio disables hooks, fsmonitor, external diff programs, text conversion and clean, smudge and process filters for these commands. It ignores your global and system Git configuration. Opening a repository written by an agent runs no program the repository configures.
- Untracked text files are shown as new files in the diff. Studio reads them with the same checks as the editor.

A program that changes a file in the instant between the final check and the rename can still be overwritten. Studio does not lock files.

## Forgejo issues and pull requests

Browsing Forgejo uses read-only requests. Studio makes no network request when it opens, and pressing F5 does not contact Forgejo either.

1. Choose the **Forgejo** tab or press **Ctrl+3**.
2. Enter the instance address, such as `https://forgejo.example.org`, and the repository as `owner/name`. Studio does not read Git remotes or other repository settings to fill these fields.
3. Optionally enter an access token. A read-only token with the `read:issue` and `read:repository` scopes is enough. Public repositories work without one.
4. Choose **Load**. Studio fetches the first 50 open issues. Choose **Pull requests** or the state list to fetch another list. **Reload list** fetches it again.
5. Select an item to read its details. Choose **Load discussion** to fetch its comments.
6. Open the **Task brief** tab to read the brief Studio prepared for the selected item. Choose **Copy task brief** to copy exactly that text. Alternatively, choose **Prepare agent…** to review and edit the task before launching. Follow the [Forgejo walkthrough](studio-forgejo.md) for permissions and commit checks.

To [create a pull request](studio-forgejo.md#create-a-pull-request), choose **New pull request…** after loading the repository. Review the branches and local commits, then authorize the write with a separate token. Studio can create a new branch from up to ten linear commits of ordinary files. Uncommitted edits stay local.

**Open in browser** and **Copy link** use a link built from the address you entered, never a link supplied by the server.

### What is stored and sent

- The token stays in memory for the open Studio window only. It is never written to disk. Studio clears it when you change the address, choose **Clear token** or close Studio.
- With **Remember address and repository for this project**, Studio saves those two values in `studio-forgejo.json`, an owner-only file in the project's private Kazeni state directory outside the checkout. **Forget settings** deletes it. A remembered address still needs **Load** in each Studio window.
- Browsing sends `GET` requests to `<address>/api/v1/repos/<owner>/<name>/`. These request the issue, pull request and comment lists. The token goes in the `Authorization` header to that address only.
- Publishing uses a separate, single-use token field for branch checks and `POST` requests to the repository’s contents and pull request endpoints. The write token is cleared when publishing starts.
- HTTPS certificates are verified. Plain `http://` is accepted only for `127.0.0.1` or `::1`. Addresses with user names, queries, fragments or non-ASCII host names are refused.
- Redirects and environment proxy settings are not followed. A redirect is reported as an error, so enter the final address.
- Responses over 4 MiB, invalid JSON and malformed entries are refused or skipped. Error messages never include server text or the token.

### Treating Forgejo text as untrusted

Titles, descriptions and comments are written by other people. Studio shows them as plain text and removes control, bidirectional and zero-width characters. The task brief quotes them in fenced blocks labelled untrusted. It also tells the agent to treat them as data, not to change anything on Forgejo and not to fetch links from them. Review the brief before you use it; these instructions do not make a prompt injection harmless.

## Keyboard

| Keys | Action |
| --- | --- |
| Ctrl+J | Show, focus or hide the terminal below the editor |
| Ctrl+Tab | Switch files from the editor or return from the dock to the editor |
| Ctrl+Page Down, Ctrl+Page Up | Switch to the next or previous open file in Files |
| Alt+1 through Alt+9 | Select an open file by number |
| Ctrl+W | Close the current file in Files |
| Ctrl+S | Save the open file |
| Ctrl+Shift+S | Save all edited files |
| Ctrl+R | Reload the open file from disk |
| Ctrl+F | Find in the file |
| F3, Shift+F3 | Next or previous match |
| Ctrl+P | Go to a file by name |
| Ctrl+E, Ctrl+Shift+E | Focus the editor or the file tree |
| Ctrl+0 or Ctrl+8 | Studio Home |
| Ctrl+1, Ctrl+2, Ctrl+3, Ctrl+4 | Files, Changes, Forgejo or Agents |
| Ctrl+5, Ctrl+6, Ctrl+7 | Terminal, Git or Fleet |
| Ctrl+Enter | Send a message from the conversation composer |
| Ctrl+Shift+A | Review a new coding task |
| F5 | Refresh the tree and Git changes. Forgejo is not contacted |
| Esc | Close the find bar, or close Studio and offer to save |

## Limitations

- The file editor works with existing text files. Use a file manager to create, rename or delete files.
- Syntax highlighting is based on single lines. Multi-line strings and comments are not highlighted as a whole.
- The Git tab supports local branches. Use your trusted Git client for push and pull. The [interactive terminal](studio-terminal.md) requires a manual Linux guest.
- The file search lists at most 20,000 files.
- The Forgejo tab can load up to 20 pages of 50 items each and the first 50 comments per item. Filtering covers loaded items. Pull request diffs, reviews and CI statuses remain outside Studio.
- The Forgejo tab cannot comment, label, close, merge or create issues. The token cannot be stored in the [credential vault](vault.md), because the vault holds only model provider keys.
- The Studio client passed a loopback test against Forgejo 17.0.4. Self-signed certificates and instances behind a sign-in proxy remain untested.

## Screenshot harness

Render Studio offscreen to a PNG. The harness only reads files.

```sh
QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python -m kazeni.studio \
  --repo /path/to/repo --open src/app.py --screenshot /tmp/studio.png
```

## Tests

```sh
QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python -m unittest tests.test_studio tests.test_studio_forgejo -v
```

Run `make studio-live-test FORGEJO=/absolute/path/to/forgejo` to check the client against a disposable loopback instance. It creates a test issue, comment and pull request, then uses a separate read-only token to check the task brief and the pull request commit.
