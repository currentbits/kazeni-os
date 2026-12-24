# Merge an agent patch onto newer commits

An agent's patch is made against the commit its session started from. If you have committed more work since then, **Apply** refuses, because HEAD no longer matches that commit. **Merge…** combines the two instead. It compares three versions of each file the patch touches:

- **Session base**: the file at the commit recorded for the session.
- **Current**: the file at your checkout's HEAD.
- **Incoming**: the file after the agent's patch, applied to the session base.

Studio writes the merged result to your working files only. HEAD, branches, the index and commits stay as they are. Open **Changes** afterwards to test, stage and commit the result as usual. To keep the agent's work apart from your checkout instead, use [Review in a separate worktree](studio-patches.md#review-in-a-separate-worktree).

## Merge a patch

1. Commit or stash your edits, and move untracked files out of the way. The checkout must be clean, its index must match HEAD and no merge, rebase, cherry-pick or revert can be in progress.
2. Select a successful coding session and choose **Merge…**.
3. The file list shows how each changed file combines:

   | Status | Meaning |
   | --- | --- |
   | Agent change | HEAD has not changed the file since the session started. The agent's version is used |
   | Merged automatically | HEAD and the agent changed separate parts of the file. Both changes are kept |
   | *n* conflicts left | HEAD and the agent changed the same lines, or lines next to each other |
   | Resolved | Every conflict in the file has a resolution |
   | Already in HEAD | HEAD already has the agent's version. The file is left alone |

   Select a file without conflicts to see exactly how it will change.
4. Resolve each conflict. Studio shows the **Current (HEAD)** and **Incoming (agent)** text side by side. **Show base** adds the session base between them. Choose **Use current**, **Use incoming** or **Use both** (current, then incoming). The **Resolution** field then holds the chosen text. Edit it to combine the two by hand. An empty resolution removes the conflicting lines. Use **Previous conflict** and **Next conflict** (**Alt+Up** and **Alt+Down**) to move through every conflict in every file.
5. When nothing is left to resolve, choose **Review final diff…**. Studio shows a unified diff from HEAD to the exact contents it will write. Choose **Back to conflicts** to change a resolution.
6. Choose **Apply to working tree**, or **Cancel** to leave every file untouched.

Before writing, Studio checks again that the export, the session commit, HEAD, the checked out branch, the index and the clean working tree are all as they were during review, and that each file still has HEAD's content. If anything changed, nothing is written. Studio explains why and keeps the review open, so you can fix the checkout and apply again, or cancel. If HEAD or the export changed, cancel and start a new merge.

### Deleted files

When one side deleted a file that the other changed, the whole file is a single conflict. **Keep deleted** or **Delete file** keeps the deletion. The other choice keeps that side's text, which you can then edit. A file added on both sides with different text is merged line by line against an empty base.

### Text Studio keeps exactly

Studio merges lines split at line feeds only. Carriage returns, a missing final newline and other line separators stay exactly as they are. Conflicts that contain control or format characters, including carriage returns and bidirectional controls, show them as visible escapes. Their resolution field is read-only, so the exact text of the side you choose is kept. The final diff uses the same escapes.

If you type a resolution without a final newline and more lines follow the conflict, Studio adds a line feed so the next line stays separate. **Use both** does the same between the two sides. The final diff shows the result.

## Safety

Studio verifies the export exactly as it does for **Apply**: Git computes the agent's file contents from the session commit in a private scratch repository. A second private scratch repository, sharing only the project's objects, reads the files at HEAD and checks the working tree for edits and untracked files with its own index and empty configuration. Local Git settings, such as `status.showUntrackedFiles`, cannot hide changes. No hooks, filters, merge drivers, fsmonitor or other commands from the repository configuration run. Studio doesn't contact the network or a VM.

The merge itself runs in Studio, not in Git. Files are written with the same checks and rollback as **Apply**. Finish edits in other programs first, so they don't race the final checks and writes.

## Limits

The same limits as [Apply](studio-patches.md#supported-patches-and-safety) hold for the export: UTF-8 text additions, edits and deletions, at most 128 files, 2 MiB per file and no renames, mode changes, links or submodules. In addition:

- HEAD's version of each affected file must be UTF-8 text up to 2 MiB, 16 MiB in total. A link, submodule or other special entry at HEAD is refused.
- A file where the patch needs a folder, or the reverse, is refused.
- After lines shared by all three versions are set aside at the start and end of a file, each version of the region that differs can have at most 8,000 lines.
- A merge can have at most 400 conflicts.

Studio refuses larger or unsupported merges with an explanation. Use a separate worktree and your own merge tools for them.

Studio finds conflicts with a line-based three-way comparison. Its conflict regions can differ slightly from `git merge`, which uses different diff heuristics. Changes to adjacent lines are a conflict, as in Git. Studio does not detect renames: if HEAD renamed a file that the agent changed, the patch path is treated as deleted at HEAD. If HEAD does not contain the session commit at all, Studio still merges against the session base and notes this at the top of the review.
