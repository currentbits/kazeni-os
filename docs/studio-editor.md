# Studio editor

[Studio](studio.md) · [Guest terminal](studio-terminal.md) · [Workspaces](workspaces.md)

The **Files** tab edits text files in your local checkout. Each open file has its own tab and buffer, so you can edit several files and save them when you are ready.

## Open files

Open a file from the project tree, from **Ctrl+P** or with **Open in editor** in **Changes**. Studio reads UTF-8 text files up to 2 MiB and refuses symbolic links and binary files. Opening a file that is already open switches to its tab.

Studio keeps up to twelve files open. When the limit is reached, opening another file closes the oldest background tab without unsaved edits. If every background tab has unsaved edits, save or close one first.

Each buffer keeps its own text, undo history, cursor, selection and scroll position. Switching tabs never prompts and never discards edits. Tabs can be dragged to a new order. When two open files share a name, the tab also shows the folder.

## Unsaved changes

A tab with unsaved edits starts with **●**. The **Files** tab title shows how many files are unsaved, for example **Files · 2 unsaved**. The path above the editor shows **unsaved** for the current file.

- **Save** or **Ctrl+S** writes the current file.
- **Save all** or **Ctrl+Shift+S** writes every unsaved file. If one save is refused, Studio still writes the others, reports the refusal and shows that file.
- Closing a tab with unsaved edits asks whether to save it. Closing a clean tab does not ask.

Saving never stages, commits, formats or runs project code.

Studio asks once about every unsaved file before applying a reviewed agent patch, opening **Review commit…** in [Git](studio-git.md), closing Studio or leaving it for another Mission Control view or session.

The prompt lists the files. **Save** writes them all and continues only if every save succeeds. **Discard** reads the files back from disk before a patch or commit review. When you close Studio, discarded edits are dropped. **Cancel** keeps everything as it was.

## Changes made outside Studio

Studio records a SHA-256 hash of the bytes it read for each buffer. It compares open files with the working tree when the Studio window regains focus, when you switch to a tab, when you press **F5** and after a patch is applied.

- A file without unsaved edits follows the disk. Studio reloads it and keeps the cursor near its previous position.
- A file with unsaved edits keeps your text. Its tab ends with **!** and the path shows **changed on disk**. **Save** is refused until you choose **Reload**, which discards your edits and reads the new version.
- If a file was deleted, the tab shows **deleted on disk**. **Save** writes your text back as a new file. After a patch is applied, tabs without edits whose files were removed are closed.

A program can still change a file in the instant between Studio's final check and the rename. Studio does not lock files.

## Keyboard

| Keys | Action |
| --- | --- |
| Ctrl+Tab, Ctrl+Shift+Tab | Next or previous open file, from the editor |
| Ctrl+Page Down, Ctrl+Page Up | Next or previous open file in **Files**. Other tabs keep switching Studio views |
| Alt+1 to Alt+9 | Go to the first to ninth open file |
| Ctrl+W | Close the current file in **Files** |
| Ctrl+S | Save the current file |
| Ctrl+Shift+S | Save all unsaved files |
| Ctrl+R | Reload the current file from disk |
| Ctrl+E, Ctrl+Shift+E | Focus the editor or the project tree |
| Ctrl+J | Show, focus or hide the docked terminal |

## Terminal below the editor

Press **Ctrl+J** or choose **Terminal** above the editor to show the [guest terminal](studio-terminal.md) in a panel under the editor. Drag the divider to change the height. Studio remembers it while the window is open.

The panel and the **Terminal** tab show the same terminal. The selected guest, command drafts, history, transcript and interactive shell stay the same when you switch. Choose **Full tab** or press **Ctrl+`** for more space. Returning to **Files** brings the terminal back to the panel if it was open.

The interactive shell receives almost every key, including **Ctrl+J**. Press **Ctrl+Tab** to move focus from the panel back to the editor. Choose **Hide** to close the panel. The guest keeps running under its original lease.

The editor works on the host checkout, and the terminal runs in the guest's separate checkout. Saving a file does not copy it into a running guest.

## Restore open files

In a named [workspace](workspaces.md), closing Studio saves the relative paths and cursor positions of the open tabs in private local state. The file contents and unsaved text are never saved there. Reopening Studio reads each file again with the same checks. Files that have become symbolic links, been deleted or can no longer be read are skipped. The file that was active when you closed Studio is active again.

## Limitations

- Unsaved text is kept only in memory while Studio is open.
- The editor has no create, rename or delete commands.
- Panel visibility and height are not saved between Studio windows.
- The terminal panel is available when Studio runs inside Mission Control.
