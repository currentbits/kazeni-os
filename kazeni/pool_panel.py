"""Project compute pool controls for Mission Control's Fleet dashboard."""
from copy import copy
from datetime import datetime
from functools import partial
from hashlib import sha256
from html import escape
from importlib import import_module
import secrets
import time

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from . import agent_dispatch, workers
from .fleet_dashboard import RED, fill, table
from .mission_ui import Job, button, column, label, row
from .review import ReviewPane
from .studio_style import ACCENT, MINT, MUTED

STATES = {
    "queued": ("Queued", ACCENT),
    "checking": ("Checking original worker", ACCENT),
    "running": ("Running", MINT),
    "cancelling": ("Cancelling", ACCENT),
    "finished": ("Finished", MINT),
    "cancelled": ("Cancelled", MUTED),
    "expired": ("Expired", RED),
    "failed": ("Failed", RED),
    "blocked": ("Blocked", RED),
}
CANCELLABLE = {"queued", "checking", "running"}

STYLE = """
QLabel#poolSection {font-size:16px; font-weight:700; color:#e7f2eb}
QLabel#poolSummary {color:#b9ccc6; font-size:13px; font-weight:600}
QFrame#poolDetails {background:#192527; border:1px solid #2b393b; border-radius:8px}
QPlainTextEdit#poolPrompt {background:#141e20; border:1px solid #334043; border-radius:8px; padding:6px}
QPlainTextEdit#poolPrompt:focus {border-color:#9caca8}
QSplitter::handle {background:#293739; margin:4px 0}
"""


def _job_call(name, mission, *args, **kwargs):
    try:
        jobs = import_module(".pool_jobs", __package__)
    except ModuleNotFoundError as exc:
        if exc.name != f"{__package__}.pool_jobs":
            raise
        raise ValueError("Pool requests are unavailable in this build.") from exc
    return getattr(jobs, name)(mission, *args, **kwargs)


def _preview(mission, *, local_only, committed_only):
    from . import compute_pool

    started = time.monotonic()
    result = compute_pool.preview(mission, local_only=local_only, committed_only=committed_only)
    return result, started, time.monotonic(), compute_pool.FRESH_SECONDS


def _prepare(mission):
    settings = _job_call("settings", mission)
    if not settings["enabled"]:
        raise ValueError("Enable this project's compute pool in the CLI before submitting.")
    preview, *_ = _preview(mission, local_only=True, committed_only=False)
    if (not agent_dispatch.COMMIT.fullmatch(settings["commit"])
            or preview["commit"] != settings["commit"]):
        raise ValueError("The checkout is at a different commit. Review the current commit in the CLI.")
    return settings, preview["dirty"]


def _submit(mission, settings, request_id, prompt, options):
    # An external CLI change while the review was open must trigger a new review.
    if _job_call("settings", mission) != settings:
        raise ValueError("Pool settings changed. Close this review and reload the requests before reviewing again.")
    return _job_call("submit", mission, request_id, prompt, commit=settings["commit"],
                     expected_review=settings["review"], **options)


def _patch(mission, record):
    patch = _job_call("patch", mission, record["id"])
    data = patch["patch"].encode("utf-8")
    if (any(patch[key] != record[key] for key in ("id", "commit", "worker"))
            or patch["size"] != len(data) or patch["sha256"] != sha256(data).hexdigest()):
        raise ValueError("The patch does not match the selected request or its verified digest.")
    return patch, data


def _disable(mission):
    from . import compute_pool

    return compute_pool.disable(mission)


def _selectable(text="", name="muted"):
    value = label(text, name, wrap=True)
    value.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
    return value


def _confirm(parent, title, explanation, action):
    dialog = W.QMessageBox(W.QMessageBox.Warning, title, explanation, parent=parent)
    dialog.setTextFormat(Qt.PlainText)
    yes = dialog.addButton(action, W.QMessageBox.AcceptRole)
    back = dialog.addButton("Go back", W.QMessageBox.RejectRole)
    dialog.setDefaultButton(back)
    dialog.setEscapeButton(back)
    dialog.exec()
    return dialog.clickedButton() is yes


def _worker_name(worker):
    return "This computer" if worker == "local" else workers.display_text(worker, 64) or "—"


