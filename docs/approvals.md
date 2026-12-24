# Approval inbox

Open **Mission Control → Approvals** to see every decision the running sessions in the
current project are waiting for. The inbox lists two kinds of request:

- **Package** — an agent asks to install an offline package from the guest image cache
  inside its own VM. The host system is not changed.
- **Delegation** — an agent asks to hand part of its task to a new disposable VM.
  The card shows the agent's request text.

Each card names the session and shows its role, the lead it works for, its model,
progress, remaining lease time and the first characters of the task ID. Requests
appear in the order their sessions started. Only running sessions are listed. A
request disappears once it has been decided or its session stops.

## Decide a request

Decide each request separately. There is no bulk approval.

- **Approve** installs the package in that session's guest.
- **Approve…** on a delegation opens a form where you choose the model and review the
  launch. Nothing starts until you confirm it there.
- **Deny** refuses the request. The session keeps running.
- **Inspect session** opens the session with its desktop, log and agent timeline.

Mission Control reports a failed decision in a message. **Working…** marks a decision
that is still being sent. Its buttons stay disabled until the result arrives.

Approval is unavailable while a session is paused in Kitsu. Deny remains available.
If a request is incomplete, inspect the session to decide it there.

## Safeguards

- Approve and Deny become available shortly after a card appears or the page opens,
  so a click aimed at something else cannot decide a new request.
- Each card is bound to one request. If an agent replaces its request, including a
  changed request text, a new card takes its place.
- A second click on the same decision is ignored.
- Request text, session titles and model names are shown as plain text. Markup is
  displayed literally, and control and bidirectional override characters are replaced.
  Treat the request text as written by the agent, not by Kazeni.

## Keyboard

Press **Tab** to move through a card's request text, **Inspect session**, **Deny** and
**Approve** in that order, then on to the next card. Press **Space** or **Enter** to
activate the focused button. Tab leaves the request text without changing it. When a
request you were focused on disappears, focus moves to **Inspect session** on the next
card, never to an approval button.

On narrow windows the buttons stack vertically and the list scrolls.

## For integrators

`kazeni.approvals_panel.ApprovalsPanel` is a `QWidget` page. The window owns dispatch,
forms and error reporting.

| Member | Purpose |
| --- | --- |
| `set_tasks(tasks)` | Pass `Mission.tasks()` on every refresh. Unchanged cards are not rebuilt. |
| `set_busy(task_id, busy)` | Disable decisions for a session while an action is in flight |
| `pending_count()` | Number of requests shown |
| `open_task(str task_id)` | Owner chose **Inspect session** |
| `decide_package(str task_id, str package, str request_id, bool approve)` | Exact `pending_package` and `request_id` of the card |
| `decide_delegation(str task_id, str request_id, bool approve)` | `delegation["id"]` of the card. On approval, show the model and launch form |
| `count_changed(int)` | Emitted when the number of requests changes, for a navigation badge |

A package request needs `pending_package` (a string) and `request_id`. A delegation
request needs `delegation = {"id": str, "prompt": str}`. Both are read only from tasks in
the `running` state. Validate the request again against current task state before
acting on a signal.
