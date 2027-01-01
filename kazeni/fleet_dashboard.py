"""Project-level status for local sessions, remote agents and registered workers."""
from copy import copy
from datetime import datetime
from html import escape
import time
from threading import Event

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from . import agent_dispatch as agents, gpu, worker_health as health, workers
from .fleet_control import CONTROL_STYLE, FleetControl, SavedWorkflows
from .fleet_panel import Line, task_detail, task_name, task_status
from .fleet_timeline import CATEGORIES, SavedActivity, chronology
from .fleet_topology import LOCAL_HOST, FleetTopology, Host, Session, recent_handoffs
from .mission_ui import Job, button, column, label, row
from .studio_style import MINT, MUTED, ACCENT

RED = "#f4a19a"
STYLE = """
QLabel#fleetProject {color:#92d8bd; font-size:13px; font-weight:650}
QFrame#fleetRule {background:#2b393b}
QFrame#timelineDetails {background:#192527; border:1px solid #2b393b; border-radius:8px}
QLabel#timelineAction {color:#ebf3ee; font-size:14px; font-weight:700}
QTabWidget#fleetViews::pane {border:none; padding-top:8px}
QTreeWidget {background:#141e20; border:1px solid #2b393b; border-radius:8px;
    alternate-background-color:#172224; outline:none; selection-background-color:#2d4541}
QTreeWidget:focus {border-color:#6e9a8b}
QTreeWidget::item {padding:5px; border-bottom:1px solid #253234}
QTreeWidget::item:selected {background:#2d4541; color:#fff9ed}
QHeaderView::section {background:#1b282a; color:#c0cfcb; border:none;
    border-bottom:1px solid #334446; padding:7px; font-size:12px; font-weight:700}
QCheckBox:focus {border-color:#92d8bd}
QScrollBar:horizontal {height:8px; background:#141e20}
QScrollBar::handle:horizontal {background:#394848; border-radius:4px; min-width:32px}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {background:transparent}
"""


def table(name, headings, stretch):
    view = W.QTreeWidget(rootIsDecorated=False, alternatingRowColors=True, uniformRowHeights=True)
    view.setAccessibleName(name)
    view.setHeaderLabels(headings)
    view.setSelectionMode(W.QAbstractItemView.SingleSelection)
    view.header().setStretchLastSection(False)
    view.header().setSectionResizeMode(W.QHeaderView.ResizeToContents)
    for index in stretch:
        view.header().setSectionResizeMode(index, W.QHeaderView.Stretch)
    return view


def fill(view, rows):
    """Retain the selected row and scroll position across refreshes."""
    if getattr(view, "_rows", None) == rows:
        return
    view._rows = rows
    previous = view.currentItem()
    key = previous.data(0, Qt.UserRole) if previous else None
    scroll = view.verticalScrollBar().value()
    with C.QSignalBlocker(view):
        view.clear()
        for identity, cells, state_col, color, tooltip in rows:
            item = W.QTreeWidgetItem(cells)
            item.setData(0, Qt.UserRole, identity)
            item.setForeground(state_col, G.QColor(color))
            for col, value in enumerate(cells):
                detail = tooltip if col == 0 else value
                if detail:
                    item.setToolTip(col, f"<qt>{escape(detail)}</qt>")
            view.addTopLevelItem(item)
            if identity == key:
                view.setCurrentItem(item)
        view.verticalScrollBar().setValue(scroll)


def gpu_label(value):
    hardware = gpu.parse(value)
    if hardware is None:
        return "—"
    count = hardware["count"]
    if count == 0:
        return "No supported GPU"
    devices = f"{count} {'GPU' if count == 1 else 'GPUs'}"
    vram = hardware["vram_mib"]
    if vram is not None:
        size = f"{vram / 1024:.1f} GiB" if vram >= 1024 else f"{vram} MiB"
        return f"{devices} · {size} VRAM"
    return devices


