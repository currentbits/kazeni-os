"""Local CI overview for the Agent Command Centre."""

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .ci import step_result
from .ci_job_container import describe

_FINAL = {"success", "failed", "expired", "skipped", "cancelled", "error"}


def _state(value):
    return str(value or "Unknown").replace("_", " ").capitalize()


def _label(text=""):
    label = W.QLabel(text)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    return label


def _item(text, key, state):
    item = W.QListWidgetItem(text)
    item.setData(Qt.UserRole, key)
    if state in {"failed", "expired", "error", "running", "queued"}:
        item.setForeground(G.QColor("#ffb17a"))
    elif state == "success":
        item.setForeground(G.QColor("#92d8bd"))
    return item


class _Result(C.QObject):
    ready = C.Signal(int, object, str)


class _ReadRun(C.QRunnable):
    def __init__(self, service, generation, run_id):
        super().__init__()
        self.service = service
        self.generation = generation
        self.run_id = run_id
        self.result = _Result()

    def run(self):
        try:
            row, _ = self.service.call("ci_status", {"run_id": self.run_id})
        except Exception as exc:
            self.result.ready.emit(self.generation, None, str(exc) or type(exc).__name__)
        else:
            self.result.ready.emit(self.generation, row, "")


class CiPanel(W.QWidget):
    open_ci = C.Signal(str)

    def __init__(self, parent, service):
        super().__init__(parent)
        self.service = service
        self._closed = False
        self._generation = 0
        self._read = None
        self._pending = False
        self._rows = {}
        self._run_id = None
        self._detail = None

        layout = W.QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        sidebar = W.QVBoxLayout()
        heading = _label("Recent runs")
        heading.setObjectName("workerHeading")
        sidebar.addWidget(heading)
        self.runs = W.QListWidget(objectName="commandList", horizontalScrollBarPolicy=Qt.ScrollBarAlwaysOff)
        self.runs.setAccessibleName("Recent CI runs")
        sidebar.addWidget(self.runs)
        layout.addLayout(sidebar, 1)
        body = W.QVBoxLayout()
        header = W.QHBoxLayout()
        self.title = _label()
        self.title.setObjectName("workerHeading")
        self.open_button = W.QPushButton("Open in Mission")
        self.open_button.clicked.connect(self._open_selected)
        header.addWidget(self.title, 1)
        header.addWidget(self.open_button)
        body.addLayout(header)
        self.summary = _label()
        self.notice = _label()
        self.notice.setStyleSheet("color: #ffb17a;")
        body.addWidget(self.summary)
        body.addWidget(self.notice)
        self.jobs = W.QListWidget(objectName="commandList", horizontalScrollBarPolicy=Qt.ScrollBarAlwaysOff)
        self.jobs.setAccessibleName("Jobs in selected CI run")
        body.addWidget(self.jobs, 2)
        self.job_details = W.QPlainTextEdit(objectName="code", readOnly=True)
        self.job_details.setAccessibleName("Selected CI job details")
        body.addWidget(self.job_details, 3)
        body.addStretch(0)
        layout.addLayout(body, 3)
        self.runs.currentItemChanged.connect(self._select_run)
        self.jobs.currentItemChanged.connect(self._show_job)
        self._show_summary()

    def set_runs(self, rows):
        if self._closed:
            return
        previous = self._rows.get(self._run_id)
        new_rows = {row["id"]: dict(row) for row in rows}
        if list(new_rows.items()) != list(self._rows.items()):
            self._rows = new_rows
            with C.QSignalBlocker(self.runs):
                self.runs.clear()
                selected = None
                for run_id, row in self._rows.items():
                    state = row.get("state")
                    item = _item(f"{row.get('workflow') or 'CI run'}\n"
                                 f"{_state(state)} · {row.get('commit', '')[:12]}", run_id, state)
                    self.runs.addItem(item)
                    if run_id == self._run_id:
                        selected = item
                self.runs.setCurrentItem(selected or self.runs.item(0))
        item = self.runs.currentItem()
        run_id = item.data(Qt.UserRole) if item else None
        if run_id != self._run_id:
            self._select_run(item)
            return
        self._show_summary()
        if run_id and (previous != self._rows[run_id] or self._detail is None
                       or self._detail.get("state") not in _FINAL):
            if previous != self._rows[run_id]:
                self._generation += 1
            if self._read is None or self._read.generation != self._generation:
                self._request_run()

    def _select_run(self, item, *_):
        self._generation += 1
        self._run_id = item.data(Qt.UserRole) if item else None
        self._detail = None
        self._pending = False
        self.jobs.clear()
        self.job_details.clear()
        self.notice.clear()
        self._show_summary()
        if self._run_id and not self._closed:
            self.notice.setText("Loading jobs…")
            self._request_run()

    def _show_summary(self):
        row = self._rows.get(self._run_id)
        self.title.setText(str(row.get("workflow") or "CI run") if row else "No CI runs yet")
        self.summary.setText(
            f"{_state(row.get('state'))} · Revision {row.get('commit', '')}" if row else
            "Run a workflow for this project in Mission Control. Its jobs and results will appear here."
        )
        self.open_button.setVisible(bool(row))
        self.summary.setObjectName("muted")
        self.jobs.setVisible(bool(row))
        self.job_details.setVisible(bool(row))

    def _request_run(self):
        if self._read is not None:
            self._pending = True
            return
        self._read = _ReadRun(self.service, self._generation, self._run_id)
        self._read.result.ready.connect(self._receive_run, Qt.QueuedConnection)
        C.QThreadPool.globalInstance().start(self._read)

    @C.Slot(int, object, str)
    def _receive_run(self, generation, row, error):
        self._read = None
        if self._closed:
            return
        if generation == self._generation:
            if row is not None:
                previous_jobs = self._detail.get("jobs") if self._detail else None
                self._detail = row
                jobs = row.get("jobs") or {}
                if jobs != previous_jobs:
                    self._update_jobs(jobs)
            else:
                self._detail = None
                self._update_jobs({})
            self.notice.setText(f"Couldn’t load jobs: {error}" if error else
                                str(row.get("error") or ("No jobs recorded." if not row.get("jobs") else "")))
        if self._pending and self._run_id:
            self._pending = False
            self._request_run()

    def _update_jobs(self, jobs):
        current = self.jobs.currentItem()
        key = current.data(Qt.UserRole) if current else None
        with C.QSignalBlocker(self.jobs):
            self.jobs.clear()
            selected = None
            for name, job in jobs.items():
                state = job.get("state")
                item = _item(f"{name} · {_state(state)}", name, state)
                self.jobs.addItem(item)
                if name == key:
                    selected = item
            self.jobs.setCurrentItem(selected or self.jobs.item(0))
        self._show_job(self.jobs.currentItem())

    def _show_job(self, item, *_):
        if item is None or self._detail is None:
            self.job_details.clear()
            return
        name = item.data(Qt.UserRole)
        job = self._detail["jobs"][name]
        lines = [f"{name} · {_state(job.get('state'))}"]
        for field, label in (("error", "Error"), ("waiting", "Waiting"), ("runner", "Runner"),
                             ("task_id", "Task")):
            if job.get(field):
                lines.append(f"{label}: {job[field]}")
        if job.get("container"):
            lines.append(describe(job["container"]))
        if job.get("services"):
            lines.extend(("", "Services"))
            lines.extend(f"  {service['name']} · {service['image']} · {service['state']}" for service in job["services"])
        if job.get("steps"):
            lines.extend(("", "Steps"))
            for step in job["steps"]:
                result = step_result(step).replace("exit pending", "pending")
                lines.append(f"  {step.get('name', 'Step')} · {result}")
                if step.get("error"):
                    lines.append(f"    {step['error']}")
        details = "\n".join(lines)
        if details != self.job_details.toPlainText():
            scroll = self.job_details.verticalScrollBar()
            position = scroll.value()
            self.job_details.setPlainText(details)
            scroll.setValue(position)

    def _open_selected(self):
        if self._run_id and not self._closed:
            self.open_ci.emit(self._run_id)

    def shutdown(self):
        self._closed = True
        self._generation += 1
        self._pending = False
        self.open_button.setEnabled(False)
