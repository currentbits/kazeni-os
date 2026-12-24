# Agent workflow templates

An agent workflow template saves the shape of a team so you don't have to retype it. Each template holds two to six child assignments, their order, a lead verification prompt, a total model-turn budget and a shared deadline. Saving a template does not launch anything. Models, keys and capacity are still chosen in **New fleet** each time you launch.

These templates are separate from [CI workflows](editor.md), which live in the repository under `.kazeni/workflows`.

The [Studio API, CLI and MCP tools](studio-api.md#build-and-launch-a-workflow) use the same templates and dependency checks as the editor. Programmatic assignment numbers start at zero.

## The editor

The **Agent workflows** dialog lists the current project's templates on the left. Select one to edit it.

- **New workflow** starts a draft as **Parallel** (two assignments at once), **In sequence** (1 → 2 → 3) or **Hybrid** (1 and 2 together, then 3).
- Type each assignment on one line. Use **↑** and **↓** (or **Alt+Up** and **Alt+Down**) to reorder assignments, and **×** to remove one. **Add assignment** adds another row, up to six.
- The numbered **After** controls make an assignment wait for earlier ones. The waiting VM starts from their combined patch instead of HEAD. You can also draw these links in the [workflow graph](#edit-the-graph) above the list. Assignments that nothing waits for pass their patches to the lead.
- **Total model turns** (4–40, with at least one turn for each child and the lead) and **Shared deadline** (1–60 minutes) have the same limits as **New fleet**. The line below them shows how the turns are split.
- **Save** (**Ctrl+S**) stores the template. **Rename…** (**F2**) renames a saved template without saving your other edits. **Delete** asks for confirmation first. Running fleets are not affected.
- **Close** leaves without launching. If there are unsaved changes, Kazeni asks before discarding them.
- **Review launch** (**Ctrl+Return**) saves any changes and returns the template to Mission Control, which opens it in **New fleet** for review.

### Edit the graph

The graph above the assignment rows shows each assignment as a numbered card, grouped into stages from left to right. Orange arrows pass a patch from one assignment to the next. Dashed grey arrows show which patches reach the **Lead review** card. Each card shows whether that assignment **Starts from HEAD** or which assignments it follows. The lead card shows how many patches it checks.

Changes in the graph, the **Pass patch from** controls and the **After** buttons use the same rules. Choose **Save** to store your changes.

| Action | Mouse | Keyboard (graph focused) |
| --- | --- | --- |
| Focus the graph | Click it | **Ctrl+G**, or **Tab** from the workflow name |
| Select a card | Click | **Arrow keys**, **Home**, **End** |
| Link or unlink two assignments | Drag from one card to the other | **Space** on the first card, select the second, **Space** again. **Esc** cancels |
| Make the selected assignment wait for assignment *n* | Right-click › **Wait for assignment *n*** | **1** through **6** toggle links |
| Remove one arrow | Click the arrow, then choose **Remove link** | **Delete** or **Backspace** on a selected arrow |
| Make the selected assignment start from HEAD | Right-click › **Start from HEAD** | **Delete** on the card |
| Edit the text of a card | Double-click | **Return**. The lead card opens the lead prompt |
| Reorder | — | **Alt+Up** and **Alt+Down** |
| Edit menu | Right-click a card | **Menu** key |

A link always runs from the earlier assignment to the later one, whichever card you start from. Kazeni does not create a link that breaks a rule. Instead, the status line explains why. During a drag, the target card turns green when the link is allowed and red when it is not. Assignments that nothing waits for always go to the lead, so dropping on the lead card does not create a link.

You can also select the patch source and the waiting assignment in **Pass patch from**, then choose **Connect** or **Remove link**. The line under the controls shows what will change or why a proposed dependency is unavailable. Selecting a solid arrow fills in both assignments.

On narrow windows, longer sequences scroll horizontally inside the graph and following the cards with the keyboard brings each selection into view. Long titles are shortened on the cards. Hover over a card to read the full text. Selecting a card highlights its row, and focusing a row or the lead prompt selects the matching card. Screen readers announce the graph as **Workflow graph**, with a description that lists each assignment, what it waits for and which patches the lead reviews.

### Dependency rules

- An assignment can only wait for earlier assignments.
- Each assignment's patch can continue in at most one later VM. Patches accumulate, so if two VMs both continued the same patch, the lead would receive those changes twice. The editor disables any **After** button that would break this rule and explains why when you hover over it.
- Moving an assignment keeps the dependencies that still point to an earlier assignment and drops any that now point to a later one.

| Shape | Dependencies (zero-based) |
| --- | --- |
| Parallel | `[[], []]` or `[[], [], []]` |
| In sequence | `[[], [0], [1]]` |
| Hybrid | `[[], [], [0, 1]]`, `[[], [], [0]]` or `[[], [0], []]` |
| Not allowed | `[[], [0], [0]]` (one patch feeds two assignments) |

## Storage and privacy

Templates are stored privately for each project in Mission Control's state directory, in `agent-workflows` beside the project's task records. They are not added to the repository or included in exported patches. The folder is created with mode `0700` and each template is a `0600` JSON file named by a random ID.

- Templates contain only `title`, `prompt`, `children`, `needs`, `limit` and `minutes`. A file with any other field, such as a provider, model, endpoint or key, is rejected. Text that looks like an API key, access token or private key is refused, with a reminder to use the launch form or the [vault](vault.md) instead.
- Each create, save, rename and delete holds a lock on the folder and checks that the file still matches the version you opened. If another window changed or deleted the template, nothing is overwritten. Kazeni shows a conflict and offers **Reload**.
- Titles are unique within a project, ignoring case. A project can keep up to 100 templates of up to 64 KiB each.
- Symbolic links are refused for the folder, its lock file and the template files. Unreadable or invalid files are hidden from the list and reported in the status line.

## For integrators

`kazeni.agent_workflow_editor.WorkflowEditor(parent, mission)` is a `QDialog`. After `exec()` returns accepted, `editor.workflow` contains:

```python
{"title": str, "prompt": str, "children": list[str],
 "needs": [[int, ...], ...], "limit": int, "minutes": int}
```

`kazeni.workflow_canvas.WorkflowCanvas` is the graph widget. It never changes a template itself. Call `show_steps(titles, needs)` to redraw it. It emits `linkRequested(child, need)` to toggle a dependency, `clearRequested(child)`, `editRequested(index)`, `selectionChanged(index)`, `edgeSelected(child, need)` and `notice(text, refused)`. Indices are zero-based; `workflow_canvas.LEAD` (−2) is the lead card and `NONE` (−1) means no selection. `link_state(needs, a, b)` returns the oriented `(child, need)` pair, whether the toggle is allowed and the message shown. The editor applies each request with `agent_workflows.toggle_need`. The editor's former read-only `Preview` widget has been removed. `editor.preview` and `editor.canvas` both refer to the graph.

`kazeni.agent_workflows.Templates(mission)` provides `list`, `read`, `create`, `save`, `rename` and `delete`. Dependency checks use `fleet.validate_needs(needs, count)`, so the editor and the launch path apply the same rules.