class TaskReview(W.QDialog):
    """Keep the original request and input together if an acknowledgement is lost."""
    send_requested = C.Signal()

    def __init__(self, parent, settings, dirty, local_only):
        super().__init__(parent)
        self.settings, self.dirty = settings, dirty
        self.request_id = secrets.token_hex(16)
        self.sending = False
        self.setWindowTitle("Review one pool task")
        self.resize(790, 560)
        layout = column(self, 20, 9)
        layout.addWidget(label("Review one pool task", "heading"))
        layout.addWidget(label("The selected computer runs one coding task in a disposable Linux VM. "
                               "Its model destination can receive the prompt and committed project content.",
                               "muted", wrap=True))
        layout.addWidget(_selectable("Approved commit  " + settings["commit"], "poolSummary"))
        layout.addWidget(_selectable("Request ID  " + self.request_id))

        self.local_only = W.QCheckBox("Run on this computer only")
        self.local_only.setChecked(local_only or not settings["workers"])
        self.local_only.setEnabled(bool(settings["workers"]))
        layout.addWidget(self.local_only)
        self.targets = table("Approved model destinations", ("Computer", "Model", "Model destination"), (1, 2))
        self.targets.setMinimumHeight(110)
        layout.addWidget(self.targets, 1)

        self.title = W.QLineEdit(placeholderText="Task title (optional)", maxLength=agent_dispatch.TITLE_CHARS)
        self.title.setAccessibleName("Task title")
        layout.addWidget(self.title)
        self.prompt = W.QPlainTextEdit(objectName="poolPrompt", placeholderText="What should the agent change or check?")
        self.prompt.setAccessibleName("Task instructions")
        self.prompt.setMinimumHeight(92)
        layout.addWidget(self.prompt, 1)
        self.input_error = label("", "muted", wrap=True)
        layout.addWidget(self.input_error)

        self.committed_only = W.QCheckBox("Use only the approved commit and omit uncommitted changes")
        self.committed_only.setVisible(dirty)
        layout.addWidget(self.committed_only)
        self.note = label("This checkout has uncommitted changes." if dirty else
                          "Kazeni checks local capacity first.", "muted", wrap=True)
        layout.addWidget(self.note)
        self.back = button("Close", self.reject)
        self.send = button("Submit one task", self.send_requested.emit, "primary")
        self.send.setAutoDefault(False)
        self.back.setAutoDefault(False)
        layout.addLayout(row(None, self.back, self.send))

        self.local_only.toggled.connect(self.show_targets)
        self.committed_only.toggled.connect(self.update_submit)
        self.title.textChanged.connect(self.update_submit)
        self.prompt.textChanged.connect(self.update_submit)
        self.show_targets()
        self.update_submit()
        self.prompt.setFocus()

    def show_targets(self):
        targets = [("This computer", self.settings["local"])]
        if not self.local_only.isChecked():
            targets += [(workers.display_text(target["worker"], 64), target) for target in self.settings["workers"]]
        fill(self.targets, [
            (index, [name, workers.display_text(target.get("model"), 256) or "—",
                     workers.display_text(target.get("model_destination"), 512) or "—"],
             0, MINT, workers.display_text(target.get("provider"), 120) or name)
            for index, (name, target) in enumerate(targets)
        ])

    def update_submit(self):
        prompt = self.prompt.toPlainText().strip()
        title = self.title.text().strip()
        size = len(prompt.encode("utf-8"))
        error = ""
        if size > agent_dispatch.PROMPT_BYTES:
            error = "Task instructions can be up to 16 KiB."
        elif title and not title.isprintable():
            error = "Use printable text in the task title."
        self.input_error.setText(error)
        self.input_error.setVisible(bool(error))
        self.send.setEnabled(not self.sending and size > 0 and not error
                             and (not self.dirty or self.committed_only.isChecked()))

    def sending_request(self):
        self.sending = True
        for field in (self.local_only, self.committed_only, self.back):
            field.setEnabled(False)
        self.title.setReadOnly(True)
        self.prompt.setReadOnly(True)
        self.note.setText("Submitting this request…")
        self.update_submit()

    def send_failed(self, error):
        self.sending = False
        self.back.setEnabled(True)
        self.note.setText(f"{error}\nYou can retry with the same request ID or close and reload the request list.")
        self.send.setText("Retry same request")
        self.update_submit()

    def reject(self):
        if not self.sending:
            super().reject()


