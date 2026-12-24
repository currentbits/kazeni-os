# Review agent patches in Studio

Studio opens the exact patch a coding agent exported in the same review window for every action. You can apply it to your checkout, or check it out on a new branch in a separate Git worktree. The worktree option works even when your checkout has uncommitted edits or has moved past the session commit.

## Review a patch

The review lists each changed file with its kind (**A** added, **M** modified, **D** deleted) and line counts. Choose a file, or use **Previous file** and **Next file** (**Alt+Up** and **Alt+Down**). The **File** tab shows old and new line numbers. Added lines are green, removed lines red and hunk headers orange. **Exact patch** shows the complete export, so you can check exactly what you approve. Control and format characters appear as visible escapes in both views.

To add a note, place the cursor on a line, type in the note field and press **Enter**. A note on a removed line refers to the old line number. A note on a file or hunk header applies to the whole file. Notes appear under the diff and the file list shows how many each file has. Double-click a note to jump to its line. Add an optional overall summary, then choose **Copy feedback**. The clipboard receives plain text with the session, commit, each `path:line` note and the quoted line. Paste it into a follow-up task or use **Hand off… → Insert review notes** to add it directly to the editable prompt.

Studio saves notes in its private state directory, outside the checkout. Studio only loads them when the SHA-256 of the export matches. Notes are never sent anywhere automatically.

## Apply to the working tree

1. Open **Studio → Agents**, select a successful coding session and open **Agent patch**.
2. Choose **Review and apply…**. If Studio lists unsaved tabs, choose **Cancel** to keep editing. **Discard** reloads the listed files from disk immediately, even if you cancel the patch later. Saving instead can leave working tree changes that you must resolve before applying. Review the checkout, full commit and each file.
3. Choose **Apply to working tree**. Open **Changes** to inspect the resulting edits before you test, stage or commit them.

Studio checks that the checkout is clean, its index matches HEAD and HEAD is the commit recorded for the session. It checks the current export again after confirmation and applies only the bytes shown in the review. Untracked files must be moved out of the way. Ignored files may remain unless they obstruct a patch path. Finish any Git operation already in progress before applying.

## Review in a separate worktree

Use a worktree to try several agent results side by side, or to keep working in your own checkout.

1. Select a successful coding session and choose **Agent patch → New worktree…**.
2. Review the patch. Studio suggests a branch such as `kazeni/1a2b3c4d-fix-login`. The name must be new. Use letters, digits, dots, dashes and up to three slashes.
3. Choose **Create worktree**. Studio creates a local branch at the session's recorded commit and checks out that commit in a new folder. It then writes the agent's changes as uncommitted edits, as **Apply** would. **Copy path** puts the folder path on the clipboard.

Open the folder in your editor or terminal to test, change and commit the work. You can create up to 24 worktrees per project, from different sessions or from the same session on different branches. Each has its own branch, index and files. Your primary checkout, its index and its HEAD stay unchanged.

Worktrees live in Kazeni's private state directory under `worktrees/`, in a folder for the project. Studio places each one there itself and doesn't accept other locations. `git worktree list` in your checkout shows them.

### Manage worktrees

**Git → Worktrees…** lists the project's worktrees with their branch, session, state and folder. Press **F5** to refresh.

| State | Meaning | Remove |
| --- | --- | --- |
| Agent changes, unmodified | Only the agent's changes are present, byte for byte | Yes |
| Clean | No uncommitted changes. New commits stay on the branch | Yes |
| Has edits | Changed, deleted or untracked files, including mode changes | No |
| Has staged changes | The worktree index differs from HEAD | No |
| Different branch checked out | You switched branches or detached HEAD in the worktree | No |
| Folder missing | The folder was deleted outside Studio | **Forget** removes the record |
| Not linked | The folder or Git metadata no longer point at each other, or the folder is a symbolic link | No |

**Remove…** shows the folder and any ignored files, such as build output, that will also be deleted. Studio never forces removal of your edits. Commit, stash or delete them in the worktree first. Studio checks the worktree again after you confirm. It then renames the folder and checks it once more before deleting anything. If a file changed, Studio restores the folder and stops. The branch is kept by default. **Also delete branch** is available only while the branch still points at the session commit and another branch or tag contains that commit, so no commits are lost.

## Supported patches and safety

Studio accepts Git patches for UTF-8 text additions, edits and deletions. The limits are 512 KiB per patch, 128 affected files, 2 MiB per file and 16 MiB across the original and updated file contents. Binary changes, renames, copies, mode transitions, symbolic links, hard links and special files are refused. Applying to the primary checkout also refuses checkouts with submodules or index entries excluded from verification.

Git computes the resulting file contents in a private index using the recorded commit. Studio checks the working files and writes the reviewed changes without running Git hooks, filters or external diff drivers. When applying, the host index and HEAD remain in place. If a filesystem error interrupts installation, Studio attempts to restore files it has already changed. A worktree that fails during preparation is deleted along with its new branch. Finish edits in other programs before applying so they do not race the final file checks and writes.

Worktree creation, listing and removal use Git with hooks, fsmonitor, automatic maintenance and your global and system configuration disabled. Studio checks out files and compares them with HEAD through a private scratch repository that shares only the project's objects. Clean, smudge and process filters and other commands named in the repository configuration are never run. Studio contacts no network and doesn't start or contact a VM. The agent's guest never sees the worktree.

## Limitations

- Studio checks out files without filters. Files managed by Git LFS or another filter appear as their stored content, such as LFS pointer files. Your own Git client applies filters normally once you use the worktree.
- An export cannot be prepared if a `.gitattributes` end-of-line or encoding conversion would change a file it modifies. Submodules appear as empty folders.
- The **Git** tab works with primary checkouts only. Use your editor, terminal or Git client inside a worktree.
- The state check reads every file in the worktree, which can take a few seconds in large repositories.
- Edits saved in the moment between Studio's last check and the deletion can still be lost. Close editors that have the worktree open before removing it.