def worker_row(name, key, check, now, address=""):
    state = check.health(now) if check else "Unchecked"
    resources = check.resources if check and check.resources else {}
    available = resources.get("available")
    slots = f"{available} free" if available is not None else "—"
    if "active" in resources and "limit" in resources:
        occupied = f"{resources['active']}/{resources['limit']} used"
        slots = f"{slots} · {occupied}" if available is not None else occupied
    cpus = f"{resources['reserved_cpus']}/{resources['cpus']}" if "cpus" in resources else "—"
    memory = f"{resources['available_mib'] / 1024:.1f} GiB" if "available_mib" in resources else "—"
    latency = f"{check.latency * 1000:.0f} ms" if check and check.latency is not None else "—"
    checked = datetime.fromtimestamp(check.checked_at).strftime("%H:%M:%S") if check else "—"
    issue = check.issue if check else ""
    if state == "Stale":
        issue = "Capacity was last reported over a minute ago"
    elif state == "Online" and available == 0:
        issue = workers.display_text(resources.get("reason")) or "No additional VM capacity"
    color = {"Online": MINT, "Stale": ACCENT, "Offline": RED, "Refused": RED,
             "Unavailable": RED}.get(state, MUTED)
    hardware = gpu_label(resources.get("gpu"))
    free = gpu.parse(resources.get("gpu_free"))
    if free is not None and hardware not in ("—", "No supported GPU"):
        hardware += f" · {free['count']} free"
    values = [name, slots, cpus, memory, latency, checked, f"{state} · {issue}" if issue else state, hardware]
    meta = f"{name} · {address}" if address else name
    return key, values, 6, color, meta


def topology_host(worker, kind):
    key, values, _, color, info = worker
    name, slots, cpus, ram, response, _, health, gpu = values
    state, _, issue = health.partition(" · ")
    status = f"{state} · {response}" if response != "—" else state
    capacity = " · ".join(f"{label} {value}" for label, value in (("CPU", cpus), ("RAM", ram)) if value != "—")
    metrics = tuple(value for value in (slots, capacity, gpu) if value and value != "—")
    _, _, address = info.partition(" · ")
    return Host(key, name, kind, status, color, metrics, " · ".join(filter(None, (address, issue))))


class TimelinePage(W.QWidget):
    open_session = C.Signal(tuple)

    def __init__(self):
        super().__init__()
        self.events = ()
        self.visible_events = {}
        self.loaded = False
        layout = column(self, gap=8)
        self.search = W.QLineEdit(placeholderText="Search activity…", clearButtonEnabled=True)
        self.search.setAccessibleName("Search project activity")
        self.category = W.QComboBox()
        self.category.setAccessibleName("Activity type")
        self.category.addItems(("All activity types", *CATEGORIES))
        self.period = W.QComboBox()
        self.period.setAccessibleName("Activity time range")
        for name, age in (("Any time", None), ("Past 24 hours", 86400), ("Past 7 days", 604800)):
            self.period.addItem(name, age)
        filters = row(self.search, self.category, self.period)
        filters.setStretch(0, 1)
        layout.addLayout(filters)

        self.events_view = table("Project activity timeline", ["Time", "Activity", "Type", "Host", "Saved state"], (1,))
        self.events_view.header().setSectionResizeMode(3, W.QHeaderView.Interactive)
        self.events_view.setColumnWidth(3, 120)
        self.events_view.currentItemChanged.connect(self.update_details)
        self.events_view.itemActivated.connect(self.open_selected)
        self.empty = label("Reading local activity…", "muted", True)
        self.empty.setAlignment(Qt.AlignCenter)
        self.body = W.QStackedWidget()
        self.body.addWidget(self.events_view)
        self.body.addWidget(self.empty)
        self.body.setCurrentWidget(self.empty)
        layout.addWidget(self.body, 1)

        self.summary = label("", "muted")
        layout.addWidget(self.summary)
        self.details = W.QFrame(objectName="timelineDetails")
        detail_layout = column(self.details, 12, 4)
        self.action = label("", "timelineAction")
        self.metadata = label("", "muted", True)
        self.metadata.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.context = label("", wrap=True)
        self.context.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.open_button = button("Open session", self.open_selected)
        self.source_button = button("Open source", self.open_source)
        detail_layout.addLayout(row(self.action, None, self.source_button, self.open_button))
        detail_layout.addWidget(self.metadata)
        detail_layout.addWidget(self.context)
        layout.addWidget(self.details)
        self.details.hide()

        self.search.textChanged.connect(self.render)
        self.category.currentIndexChanged.connect(self.render)
        self.period.currentIndexChanged.connect(self.render)

    def set_events(self, events):
        self.events = events
        self.loaded = True
        self.render()

    def render(self, *_):
        words = self.search.text().casefold().split()
        category = self.category.currentText() if self.category.currentIndex() else ""
        interval = self.period.currentData()
        cutoff = time.time() - interval if interval else 0
        self.visible_events = {event.key: event for event in self.events
                               if event.at >= cutoff and (not category or event.category == category)
                               and all(word in event.search_text for word in words)}
        rows = []
        for event in self.visible_events.values():
            saved = event.state.replace("-", " ").capitalize()
            color = (MINT if event.state in {"success", "finished", "running"} else
                     RED if event.state in {"failed", "expired", "refused"} else MUTED)
            cells = [datetime.fromtimestamp(event.at).strftime("%b %d · %H:%M:%S"),
                     event.action, event.category, event.host, saved or "—"]
            rows.append((event.key, cells, 4, color, cells[0]))
        fill(self.events_view, rows)
        self.body.setCurrentWidget(self.events_view if rows else self.empty)
        self.summary.setVisible(bool(self.events))
        self.summary.setText(f"{len(rows)} of {len(self.events)} recent events")
        if self.loaded:
            self.empty.setText("No activity matches these filters." if self.events else "No saved project activity yet.")
        self.update_details()

    def selected(self):
        item = self.events_view.currentItem()
        return self.visible_events.get(item.data(0, Qt.UserRole)) if item is not None else None

    def update_details(self, *_):
        event = self.selected()
        self.details.setVisible(event is not None)
        if event is None:
            return
        self.action.setText(event.action)
        timestamp = datetime.fromtimestamp(event.at).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
        metadata = [timestamp, event.category, event.host]
        if event.state:
            metadata.append("Saved state " + event.state.replace("-", " "))
        self.metadata.setText(" · ".join(metadata))
        self.context.setText(event.detail)
        self.open_button.setVisible(event.subject is not None)
        if event.subject:
            self.open_button.setText("Open dispatch" if event.subject[0] == "remote" else "Open session")
        self.source_button.setVisible(event.source is not None)

    def open_selected(self, *_):
        event = self.selected()
        if event and event.subject:
            self.open_session.emit(event.subject)

    def open_source(self):
        event = self.selected()
        if event and event.source:
            self.open_session.emit(event.source)