class PatchReview(W.QDialog):
    def __init__(self, parent, result, data):
        super().__init__(parent)
        self.setWindowTitle("Verified pool patch")
        self.resize(930, 640)
        layout = column(self, 20, 8)
        layout.addWidget(label("Verified pool patch", "heading"))
        layout.addWidget(_selectable(f"Request {result['id']}  ·  {_worker_name(result['worker'])}"))
        layout.addWidget(_selectable(f"Base commit  {result['commit']}"))
        layout.addWidget(_selectable(f"SHA-256  {result['sha256']}  ·  {result['size']:,} bytes"))
        if result["stale"]:
            layout.addWidget(label("Stale result. The project is now at a different commit.", "poolSummary", wrap=True))
        self.diff = ReviewPane()
        self.diff.patch_name = f"pool-{result['id']}.patch"
        self.diff.set_patch(data, "This request completed without file changes.")
        layout.addWidget(self.diff, 1)
        layout.addLayout(row(None, button("Close", self.reject)))


class ComputePoolDialog(W.QDialog):
    def __init__(self, parent, mission):
        super().__init__(parent)
        self.mission = copy(mission)
        self.mission._history, self.mission._closed = {}, {}
        self.job = self.preview_report = self.review = None
        self.records = {}
        self.can_submit, self.remote_enabled, self.approval = False, None, None
        self.setWindowTitle("Compute pool")
        self.resize(980, 660)
        self.setMinimumWidth(680)
        self.setStyleSheet(STYLE)
        layout = column(self, 20, 10)

        self.policy = label("Reading project approval…", "poolSummary", wrap=True)
        self.stop_button = button("Stop remote placements…", self.stop_remote)
        self.new_button = button("New task…", self.prepare_task, "primary")
        project = label(self.fontMetrics().elidedText(mission.repo.name, Qt.ElideMiddle, 160), "fleetProject")
        project.setToolTip(escape(str(mission.repo)))
        layout.addLayout(row(label("Compute pool", "heading"), project, None, self.stop_button, self.new_button))
        layout.addWidget(self.policy)

        capacity = W.QWidget()
        upper = column(capacity, gap=7)
        self.preview_button = button("Preview capacity", self.preview)
        upper.addLayout(row(label("Placement preview", "poolSection"), None, self.preview_button))
        self.local_only = W.QCheckBox("Local computer only")
        self.committed_only = W.QCheckBox("Preview the committed snapshot only")
        self.committed_only.setToolTip("Omit staged, unstaged and untracked changes from the preview.")
        upper.addLayout(row(self.local_only, self.committed_only, None))
        self.forecast = label("", "muted", wrap=True)
        upper.addWidget(self.forecast)
        self.capacity = table("Pool capacity", ("Computer", "Free slots", "Sample age", "Placement reason"), (3,))
        self.capacity.setMinimumHeight(108)
        upper.addWidget(self.capacity, 1)
        self.local_only.toggled.connect(self.clear_preview)
        self.committed_only.toggled.connect(self.clear_preview)
        self.clear_preview()

        requests = W.QWidget()
        lower = column(requests, gap=7)
        self.refresh_button = button("Reload list", self.refresh)
        self.refresh_button.setToolTip("Read saved project requests and pool approval")
        self.status_button = button("Check status", self.check_status)
        self.status_button.setToolTip("Refresh the selected request from its current destination")
        lower.addLayout(row(label("Pool requests", "poolSection"), None, self.refresh_button, self.status_button))
        self.requests = table("Pool requests", ("Task", "Status", "Computer", "Queue", "Deadline"), (0,))
        self.requests.setMinimumHeight(76)
        self.requests.currentItemChanged.connect(self.show_request)
        lower.addWidget(self.requests, 1)

        detail = W.QFrame(objectName="poolDetails")
        detail_layout = column(detail, 9, 5)
        self.identity = _selectable("No requests yet", "poolSummary")
        self.request_detail = _selectable()
        self.cancel_button = button("Cancel request…", self.cancel)
        self.patch_button = button("Review patch…", self.review_patch)
        actions = row(self.identity, None, self.cancel_button, self.patch_button)
        actions.setStretch(0, 1)
        detail_layout.addLayout(actions)
        detail_layout.addWidget(self.request_detail)
        lower.addWidget(detail)

        split = W.QSplitter(Qt.Vertical)
        split.setChildrenCollapsible(False)
        split.addWidget(capacity)
        split.addWidget(requests)
        split.setSizes([250, 295])
        layout.addWidget(split, 1)
        self.note = label("", "muted", wrap=True)
        footer = row(self.note, None, button("Close", self.reject))
        footer.setStretch(0, 1)
        layout.addLayout(footer)
        for control in self.findChildren(W.QPushButton):
            control.setAutoDefault(False)

        self.age_timer = C.QTimer(self, interval=1000)
        self.age_timer.timeout.connect(self.show_preview)
        self.update_actions()
        self.requests.setFocus()

    def showEvent(self, event):
        super().showEvent(event)
        self.age_timer.start()
        self.refresh()

    def hideEvent(self, event):
        self.age_timer.stop()
        super().hideEvent(event)

    def selected(self):
        item = self.requests.currentItem()
        return self.records.get(item.data(0, Qt.UserRole)) if item else None

    def update_actions(self):
        idle = self.job is None
        selected = self.selected() or {}
        state = selected.get("state")
        for control in (self.refresh_button, self.preview_button, self.local_only, self.committed_only):
            control.setEnabled(idle)
        self.stop_button.setEnabled(idle and self.remote_enabled is not False)
        self.new_button.setEnabled(idle and self.can_submit)
        self.status_button.setEnabled(idle and bool(selected))
        self.cancel_button.setEnabled(idle and state in CANCELLABLE)
        self.patch_button.setEnabled(idle and state == "finished")

    def start(self, action, message, work):
        if self.job is not None:
            return
        self.note.setText(message)
        self.job = Job(action, work)
        self.job.signals.done.connect(self.completed, Qt.QueuedConnection)
        self.update_actions()
        C.QThreadPool.globalInstance().start(self.job)

    def refresh(self):
        mission = self.mission

        def read():
            from . import compute_pool

            records = _job_call("records", mission)
            try:
                policy = compute_pool.status(mission)
                remote = bool(policy["enabled"] and policy.get("workers"))
                return records, _job_call("settings", mission)["enabled"], remote, policy.get("review"), ""
            except (OSError, ValueError, LookupError) as exc:
                return records, False, None, None, str(exc)

        self.start("reload", "Reading project requests…", read)

    def set_policy(self, can_submit, remote_enabled, approval=None):
        if (self.can_submit, self.remote_enabled, self.approval) != (can_submit, remote_enabled, approval):
            self.clear_preview()
        self.can_submit, self.remote_enabled, self.approval = can_submit, remote_enabled, approval
        if remote_enabled is None:
            text = "Project pool approval unavailable"
        elif can_submit:
            text = "Remote placements enabled for this project" if remote_enabled else "Local-only placement approved"
        elif remote_enabled:
            text = "Remote previews enabled. Use the CLI to approve a local model for submissions."
        else:
            text = "Remote placements off. Use the CLI to review and enable the pool."
        self.policy.setText(text)

    def clear_preview(self):
        self.preview_report = None
        self.show_preview()

    def preview(self):
        self.clear_preview()
        self.start("preview", "Checking capacity…", partial(
            _preview, self.mission, local_only=self.local_only.isChecked(),
            committed_only=self.committed_only.isChecked()))

    def show_preview(self):
        if self.preview_report is None:
            self.forecast.setText("Preview where one coding VM could start. Capacity can change before placement.")
            self.forecast.setToolTip("")
            fill(self.capacity, [])
            return
        result, started, received, freshness = self.preview_report
        now = time.monotonic()
        decision = result["decision"]
        rows = [("This computer", result["local"], now - started)]
        rows += [(_worker_name(target["worker"]), target, target["age_s"] + now - received)
                 for target in result["workers"]]
        stale = False
        capacity = []
        for index, (name, target, age) in enumerate(rows):
            aged = target.get("stale") or age >= freshness
            stale = stale or aged
            available = target.get("available", 0)
            reason = workers.display_text(target.get("reason"), 280) or "—"
            color = MUTED if aged else MINT if available else ACCENT
            capacity.append((index, [name, str(available), f"{int(age)} s" + (" · Stale" if aged else ""),
                                     reason], 2, color, reason))
        fill(self.capacity, capacity)
        predicted = {
            "local": "This computer has capacity",
            "remote": f"Forecast worker  {_worker_name(result['worker'])}",
            "wait": "Request would wait",
            "blocked": "Placement blocked",
        }[decision]
        if stale and decision != "blocked":
            predicted = "Capacity preview has stale samples. Preview again for the current placement."
        reasons = [predicted]
        if decision == "blocked" and result.get("dirty") and not self.committed_only.isChecked():
            reasons.append("Uncommitted changes would be omitted. Select Preview the committed snapshot only.")
        elif decision == "blocked" or (decision == "wait" and not stale):
            reasons.append(workers.display_text(result.get("reason"), 280))
        if result.get("dirty") and decision != "blocked":
            reasons.append("Uncommitted changes omitted")
        self.forecast.setText("  ·  ".join(filter(None, reasons)))
        self.forecast.setToolTip(f"Previewed commit  {result['commit']}")

    def show_records(self, select=None):
        records = sorted(self.records.values(), key=lambda record: record["created_at"], reverse=True)
        rows = []
        for record in records:
            state, color = STATES.get(record["state"], ("Unknown", MUTED))
            if record["state"] == "checking" and record["worker"] == "local":
                state = "Checking local session"
            title = workers.display_text(record.get("title"), 120) or "Coding task"
            position, deadline = record.get("position"), record.get("deadline")
            rows.append((record["id"], [
                title, state, _worker_name(record.get("worker")),
                str(position) if position is not None else "—",
                datetime.fromtimestamp(deadline).strftime("%d %b, %H:%M:%S") if deadline else "—",
            ], 1, color, f"{title} · {record['id']}"))
        fill(self.requests, rows)
        if select or not self.requests.currentItem():
            for index in range(self.requests.topLevelItemCount()):
                item = self.requests.topLevelItem(index)
                if select is None or select == item.data(0, Qt.UserRole):
                    self.requests.setCurrentItem(item)
                    break
        self.show_request()

    def show_request(self, *_):
        record = self.selected()
        self.identity.setText(f"Request ID  {record['id']}" if record else "No requests yet")
        lines = []
        if record:
            lines.append(f"Commit  {record['commit']}")
            if task := workers.display_text(record.get("task"), 64):
                lines.append(f"Session  {task}")
            if reason := workers.display_text(record.get("reason"), 260):
                lines.append(reason)
            if local := workers.display_text(record.get("local_reason"), 260):
                lines.append(f"Local placement  {local}")
        self.request_detail.setText("\n".join(lines))
        self.request_detail.setVisible(bool(lines))
        self.update_actions()

    def prepare_task(self):
        self.start("prepare", "Reading the approved commit and model destinations…", partial(_prepare, self.mission))

    def submit(self):
        review = self.review
        if not review.send.isEnabled() or self.job is not None:
            return
        prompt = review.prompt.toPlainText().strip()
        options = dict(title=review.title.text().strip(), local_only=review.local_only.isChecked(),
                       committed_only=review.committed_only.isChecked())
        review.sending_request()
        self.start("submit", "Submitting the reviewed request…",
                   partial(_submit, self.mission, review.settings, review.request_id, prompt, options))

    def check_status(self):
        if record := self.selected():
            self.start("status", "Checking the selected request…",
                       partial(_job_call, "status", self.mission, record["id"]))

    def cancel(self):
        record = self.selected()
        if record and _confirm(self, "Cancel pool request?",
                               f"Request {record['id']} will be cancelled if it is still active.",
                               "Cancel request"):
            self.start("cancel", "Requesting cancellation…",
                       partial(_job_call, "cancel", self.mission, record["id"]))

    def review_patch(self):
        if record := self.selected():
            self.start("patch", "Retrieving and verifying the patch…", partial(_patch, self.mission, record))

    def stop_remote(self):
        if _confirm(self, "Stop remote placements?",
                    "This clears the project's pool approval for new remote placements. "
                    "You can still check and cancel existing requests. Use the CLI to enable the pool again.",
                    "Stop remote placements"):
            self.start("disable", "Stopping remote placements…", partial(_disable, self.mission))

    @C.Slot(object, object, object)
    def completed(self, action, result, error):
        self.job = None
        message = ""
        if error is not None:
            message = workers.display_text(error, 340) or "Pool operation failed."
            if action == "submit":
                self.review.send_failed(message)
                message = f"Reload the list to check request {self.review.request_id}."
            elif action == "reload":
                self.set_policy(False, None)
        elif action == "reload":
            records, can_submit, remote_enabled, approval, problem = result
            self.records = {record["id"]: record for record in records}
            self.set_policy(can_submit, remote_enabled, approval)
            self.show_records()
            message = workers.display_text(problem, 340)
        elif action == "preview":
            self.preview_report = result
            self.show_preview()
        elif action == "prepare":
            settings, dirty = result
            self.review = TaskReview(self, settings, dirty, self.local_only.isChecked())
            self.review.setAttribute(Qt.WA_DeleteOnClose)
            self.review.send_requested.connect(self.submit)
            self.review.finished.connect(self.clear_review)
            self.review.open()
        elif action in {"submit", "status", "cancel"}:
            self.records[result["id"]] = result
            self.show_records(select=result["id"])
            if action == "submit":
                self.review.accept()
        elif action == "patch":
            review = PatchReview(self, *result)
            review.setAttribute(Qt.WA_DeleteOnClose)
            review.open()
        elif action == "disable":
            self.set_policy(False, False)
            message = "Remote placements stopped."
        self.note.setText(message)
        self.update_actions()

    def clear_review(self, _):
        self.review = None
