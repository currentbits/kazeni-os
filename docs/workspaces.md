# Agent workspaces

[Mission Control](mission.md) groups sessions and owner-authored project notes in named workspaces. Open a Git worktree in Mission Control, choose **Workspaces**, and select **New workspace**. Choose a workspace to see its sessions and start an agent, fleet or agent workflow. Select a session and choose **Open session** to review it.

Mission Control remembers the workspace you selected for each checkout and the highlighted session for each workspace. Reopen the checkout and visit **Workspaces** to return to those selections. The remembered workspace is the default in the agent launch form. You can choose a different workspace or **No workspace** before launching.

## Remember a project

Open a trusted Git checkout, choose its name in Mission Control's sidebar, then select **Remember current project**. The project appears in the chooser the next time you open Mission Control or switch projects. Select its path and choose **Open project**. Use **Browse…** when opening a project by directory.

To remove a project path from the chooser, select it and choose **Forget**. Its checkout, workspaces and sessions remain available when you browse to the checkout. If a saved checkout has moved or been replaced, browse to the current checkout and remember it again. The shelf stores its entries in owner-only local state and works offline.

## Save project memory

Enter conventions, decisions or context in **Project memory**, then choose **Save notes**. Each workspace holds up to 4,096 UTF-8 bytes of plain text. The notes persist when Mission Control closes. Save edits before switching repositories or closing the window.

The launch form uses the workspace to group sessions. To also share its saved notes, select **Include memory** and review the exact text before launch. The selected models receive those notes as part of the task prompt, including any hosted providers selected for a fleet or workflow. Shared notes are also kept in the corresponding host task prompts. Keep credentials out of the notes.

For notes you want to reuse across workspaces in the same project, open [Agent memory](agent-memory.md) in Studio. Select those entries independently at launch. Studio shows both sets of notes before sharing them.

## Share a version

Choose **Sync workspaces…** to [publish the saved name and notes to a registered controller](workspace-sync.md) or compare a worker’s copy with your own. Sessions and active selections stay local. Save any drafts you want to publish first.

## Manage workspaces

Choose **Rename** to update a workspace's display name. **Reload workspaces** loads changes saved in another window and preserves your draft. If the saved notes have changed, copy any edits you want to keep, choose **Discard edits**, then merge your edits into the latest notes and save.

**Delete** asks for confirmation before removing the workspace and its saved notes. You can still open existing sessions from Mission Control's session sidebar.

Each Git worktree has a separate workspace directory in Kazeni's private host state. The workspace files use owner-only permissions and stay outside Git and guest checkouts. Project memory contains only the notes you save here or explicitly import from a worker.
