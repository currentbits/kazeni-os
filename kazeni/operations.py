"""Owner-side project operations and navigation."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
import time

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .agent_panel import one_line, tip
from .approvals_panel import requests
from .fleet_panel import agent_step, is_live, task_detail, task_name, task_status
from .mission_ui import Job
from .quota_dialog import describe, queue_detail, status as quota_status
from .studio_fleet import CI_LIMIT, ci_status, read_ci_runs

GROUPS = ("Needs you", "CI failures", "Waiting", "Active", "Fleet progress")
COLORS = ("#ffb17a", "#f28e86", "#d4c896", "#92d8bd", "#b8c6c3")
CI_FAILURES = ("failed", "expired", "error")
CI_WAITING = ("queued", "pending", "waiting")
ROW_LIMIT = 400


@dataclass(frozen=True)
class Operation:
    key: tuple
    group: str
    title: str
    detail: str
    action: str
    route: str
    target: str


def operations(tasks, runs, resources, queue=None):
    """Project next actions, ordered by group and source priority."""
    queue = queue or {}
    tickets = {job["task"]: job for job in queue.get("waiting", ())}
    rows = []
    fleets = defaultdict(list)
    tasks = [t for t in tasks if isinstance(t, dict) and isinstance(t.get("id"), str)]
    by_id = {t["id"]: t for t in tasks}
    pending = set()
    for (kind, task_id, _, subject), task in requests(tasks):
        action = "Package approval" if kind == "package" else "Follow-up approval"
        detail = one_line(subject, 180) if isinstance(subject, str) else ""
        pending.add(task_id)
        rows.append(Operation((kind, task_id), GROUPS[0], task_name(task),
                              " · ".join(filter(None, (action, detail))),
                              "Review approvals", "navigate", "approvals"))
    now = time.time()
    for task in tasks:
        task_id = task["id"]
        group_id = task.get("fleet_id") or task.get("parent_id") or (
            task_id if task.get("children") else None)
        if isinstance(group_id, str) and group_id:
            fleets[group_id].append(task)
        if not is_live(task):
            continue
        agent = task.get("agent") or {}
        title = task_name(task)
        if isinstance(agent, dict) and agent.get("conversation") and agent.get("state") == "question":
            rows.append(Operation(("question", task_id), GROUPS[0], title,
                                  one_line(agent.get("question") or "Waiting for your reply", 220),
                                  "Open question", "session", task_id))
            continue
        if task_id in pending:
            continue
        waiting = task.get("state") in ("queued", "suspended") or task.get("paused")
        step, limit = agent_step(task)
        ticket = tickets.get(task_id)
        detail = [task_status(task)[0], queue_detail(ticket, queue["queued"]) if ticket
                  else task_detail(task, resources, now)]
        if limit:
            detail.append(f"Step {step} of {limit}")
        rows.append(Operation(("task", task_id), GROUPS[2 if waiting else 3], title,
                              " · ".join(filter(None, detail)), "Open session", "session", task_id))
    for run in runs:
        run_id = run["id"]
        state = run.get("state")
        workflow = run.get("workflow")
        name = one_line(workflow.get("name") or "", 100) if isinstance(workflow, dict) else ""
        name = name or "CI workflow"
        jobs = {key: value for key, value in run["jobs"].items() if isinstance(value, dict)}
        failures = [(key, job) for key, job in jobs.items() if job.get("state") in CI_FAILURES]
        for key, job in failures:
            rows.append(Operation(("ci-job", run_id, key), GROUPS[1], f"{name} · {one_line(key, 100)}",
                                  one_line(job.get("error") or ci_status(job.get("state"))[0], 220),
                                  "Open CI run", "run", run_id))
        if state in CI_FAILURES and not failures:
            rows.append(Operation(("ci", run_id), GROUPS[1], name,
                                  one_line(run.get("error") or ci_status(state)[0], 220),
                                  "Open CI run", "run", run_id))
        if state in ("running", "provisioning", *CI_WAITING):
            waiting_jobs = [job for job in jobs.values() if job.get("state") in CI_WAITING]
            group = GROUPS[2] if state in CI_WAITING or (jobs and len(waiting_jobs) == len(jobs)) else GROUPS[3]
            passed = sum(job.get("state") == "success" for job in jobs.values())
            progress = f"{passed} of {len(jobs)} jobs passed"
            if waiting_jobs:
                ticket = next((tickets[job["task_id"]] for job in waiting_jobs
                               if job.get("task_id") in tickets), None)
                reason = (queue_detail(ticket, queue["queued"]) if ticket else
                          next((job["waiting"] for job in waiting_jobs if job.get("waiting")), ""))
                waiting_detail = f"{len(waiting_jobs)} of {len(jobs)} jobs waiting"
                if reason:
                    waiting_detail += f" · {one_line(reason, 120)}"
                rows.append(Operation(("ci-wait", run_id), GROUPS[2], name,
                                      waiting_detail, "Open CI run", "run", run_id))
            if group == GROUPS[3] or not waiting_jobs:
                detail = f"{ci_status(state)[0]} · {progress}"
                rows.append(Operation(("ci", run_id), group, name, detail, "Open CI run", "run", run_id))
    for group_id, members in fleets.items():
        if not any(is_live(task) for task in members):
            continue
        lead = by_id.get(group_id)
        assignments = [task for task in members if task["id"] != group_id]
        closed = sum(task.get("state") == "closed" for task in assignments)
        detail = f"{closed} of {len(assignments)} assignments finished"
        if lead:
            detail += f" · Lead {task_status(lead)[0].lower()}"
        rows.append(Operation(("fleet", group_id), GROUPS[4],
                              task_name(lead) if lead else f"Fleet {one_line(group_id, 10)}",
                              detail, "Open task graph", "navigate", "graph"))
    return sorted(rows, key=lambda row: GROUPS.index(row.group))


def label(value="", name=""):
    widget = W.QLabel(value, objectName=name)
    widget.setTextFormat(Qt.PlainText)
    return widget


class OperationsDialog(W.QDialog):
    open_session = C.Signal(str)
    open_run = C.Signal(str)
    navigate = C.Signal(str)

    def __init__(self, parent, mission):
        super().__init__(parent, objectName="operations")
        self.mission = mission
        self.setWindowTitle("Agent Operations")
        self.resize(820, 590)
        self.setStyleSheet("""
            QDialog#operations QLabel#operationsTitle {font-size:27px; font-weight:750}
            QDialog#operations QLabel#operationsMuted {color:#b4c6c3; font-size:13px}
            QDialog#operations QLabel#operationsCount {font-size:23px; font-weight:750}
            QDialog#operations QLabel#operationsCategory {color:#d6e0da; font-size:13px; font-weight:600}
            QDialog#operations QLabel#operationsItem {font-size:15px; font-weight:700}
            QDialog#operations QLabel#operationsEmptyTitle {font-size:18px; font-weight:700}
            QDialog#operations QFrame#operationsDetail,
            QDialog#operations QFrame#operationsEmpty {
                background:#151f21; border:1px solid #293638; border-radius:8px;
            }
            QDialog#operations QPushButton#operationsMetric {
                background:#182224; border:1px solid #304042; border-radius:8px;
                min-height:62px; padding:0;
            }
            QDialog#operations QPushButton#operationsMetric:hover {
                background:#243132; border-color:#4c615e;
            }
            QDialog#operations QPushButton#operationsMetric:checked {
                background:#302722; border-color:#ffb17a;
            }
            QDialog#operations QPushButton#operationsMetric:focus,
            QDialog#operations QTreeWidget:focus {border-color:#92d8bd}
            QDialog#operations QTreeWidget {
                background:#151f21; alternate-background-color:#182426;
                border:1px solid #293638; border-radius:8px; padding:2px; outline:none;
            }
            QDialog#operations QHeaderView::section {
                background:#151f21; color:#b4c6c3; padding:8px 12px; border:none;
                border-bottom:1px solid #304244; font-weight:600;
            }
            QDialog#operations QTreeWidget::item {padding:7px 12px}
            QDialog#operations QTreeWidget::item:hover {background:#203033}
            QDialog#operations QTreeWidget::item:selected {background:#29423e; color:#fff6e9}
            QDialog#operations QPushButton#primary:focus {border:1px solid #92d8bd}
        """)
        self._job = None
        self.selected_job = None
        self._runs, self._resources, self._ci_cache = [], {}, {}
        self._items = {}
        self._rows = ()
        self._rendered = None
        self._status = ""
        self._queue = {}
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)
        header = W.QHBoxLayout()
        identity = W.QVBoxLayout()
        identity.setSpacing(2)
        identity.addWidget(label("Agent Operations", "operationsTitle"))
        project_path = str(mission.repo)
        project = label(one_line(Path(project_path).name or project_path, 120), "operationsMuted")
        project.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Preferred)
        project.setToolTip(tip(project_path))
        identity.addWidget(project)
        header.addLayout(identity, 1)
        quotas = W.QPushButton("Quotas")
        quotas.clicked.connect(lambda: self._route("navigate", "quotas"))
        header.addWidget(quotas, 0, Qt.AlignVCenter)
        close = W.QPushButton("Close")
        close.clicked.connect(self.reject)
        header.addWidget(close, 0, Qt.AlignVCenter)
        layout.addLayout(header)
        metrics = W.QHBoxLayout()
        metrics.setSpacing(8)
        self.metrics = []
        self.metric_values = []
        for i, category in enumerate(GROUPS):
            metric = W.QPushButton(objectName="operationsMetric")
            metric.setAutoDefault(False)
            metric.setCheckable(True)
            metric.setMinimumWidth(104)
            metric.setCursor(Qt.PointingHandCursor)
            metric.setAccessibleDescription("Toggle the activity filter for this status")
            contents = W.QVBoxLayout(metric)
            contents.setContentsMargins(10, 7, 10, 8)
            contents.setSpacing(0)
            count = label("0", "operationsCount")
            count.setStyleSheet(f"color:{COLORS[i]}")
            category_label = label(category, "operationsCategory")
            for item in (count, category_label):
                item.setAttribute(Qt.WA_TransparentForMouseEvents)
                contents.addWidget(item)
            metric.clicked.connect(lambda checked, index=i+1: self.filter.setCurrentIndex(index if checked else 0))
            metrics.addWidget(metric, 1)
            self.metrics.append(metric)
            self.metric_values.append(count)
        layout.addLayout(metrics)
        self.summary = label(name="operationsMuted")
        self.summary.setAlignment(Qt.AlignRight)
        self.summary.setWordWrap(True)
        self.summary.setAccessibleName("Operations summary")
        self.summary.hide()
        filters = W.QHBoxLayout()
        self.filter = W.QComboBox()
        self.filter.setAccessibleName("Filter by operations status")
        self.filter.addItems(("All activity", *GROUPS))
        filters.addWidget(self.filter)
        self.search = W.QLineEdit(placeholderText="Find activity…")
        self.search.setAccessibleName("Search operations")
        self.search.setToolTip("Search operations (Ctrl+F)")
        self.search.setClearButtonEnabled(True)
        filters.addWidget(self.search, 1)
        self.clear = W.QPushButton("Clear filters")
        self.clear.clicked.connect(self._clear_filters)
        filters.addWidget(self.clear)
        layout.addLayout(filters)
        G.QShortcut(G.QKeySequence.Find, self, activated=self._focus_search)
        metadata = W.QHBoxLayout()
        self.results = label(name="operationsMuted")
        self.results.hide()
        metadata.addWidget(self.results)
        metadata.addWidget(self.summary, 1)
        self.metadata = W.QWidget()
        self.metadata.setLayout(metadata)
        metadata.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.metadata)
        self.activity = W.QStackedWidget()
        self.table = W.QTreeWidget()
        self.table.setAccessibleName("Project operations")
        self.table.setHeaderLabels(("Work item", "Status"))
        self.table.setRootIsDecorated(False)
        self.table.setUniformRowHeights(True)
        self.table.setAlternatingRowColors(True)
        self.table.setTextElideMode(Qt.ElideRight)
        self.table.header().setStretchLastSection(False)
        self.table.header().setSectionResizeMode(0, W.QHeaderView.Stretch)
        self.table.header().setSectionResizeMode(1, W.QHeaderView.Fixed)
        self.table.setColumnWidth(1, 150)
        self.activity.addWidget(self.table)
        empty = W.QFrame(objectName="operationsEmpty")
        empty_layout = W.QVBoxLayout(empty)
        empty_layout.setContentsMargins(20, 18, 20, 18)
        empty_layout.addStretch(1)
        self.empty_title = label(name="operationsEmptyTitle")
        self.empty_text = label(name="operationsMuted")
        for item in (self.empty_title, self.empty_text):
            item.setAlignment(Qt.AlignCenter)
            item.setWordWrap(True)
            empty_layout.addWidget(item)
        empty_layout.addStretch(1)
        self.activity.addWidget(empty)
        layout.addWidget(self.activity, 1)
        self.details = W.QFrame(objectName="operationsDetail")
        detail_layout = W.QHBoxLayout(self.details)
        detail_layout.setContentsMargins(12, 9, 12, 9)
        selected = W.QVBoxLayout()
        selected.setSpacing(2)
        self.selected_title = label(name="operationsItem")
        self.selected_title.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Preferred)
        selected.addWidget(self.selected_title)
        self.detail = label(name="operationsMuted")
        self.detail.setWordWrap(True)
        self.detail.setAccessibleName("Selected operation details")
        self.detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        selected.addWidget(self.detail)
        detail_layout.addLayout(selected, 1)
        self.action = W.QPushButton("Open selected item", objectName="primary")
        self.action.clicked.connect(self._activate)
        detail_layout.addWidget(self.action, 0, Qt.AlignVCenter)
        layout.addWidget(self.details)
        for button in (self.clear, self.action, quotas, close):
            button.setAutoDefault(False)
        self.filter.currentIndexChanged.connect(self._render)
        self.search.textChanged.connect(self._render)
        self.table.currentItemChanged.connect(self._selection)
        self.table.itemActivated.connect(lambda *_: self._activate())
        self._timer = C.QTimer(self, interval=1000)
        self._timer.timeout.connect(self._refresh)
        self._storage_timer = C.QTimer(self, interval=5000)
        self._storage_timer.timeout.connect(self._refresh_storage)
        self._render()
        self.search.setFocus()

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh()
        self._refresh_storage()
        self._timer.start()
        self._storage_timer.start()

    def hideEvent(self, event):
        self._timer.stop()
        self._storage_timer.stop()
        super().hideEvent(event)

    def _refresh_storage(self):
        if self._job is not None:
            return
        owner = getattr(self.mission, "_owner", None)
        directory = getattr(owner, "tasks", None)
        mission, cache = self.mission, self._ci_cache

        def read():
            runs, _ = read_ci_runs(directory / "runs", cache, CI_LIMIT) if directory is not None else ([], 0)
            return runs, mission.resources(), quota_status(mission) if directory else {}

        self._job = Job("operations", read)
        self._job.signals.done.connect(self._loaded)
        C.QThreadPool.globalInstance().start(self._job)

    @C.Slot(object, object, object)
    def _loaded(self, _key, result, error):
        self._job = None
        self._status = "Local CI or capacity refresh failed." if error else ""
        if result is not None:
            self._runs, self._resources, self._queue = result
            if self._queue:
                self._status = describe(self._queue)[0]
        if self.isVisible():
            self._refresh()

    def _refresh(self):
        tasks = getattr(self.parent(), "tasks", {})
        self._rows = tuple(operations(tasks.values(), self._runs, self._resources, self._queue))
        self._render()

    def _clear_filters(self):
        with C.QSignalBlocker(self.filter), C.QSignalBlocker(self.search):
            self.filter.setCurrentIndex(0)
            self.search.clear()
        self._render()
        self.search.setFocus()

    def _focus_search(self):
        self.search.setFocus()
        self.search.selectAll()

    def _render(self):
        group = self.filter.currentText()
        terms = self.search.text().casefold().split()
        filtered = self.filter.currentIndex() > 0 or bool(terms)
        self.clear.setEnabled(filtered)
        counts = Counter(row.group for row in self._rows)
        stats = []
        limit = self._resources.get("limit")
        if limit is not None:
            stats.append(f"{self._resources.get('active', 0)} / {limit} VM slots")
        if queued := self._resources.get("queued"):
            stats.append(f"{queued} waiting for local VMs")
        if "headroom_mib" in self._resources:
            headroom = self._resources["headroom_mib"] / 1024
            stats.append(f"{headroom:g} GiB desktop headroom")
        if hold := (self._resources.get("pressure") or {}).get("reason"):
            stats.append(hold)
        if self._status:
            stats.append(self._status)
        matches = [row for row in self._rows if (group == "All activity" or row.group == group)
                   and all(term in f"{row.title} {row.detail} {row.target}".casefold() for term in terms)]
        shown = tuple(matches[:ROW_LIMIT])
        rendered = (tuple(stats), counts, shown, len(matches), self.filter.currentIndex(), filtered)
        if rendered == self._rendered:
            return
        self._rendered = rendered
        for i, (metric, count, category) in enumerate(zip(self.metrics, self.metric_values, GROUPS)):
            count.setText(str(counts[category]))
            metric.setAccessibleName(f"{category} ({counts[category]})")
            metric.setChecked(self.filter.currentIndex() == i + 1)
        self.summary.setText("  ·  ".join(stats))
        self.summary.setVisible(bool(stats))
        if len(matches) > ROW_LIMIT:
            self.results.setText(f"Showing {ROW_LIMIT} of {len(matches)} work items")
        else:
            self.results.setText(f"{len(matches)} work item" + ("" if len(matches) == 1 else "s"))
        self.results.setVisible(bool(shown))
        self.metadata.setVisible(bool(shown or stats))
        self.activity.setCurrentIndex(0 if shown else 1)
        self.empty_title.setText("No matching activity" if filtered else "You’re all caught up")
        self.empty_text.setText("Change your search or clear the filters." if filtered else
                                "New requests, sessions and CI failures will appear here.")
        keys = {row.key for row in shown}
        current = self.table.currentItem()
        current_key = current.data(0, Qt.UserRole).key if current else None
        self.table.setUpdatesEnabled(False)
        signals = C.QSignalBlocker(self.table)
        try:
            for key in self._items.keys() - keys:
                item = self._items.pop(key)
                self.table.takeTopLevelItem(self.table.indexOfTopLevelItem(item))
            for index, row in enumerate(shown):
                item = self._items.get(row.key)
                if item is None:
                    item = W.QTreeWidgetItem()
                    self._items[row.key] = item
                    self.table.insertTopLevelItem(index, item)
                else:
                    old_index = self.table.indexOfTopLevelItem(item)
                    if old_index != index:
                        self.table.takeTopLevelItem(old_index)
                        self.table.insertTopLevelItem(index, item)
                if item.data(0, Qt.UserRole) != row:
                    item.setData(0, Qt.UserRole, row)
                    item.setText(0, row.title)
                    item.setText(1, row.group)
                    item.setForeground(1, G.QBrush(G.QColor(COLORS[GROUPS.index(row.group)])))
                    item.setToolTip(0, tip(row.detail))
            selected = self._items.get(current_key) or self.table.topLevelItem(0)
            if self.table.currentItem() is not selected:
                self.table.setCurrentItem(selected)
        finally:
            signals.unblock()
            self.table.setUpdatesEnabled(True)
        self._selection()

    def _selection(self, *_):
        item = self.table.currentItem()
        row = item.data(0, Qt.UserRole) if item else None
        self.details.setVisible(row is not None)
        self.action.setEnabled(row is not None)
        self.action.setText(row.action if row else "Open selected item")
        self.selected_title.setText(row.title if row else "")
        self.selected_title.setToolTip(tip(row.title) if row else "")
        self.detail.setText(row.detail if row else "")

    def _activate(self):
        item = self.table.currentItem()
        row = item.data(0, Qt.UserRole) if item else None
        if row:
            self.selected_job = row.key[2] if row.key[0] == "ci-job" else None
            self._route(row.route, row.target)

    def _route(self, route, target):
        self.accept()
        signals = {"session": self.open_session, "run": self.open_run, "navigate": self.navigate}
        signals[route].emit(target)