class FleetDashboard(W.QDialog):
    open_local = C.Signal(str)
    open_remote = C.Signal(str)
    open_workflow = C.Signal(str)
    compose = C.Signal()
    command_requested = C.Signal(str)

    def __init__(self, parent, mission):
        super().__init__(parent)
        self.mission = mission
        # Mission Control owns its own mutable task history caches.
        self.reader = copy(mission)
        self.reader._history, self.reader._closed = {}, {}
        self.job = self.stop = None
        self.tasks, self.records, self.targets = [], [], {}
        self.handoffs = ()
        self.saved_activity, self.saved_events = SavedActivity(), ()
        self.saved_workflows, self.workflow_stages = SavedWorkflows(), ()
        self.checks, self.dispatch_errors = {}, {}
        self.authorized = set()
        self.pending_refresh = False
        self.local_check = None
        self.local_errors = ""
        self.registry_error = ""
        self.setWindowTitle("Fleet dashboard")
        self.resize(1100, 675)
        self.setMinimumSize(720, 550)
        self.setStyleSheet(STYLE + CONTROL_STYLE)

        layout = column(self, 22, 12)
        title = label("Fleet dashboard", "heading")
        project = Line("fleetProject")
        project.show_text(mission.repo.name)
        project.setToolTip(str(mission.repo))
        project.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.compute_pool = button("Compute pool…", self.open_compute_pool)
        self.remote = button("Remote fleets…", self.open_composer, "primary")
        header = row(title, project, self.compute_pool, self.remote)
        header.setStretch(1, 1)
        layout.addLayout(header)
        rule = W.QFrame(objectName="fleetRule")
        rule.setFixedHeight(1)
        layout.addWidget(rule)

        self.views = W.QTabWidget(objectName="fleetViews")
        self.control = FleetControl()
        self.control.open_session.connect(self.open_identity)
        self.control.command_requested.connect(self.open_control_command)
        self.views.addTab(self.control, "Control")
        self.topology = FleetTopology()
        self.topology.open_session.connect(self.open_identity)
        self.views.addTab(self.topology, "Topology")
        sessions_page = W.QWidget()
        sessions_layout = column(sessions_page, gap=7)
        self.sessions = table("Project sessions", ["Assignment", "Host", "Status", "Details"], (0, 3))
        self.sessions.currentItemChanged.connect(self.update_open)
        self.sessions.itemActivated.connect(self.open_session)
        self.open_button = button("Open session", self.open_session)
        self.open_button.setEnabled(False)
        self.session_count = label("Loading…", "muted")
        sessions_layout.addLayout(row(self.session_count, None, self.open_button))
        sessions_layout.addWidget(self.sessions, 1)
        self.views.addTab(sessions_page, "Sessions")

        self.timeline = TimelinePage()
        self.timeline.open_session.connect(self.open_identity)
        self.views.addTab(self.timeline, "Timeline")

        self.workers = table("Worker health", ["Host", "VM slots", "CPU reserved", "Free RAM",
                                              "Response", "Last check", "Health", "GPU"], (6,))
        header = self.workers.headerItem()
        header.setToolTip(2, "CPU threads reserved by Kazeni out of the scheduler's budget")
        header.setToolTip(3, "Memory available to the scheduler")
        header.setToolTip(4, "Time to complete an authenticated status request")
        header.setToolTip(7, "Detected GPU count and the largest reported memory of a single GPU")
        self.views.addTab(self.workers, "Worker health")
        self.control.show_workers.connect(lambda: self.views.setCurrentWidget(self.workers))
        self.control.show_sessions.connect(lambda: self.views.setCurrentWidget(sessions_page))
        layout.addWidget(self.views, 1)

        self.monitor = W.QCheckBox("Auto-refresh while open")
        self.monitor.setToolTip("Check registered workers and known active dispatches every 20 seconds")
        self.monitor.toggled.connect(self.toggle_monitor)
        self.refresh_button = button("Refresh now", lambda: self.refresh(network=True, renew=True))
        self.note = label("Reading local fleet records…", "muted", True)
        close = button("Close", self.reject)
        footer = row(self.note, self.monitor, self.refresh_button, close)
        footer.setStretch(0, 1)
        layout.addLayout(footer)
        for control in self.findChildren(W.QPushButton):
            control.setAutoDefault(False)
        self.setTabOrder(self.monitor, self.refresh_button)
        self.setTabOrder(self.refresh_button, close)
        self.views.tabBar().setFocus()

        self.timer = C.QTimer(self, interval=health.INTERVAL_MS, singleShot=True)
        self.timer.timeout.connect(lambda: self.refresh(network=True))
        self.age_timer = C.QTimer(self, interval=2000)
        self.age_timer.timeout.connect(self.refresh_local)
        G.QShortcut(G.QKeySequence.Refresh, self, activated=self.refresh_button.click)

    def showEvent(self, event):
        super().showEvent(event)
        self.age_timer.start()
        self.refresh(network=False)

    def hideEvent(self, event):
        self.timer.stop()
        self.age_timer.stop()
        if self.stop is not None:
            self.stop.set()
        self.pending_refresh = False
        self.monitor.setChecked(False)
        super().hideEvent(event)

    def toggle_monitor(self, enabled):
        if enabled:
            self.refresh(network=True, renew=True)
        else:
            self.timer.stop()
            self.pending_refresh = False
            if self.job is not None and self.automatic:
                self.stop.set()
        self.update_note()

    def refresh(self, *, network, renew=False):
        if not self.isVisible():
            return
        if renew:
            self.load_targets()
            self.authorized = {workers.target_key(target) for target in self.targets.values()}
        if self.job is not None:
            if network:
                self.pending_refresh = True
                self.refresh_button.setDisabled(True)
            return
        if network:
            self.timer.stop()
            self.refresh_button.setDisabled(True)
        self.stop = Event()
        self.automatic = network and self.monitor.isChecked()
        self.network = network
        self.start(self.snapshot, self.snapshot_ready)
        self.update_note()

    def refresh_local(self):
        if self.job is None:
            self.refresh(network=False)
        else:
            self.age_checks()

    def start(self, work, done):
        self.job = Job(None, work)
        self.job.signals.done.connect(done)
        C.QThreadPool.globalInstance().start(self.job)

    def snapshot(self):
        errors = []
        values = []
        for source in (self.reader.tasks, lambda: agents.records(self.reader), self.reader.resources):
            try:
                values.append(source())
            except (OSError, ValueError, KeyError) as exc:
                errors.append(workers.display_text(str(exc)) or "Local records unavailable")
                values.append(None)
        owner = getattr(self.reader, "_owner", None)
        directory = getattr(owner, "tasks", None)
        saved = self.saved_activity.read(directory)
        stages = self.saved_workflows.read(directory)
        tasks, records, _ = values
        events = chronology(tasks if tasks is not None else self.tasks,
                            records if records is not None else self.records, saved)
        return values, errors, saved, events, stages

    @C.Slot(object, object, object)
    def snapshot_ready(self, _, result, error):
        if self.stop.is_set() or not self.isVisible():
            self.finish()
            return
        if error is None:
            (tasks, records, resources), errors, saved, events, self.workflow_stages = result
            self.update_activity(tasks=tasks, records=records)
            self.saved_events = saved
            self.timeline.set_events(events)
            self.local_check = (health.Check("Online", time.time(), resources) if resources is not None else
                                health.Check("Unavailable", time.time(), issue="Local capacity unavailable"))
            self.local_errors = " · ".join(errors)
        else:
            self.local_errors = workers.display_text(error)
        self.age_checks()
        targets = {name: target for name, target in self.targets.items()
                   if workers.target_key(target) in self.authorized}
        if self.network and targets:
            mission, tasks, records = self.mission, self.tasks, self.records
            stop, saved = self.stop, self.saved_events

            def check():
                results = health.poll(mission, targets, records, stop)
                latest = agents.records(mission)
                return results, latest, chronology(tasks, latest, saved)

            self.start(check, self.remote_ready)
        else:
            self.finish()

    @C.Slot(object, object, object)
    def remote_ready(self, _, result, error):
        if not self.stop.is_set() and self.isVisible():
            self.load_targets()
            targets = {workers.target_key(row) for row in self.targets.values()}
            if error is None:
                results, records, events = result
                self.update_activity(records=records)
                self.timeline.set_events(events)
                for key, check, issues in results:
                    if key in targets and key in self.authorized:
                        self.checks[key] = check
                        self.dispatch_errors[key] = issues
            else:
                self.local_errors = workers.display_text(error)
            self.render()
        self.finish()

    def update_activity(self, *, tasks=None, records=None):
        tasks = self.tasks if tasks is None else tasks
        records = self.records if records is None else records
        if (tasks, records) != (self.tasks, self.records):
            self.tasks, self.records = tasks, records
            self.handoffs = recent_handoffs(tasks, records)

    def finish(self):
        self.job = self.stop = None
        self.refresh_button.setEnabled(True)
        if self.pending_refresh and self.isVisible():
            self.pending_refresh = False
            self.refresh(network=True)
            return
        if self.isVisible() and self.monitor.isChecked() and not self.timer.isActive():
            self.timer.start()
        self.update_note()

    def load_targets(self):
        try:
            self.targets = health.registrations(self.mission)
            self.registry_error = ""
        except (OSError, ValueError, KeyError):
            self.targets = {}
            self.registry_error = "Worker registrations unavailable."
        allowed = {workers.target_key(row) for row in self.targets.values()}
        self.authorized.intersection_update(allowed)
        self.checks = {key: value for key, value in self.checks.items() if key in allowed}
        self.dispatch_errors = {key: value for key, value in self.dispatch_errors.items() if key in allowed}

    def age_checks(self):
        self.load_targets()
        self.render()

    def render(self):
        now = time.time()
        local = worker_row("This host", LOCAL_HOST, self.local_check, now)
        rows = [local]
        checks = [self.local_check]
        hosts = {LOCAL_HOST: topology_host(local, "Local host")}
        for name, target in self.targets.items():
            key = workers.target_key(target)
            check = self.checks.get(key)
            checks.append(check)
            worker = worker_row(name, key, check, now, target["address"])
            rows.append(worker)
            hosts[key] = topology_host(worker, "Registered worker")
        fill(self.workers, rows)
        sessions = []
        nodes = []
        for task in self.tasks:
            state, color = task_status(task)
            details = task_detail(task, self.local_check.resources or {}, now) if self.local_check else ""
            identity = ("local", task["id"])
            title = task_name(task)
            sessions.append((identity, [title, "This host", state, details], 2, color, title))
            nodes.append(Session(identity, LOCAL_HOST, title, state, color, details, task["state"] == "closed"))
        for record in self.records:
            name = record["worker"]
            state = record["state"]
            title = workers.display_text(record.get("title")) or "Remote coding agent"
            target = self.targets.get(name)
            detail = workers.display_text(record.get("error") or record.get("patch_error"))
            color = RED if state in ("failed", "refused") else MINT if state in ("running", "finished") else MUTED
            matches = health.matches(record, target)
            if state in ("submitting", "unknown"):
                detail, color = "Delivery uncertain · open dispatch to reconcile", ACCENT
            elif not matches:
                detail, color = self.registry_error or "Worker registration removed or changed", ACCENT
            elif state in agents.ACTIVE:
                key = workers.target_key(target)
                check = self.checks.get(key)
                issue = self.dispatch_errors.get(key, {}).get(record["id"])
                if issue:
                    detail, color = issue, ACCENT
                elif check and check.health(now) != "Online":
                    detail, color = "Latest worker check: " + check.health(now).lower(), ACCENT
                elif now - (record.get("checked_at") or 0) >= health.STALE_AFTER:
                    detail, color = "Dispatch status needs a refresh", ACCENT
            identity = ("remote", record["id"])
            status = state.replace("-", " ").capitalize()
            sessions.append((identity, [title, name, status, detail],
                             2, color, f"{title} · {record['id']}"))
            if matches:
                host = workers.target_key(target)
            else:
                host = ("saved", name, tuple(record.get("endpoint") or ()), record.get("fingerprint"))
                if host not in hosts:
                    hosts[host] = Host(host, name, "Previous registration", "Registration unavailable", ACCENT,
                                       detail=self.registry_error or "This endpoint or certificate is no longer registered.")
            nodes.append(Session(identity, host, title, status, color, detail, state in agents.DONE))
        fill(self.sessions, sessions)
        self.control.set_snapshot(self.tasks, self.records, sessions, self.workflow_stages,
                                  self.saved_events, rows, checks, now)
        self.topology.set_snapshot(hosts.values(), nodes, self.handoffs)
        count = len(sessions)
        self.session_count.setText(f"{count} {'session' if count == 1 else 'sessions'}" if count else "No sessions")
        self.update_open()
        self.update_note()

    def update_note(self):
        errors = " ".join(filter(None, (self.registry_error, self.local_errors)))
        if errors:
            message = errors
        elif self.job is not None and self.network:
            message = "Checking fleet status…"
        elif self.job is not None and self.local_check is None:
            message = "Reading local fleet records…"
        elif not self.targets:
            message = "Register a remote worker in Workers to see its health here."
        elif self.monitor.isChecked() and any(
                workers.target_key(target) not in self.authorized for target in self.targets.values()):
            message = "Select Refresh now to include new or changed workers in auto-refresh."
        elif self.monitor.isChecked():
            message = "Auto-refresh checks registered workers every 20 seconds while open."
        else:
            message = "Remote checks are paused. Refresh now to check once."
        self.note.setText(message)

    def update_open(self):
        item = self.sessions.currentItem()
        identity = item.data(0, Qt.UserRole) if item else None
        self.open_button.setEnabled(bool(identity))
        self.open_button.setText("Open dispatch" if identity and identity[0] == "remote" else "Open session")

    def open_session(self, *_):
        item = self.sessions.currentItem()
        if item is not None:
            self.open_identity(item.data(0, Qt.UserRole))

    def open_identity(self, identity):
        kind, key = identity
        self.accept()
        {"local": self.open_local, "remote": self.open_remote, "workflow": self.open_workflow}[kind].emit(key)

    def open_composer(self):
        self.accept()
        self.compose.emit()

    def open_compute_pool(self):
        from .pool_panel import ComputePoolDialog

        dialog = ComputePoolDialog(self, self.reader)
        dialog.exec()
        dialog.deleteLater()

    def open_control_command(self, command):
        self.accept()
        self.command_requested.emit(command)
