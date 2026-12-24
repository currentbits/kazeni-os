# Git in Studio

Open a trusted checkout in [Kazeni Studio](studio.md) and choose **Git**. The tab shows the current branch and commit. **History** shows the latest 40 commits reachable from HEAD. Select a commit to inspect its diff. Merge commits are shown against their first parent.

## Browse and switch branches

1. Choose **Local branches…** and select a branch. The browser marks the current branch and any branches checked out in linked worktrees.
2. Use the commit list to see recent history or commits unique to either tip. Select a commit to open **Commit changes**. Open **Branch changes** to see the file diff from the current tip to the selected tip.
3. Use **New branch from commit…** to name a local branch at the selected commit. The current checkout stays on its existing branch.
4. Choose **Switch branch…** to review the branch name and exact commit that Studio will check out. Save or discard unsaved editor changes first. Studio rechecks the reviewed HEAD, index and branch tip before changing the checkout. After switching, Studio reloads open files from disk.

Switching requires a clean primary working tree. Staged edits, unstaged edits, untracked files, conflicts and in-progress Git operations block a switch. Ignored files may stay in place as long as they do not overlap files in the target checkout. Studio also blocks switching to a branch checked out in a linked worktree. Switch to a branch before committing from detached HEAD.

## Run agents on separate branches

Select a local branch in **Local branches…**, choose **Launch agent…** and review the branch name and full commit. Repeat with another branch to run independent tasks. Each agent receives only the committed snapshot in a private VM. The selected branch tip is checked again at launch. A later branch move leaves running agents on the commit they reviewed.

The host can stay on its current branch with unsaved drafts. Search **Agents** by branch name to find the result. For a successful run, use **Agent patch → New worktree…** to review and prepare the changes in a separate folder. Open **Git → Worktrees…** to manage these [worktrees](studio-patches.md).

## Stage and commit

1. Save any Studio editor changes you want to include. The Git tab reads files from disk.
2. Open **Unstaged** and select a file. The patch shows what staging that whole file would add to the index. Choose **Stage file**.
3. Open **Staged** to inspect what would be committed. Select a file and choose **Unstage file** to remove its staged change. Its working copy is preserved. A file with both staged and unstaged edits appears in both lists.
4. Choose **Review commit…**. If Studio lists unsaved tabs, choose **Cancel** to keep editing. **Discard** reloads those tabs from disk immediately. Saving leaves the staged patch unchanged. Check the destination branch, Git identity and the complete staged patch. Enter a message and choose **Commit staged files**. This creates a local commit using your configured Git name and email.
5. Press **F5** to reload changes made by another application. If a reviewed file, the index or HEAD changes during an action, Studio asks you to review again.

A commit can include changes staged in another Git client before review. Newly staged content invalidates an open review. A file saved after staging needs another staging action if you want its latest contents in the commit. The separate **Changes** tab still shows the working tree against HEAD.

## Supported checkouts

Use an owner-owned primary working tree with its own `.git` directory. Sparse and split indexes and repositories with extensions other than the object format need a separate Git client. Branch switching also requires a checkout without submodules, index paths excluded from verification, or target paths using Git filters. If you have an active merge, rebase or similar operation, finish it in your Git client first.

Studio runs the index and diff operations with a private Git configuration. It uses Git's built-in diff and working-tree conversions and refuses to stage a path with a clean filter. Git hooks, signing programs, fsmonitor and external diff drivers are disabled. The tab makes no network requests. Large Git output can exceed the review limit, and binary changes appear as file entries with raw binary patches available through the patch review controls.

Use a Git client for renaming or deleting branches, remotes, signed commits, filtered files and changes that need to stage multiple related paths together.
