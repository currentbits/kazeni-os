# Automatic agent worktrees

In a new agent, handoff or fleet launch, select **Prepare a local worktree for each exported agent patch**. This option starts off. A fleet applies the choice to the lead and each assigned worker. Each agent still works inside a disposable VM.

Once a managed agent has finished and the session has closed successfully, Mission Control checks the exported text patch. It prepares a private Git worktree on a new local branch named `kazeni/agent-<session ID>` at the recorded starting commit. The edits are unstaged. The primary checkout and unsaved editor buffers stay in place. Review the files before running tools in the new folder.

Mission Control processes pending exports while the project is open. If you quit early, open the project again. The session in **Studio → Agents** shows the result. A receipt records each attempt so a removed worktree stays removed. An empty export needs no worktree. If preparation fails, the original export remains available. Check the message, then use **Agent patch → New worktree…** to review and retry. A project can have up to 24 managed worktrees.

## Keep or retire a worktree

Open **Studio → Git → Worktrees…** to find the branch and folder. Use **Pin** to exempt a worktree from automatic removal. **Unpin** restores its original age.

Cleanup starts off. To enable it, choose 1–365 days and **Save cleanup setting**. The age starts at creation and applies to existing automatic worktrees too. Mission Control checks the open project at startup and about every ten minutes. Choose **Off** and save to stop future passes.

Only untouched automatic worktrees with the original export still available qualify. The check compares Git status, the original patch digest and a directory inventory, then checks again during removal. A Git lock, changed commit, staged edit, ignored file, extra directory or change to a file can keep a worktree past the chosen age. If you want to keep a folder open for reading, pin it first.

The local branch and exported patch survive cleanup. To reconstruct the edits later, open the original session and create a worktree with a new branch name. Manually created worktrees stay under your control. [CI output retention](retention.md) has its own settings.
