# Studio fleet dashboard

[Studio](studio.md) · [Mission Control](mission.md) · [Approvals](approvals.md) · [CI](ci.md) · [Roadmap](roadmap.md)

The **Fleet** tab in Studio shows everything the current project is running across agent fleets, individual VM sessions, pending approvals and local CI runs. The tab only reads this information. To act on an item, it hands you over to the matching place in Mission Control.

## What it shows

Five summary tiles sit at the top. Select a tile, or focus it and press Enter or Space.

| Tile | Shows | Selecting it |
| --- | --- | --- |
| VM capacity | VMs in use out of the host limit, how many more can start and the memory reserved | Opens **Workers** |
| Needs you | Package and follow-up agent requests and questions from agents | Filters to items that need you when questions are waiting. Otherwise opens **Approvals** |
| Agent fleets | Fleets with a live VM | Shows fleets only |
| VM sessions | Live VMs in this project, including fleet members, and how many are queued | Shows sessions only |
| CI jobs | CI jobs that are not finished, and how many are running or queued | Shows CI runs only |

## Watch local resources

Below the summary tiles, **Host CPU**, **Host memory** and **Project disk** update every two seconds while Fleet is visible. Each graph keeps up to 30 readings for the open dashboard. It shows CPU busy time across all logical cores, physical memory in use, or space in use or reserved on the checkout volume. The memory tile also shows available memory from the scheduler, which can be lower because of a cgroup memory limit. The **VM capacity** tile shows the scheduler's slot and reservation counts.

Select a running session or an assignment to see the host QEMU process's CPU and resident memory. A reading of 100% CPU equals one logical core. CPU needs two readings to calculate a rate. If the host cannot read or verify a VM process, the session reports that its readings are unavailable.

## Browse project activity

The list below has four sections.

- **Needs you** lists each pending package or delegation request with the session that made it.
- **Agent fleets** shows each fleet with its lead and up to six numbered assignments. The progress column counts finished assignments. A fleet waiting for an approval is marked **Approval needed**. A fleet with a question is marked **Reply needed** when no approval is waiting.
- **Sessions** lists standalone agents, manual coding sessions and reports with their state, model, step count or remaining lease.
- **CI runs** shows the newest runs with their commit, trigger and age. Expand a run to see each job, its platform or error, and its duration.

Active items are listed first and expanded. The list keeps the 6 most recent finished fleets and the 20 most recent finished sessions, and a note at the bottom of the details pane says how many others are hidden.

## Find and filter

- Type in the search field to match names, models, providers, packages, Forgejo references, CI workflows, jobs, commits and IDs. Separate words must all match.
- **All states** narrows the list to items that **need you**, **active** items, **queued** items, items that **failed or stopped**, or **finished** items. A fleet stays visible when any of its members matches.
- **Everything** narrows the list to fleets, sessions or CI runs. Approvals stay visible with fleets and sessions.

When nothing matches, **Clear filters** resets the search and both filters.

## Act on an item

Select an item to see its state and actions in the details pane. Drag the divider to adjust the width of the activity list. Press Enter, or double-click, to take the first action.

| Item | Actions |
| --- | --- |
| Approval | **Review in Approvals**, **Open session** |
| Fleet | **Reply in Studio** for a pending question, **Review approval** if one is waiting, **Open lead session**, **Task graph**, **Live desktops** |
| Session | **Reply in Studio** for a pending question, **Review approval** for a pending request, **Open session** |
| CI run or job | **Open CI** |

**New fleet…** opens the New fleet dialog. **New agent…** opens the single-agent launch form. When the project has no sessions or CI runs yet, the tab explains each option and also offers **Plan a CI workflow**.

## What the dashboard reads

- Sessions, fleets and approvals come from the same task snapshot that Mission Control already refreshes. The tab does not read task directories itself.
- CI runs are read directly from the newest 12 `status.json` records in the project's private state directory. The reads never lock, update or cancel a run. Changed files are parsed again only when they change. Files larger than 1 MiB, symbolic links, invalid JSON and records whose ID does not match their folder are skipped. The folder is scanned at most every 5 seconds and only while the tab is visible.
- Host capacity comes from the window's latest reading when it provides one. Otherwise the tab asks the scheduler at most every 5 seconds while visible.
- Resource readings use Linux process and host counters and the checkout filesystem's available space. Studio checks the executable and working directory of each recorded VM process against its current local session. Sampling runs in the background and stops when the tab is hidden.
- Titles, models, job names, errors and requests are untrusted text. They are shown as a single line of plain text, with control and bidirectional characters removed. Tooltips are escaped.

## Limitations

- The tab cannot approve, deny, stop, cancel or start anything itself. Those actions stay in Approvals, the session view, CI and the launch dialogs.
- A CI run whose coordinator stopped unexpectedly is shown with the last state it recorded. The CI view reconciles such runs when you open them.
- **Open CI** opens the CI window without preselecting the run.
- Only the current project's sessions and runs are shown. Resource readings cover the local host and its project sessions. Select **VM capacity** to open Workers for remote machines.
- Sessions are not yet filtered by Studio workspace.

## Tests

```sh
QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python -m unittest tests.test_studio_resources tests.test_studio_fleet -v
```
