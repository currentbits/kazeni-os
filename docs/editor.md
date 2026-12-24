# Visual workflow editor

[CI guide](ci.md) · [Workflow reference](workflows.md)

The editor is a **working preview** in Mission Control 0.15. It edits files on disk and is covered by offscreen tests. It has not been tried with a screen reader or on the 16 GB reference machine.

## Open the editor

Press **Ctrl+K** and choose **Edit workflows** in Mission Control. You can also open **Continuous integration** and select **Edit workflows**, or press **Ctrl+E**. The editor opens the file named next to **Plan workflow**. If that file does not exist yet, the editor starts a new draft under that name.

The editor reads and writes `.kazeni/workflows/*.yml` and `*.yaml` in the repository's **working tree**. It never runs a workflow, never stages a file and never commits.

## Drafts and committed runs

**Plan workflow** and every run still read the **committed** workflow at the ref you review, as before. The banner at the top of the editor shows how the draft relates to `HEAD`.

| Banner | Meaning |
| --- | --- |
| Matches HEAD | The saved draft is the content a run at `HEAD` would use |
| Differs from HEAD | Runs keep using the committed version until you commit this draft |
| Not in HEAD | Commit the file before **Plan workflow** can find it |
| Unsaved changes / New file, not saved | Only the editor holds these changes |

After you save, the CI panel shows a reminder to commit the draft before planning a run. The run review dialog names the commit it read the workflow from.

## Edit the pipeline

The **Pipeline** tab draws each job as a card, with arrows for `needs`. Jobs are arranged in columns by dependency depth. A red outline marks jobs caught in a dependency cycle.

- Drag from one job onto another to make the second job wait for the first. Dragging again removes the dependency. The editor refuses a dependency that would create a cycle.
- Select a job to edit its ID, runner, timeout, `needs` and steps in the inspector. Renaming a job updates the `needs` lists and `inputs` that refer to it.
- Add, remove and reorder steps. Each step has a name and a shell command.
- Edit the workflow name and the `manual`, `push` and `pull_request` triggers above the tabs.

The visual editor does not edit `matrix`, `artifacts`, `dependencies`, `inputs`, `env` or step options such as `if` and `timeout_minutes`. It keeps them as written and labels files and matrices on the job card. Edit them in the **YAML** tab.

The **YAML** tab holds the exact text that **Save draft** writes. Typing there updates the graph whenever the text parses. Text edits keep comments and formatting. A visual edit rewrites the file in a normalised layout and drops comments, and the editor warns once when that happens. The editor will not return to the Pipeline tab while the YAML cannot be read.

The line under the tabs shows the result of the CI parser (`kazeni.workflow.parse`) for the current text, including the job count after matrix expansion. Saving a workflow that the parser rejects needs confirmation, so you can keep an unfinished draft.

## Keyboard

| Keys | Action |
| --- | --- |
| Ctrl+S | Save draft |
| Ctrl+J | Add a job after the selected job |
| Ctrl+T | Add a step after the selected step |
| Alt+Up, Alt+Down | Move the selected step |
| Ctrl+G | Focus the graph |
| Arrow keys (graph) | Select the previous or next job |
| Insert, Delete (graph) | Add or delete a job |
| Ctrl+1, Ctrl+2 | Pipeline or YAML tab |
| Ctrl+R | Reload from disk |
| Esc | Close, offering to save unsaved changes |

## How files are protected

- File names must be plain names ending in `.yml` or `.yaml`, the same rule **Plan workflow** uses. Paths, hidden names and `..` are refused.
- `.kazeni` and `.kazeni/workflows` are opened without following symbolic links. A linked directory or workflow file is refused. Fifos, devices and files over 128 KiB are refused.
- Saving writes a temporary file in the same directory, then replaces the target atomically. Existing file permissions are kept.
- The editor remembers a SHA-256 hash of the file it loaded. If another program changed the file, saving stops with a conflict and leaves the other version in place. A new file is only created if no file with that name exists.
- The directories are created when the first draft is saved.

A program that changes the file in the instant between the final check and the rename can still be overwritten. The editor does not lock files.

## Screenshot harness

Render the editor offscreen to a PNG without opening Mission Control:

```sh
QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python -m kazeni.pipeline_editor \
  --repo /path/to/repo --file verify.yml --job guest --screenshot /tmp/editor.png
```

`--job` selects a job in the inspector. The harness only reads the workflow. It does not save anything. Use a throwaway clone if you also want to try edits by hand.

## Tests

```sh
QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python -m unittest tests.test_pipeline_editor -v
```

The tests use temporary Git repositories. They cover symbolic-link and path traversal refusal, conflict detection, preservation of advanced fields, YAML round trips through the CI parser, dragging to connect jobs, keyboard deletion and the CI panel integration.

## Not yet supported

- Visual editing of matrices, artifacts, inputs, environment variables and step options
- Preserving comments through visual edits
- Undo history beyond reloading from disk
- Committing or running a draft from the editor. This is intentional: runs only use reviewed commits.
