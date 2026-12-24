"""Actionable project status for the Fleet dashboard."""
from dataclasses import dataclass
from heapq import nlargest

from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from . import agent_dispatch, remote_workflow, workers
from .fleet_panel import is_live, needs_owner
from .fleet_timeline import FILE_LIMIT, _at, _files, _read_events
from .mission_ui import button, column, label, row

STALE = {"Offline", "Refused", "Stale", "Unavailable"}
WORKFLOW_ATTENTION = {"held", "waiting", "submitting", "unknown"}
CI_ACTIVE = {"running", "starting", "queued", "pending", "provisioning"}
CI_ATTENTION = {"blocked", "failed", "expired", "unknown", "submitting"}

CONTROL_STYLE = """
QScrollArea#controlScroll, QWidget#controlContents {background:transparent; border:none}
QFrame#controlMetric, QFrame#controlSection {
    background:#182325; border:1px solid #2e3e40; border-radius:9px
}
QScrollArea#controlScroll QLabel {background:transparent}
QLabel#controlNumber {font-size:26px; font-weight:750; color:#e7f2eb}
QLabel#controlNumber[tone="attention"] {color:#ffb17a}
QLabel#controlNumber[tone="healthy"] {color:#92d8bd}
QLabel#controlCaption {font-size:12px; font-weight:650; color:#c1d0ca}
QLabel#controlTitle {font-size:16px; font-weight:700; color:#e7f2eb}
QLabel#controlMeta {color:#a7bdb5; font-size:12px}
QLabel#controlItem {color:#e7f2eb; font-size:13px; font-weight:650}
QFrame#controlSeparator {background:#2b393b}
QPushButton#controlAction {
    background:#253537; border:1px solid #3c5151; border-radius:6px;
    color:#e7f2eb; padding:5px 9px
}
QPushButton#controlAction:hover {background:#304745}
QPushButton#controlAction:focus {border:1px solid #92d8bd}
"""

LAUNCH = (
    ("New coding agent…", "agent"),
    ("Dispatch agent…", "dispatch"),
    ("Remote workflow…", "remote-workflow"),
)
MANAGE = (
    ("Set up a worker…", "worker-setup"),
    ("Shared models…", "models"),
    ("Workspace sync…", "workspace-sync"),
)


@dataclass(frozen=True)
class Entry:
    title: str
    detail: str
    action: str = ""
    target: tuple[str, str] | None = None


@dataclass(frozen=True)
class WorkflowStage:
    run_id: str
    title: str
    workflow: str
    number: int
    total: int
    worker: str
    state: str
    reason: str
    at: float


def _workflow_stages(record):
    stages = record.get("stages")
    index = record.get("current")
    if (not isinstance(stages, list) or not remote_workflow.MIN_STAGES <= len(stages) <= remote_workflow.MAX_STAGES
            or type(index) is not int or not 0 <= index < len(stages)):
        return
    stage = stages[index]
    if not isinstance(stage, dict):
        return
    state = stage.get("state")
    if not isinstance(state, str) or state not in remote_workflow.OPEN:
        return
    yield WorkflowStage(
        record["id"], workers.display_text(stage.get("title")) or f"Stage {index + 1}",
        workers.display_text(record.get("title")) or f"Workflow {record['id'][:8]}",
        index + 1, len(stages), workers.display_text(stage.get("worker")), state,
        workers.display_text(stage.get("error")),
        _at(stage.get("updated_at")) or _at(record.get("updated_at")),
    )


class SavedWorkflows:
    """Read current stages from bounded local metadata without starting a coordinator."""

    def __init__(self):
        self.cache = {}

    def read(self, task_dir):
        if task_dir is None:
            return ()
        files = _files(task_dir / "remote-workflow", remote_workflow.WORKFLOW_ID, False)
        cache = {}
        for key, path, stamp in nlargest(FILE_LIMIT, files, key=lambda item: (item[2][0], item[0])):
            previous = self.cache.get(path)
            stages = previous[1] if previous and previous[0] == stamp else _read_events(path, key, _workflow_stages)
            cache[path] = stamp, stages
        self.cache = cache
        return tuple(stage for _, stages in cache.values() for stage in stages)


def text_status(state):
    return state.replace("-", " ").capitalize()


def session_entries(tasks, records, sessions):
    attention, live = [], []
    locals_by_id = {task["id"]: task for task in tasks}
    remotes_by_id = {record["id"]: record for record in records}
    for identity, cells, _, _, _ in sessions:
        name, host, status, detail = cells
        kind, key = identity
        if kind == "local":
            task = locals_by_id[key]
            if not is_live(task):
                continue
            agent = task.get("agent")
            question = isinstance(agent, dict) and agent.get("state") == "question"
            blocked = (needs_owner(task) or question or task.get("paused")
                       or task["state"] in {"queued", "suspended"}
                       or any(task.get(field) for field in ("waiting", "queue_reason")))
            if question:
                status, detail = "Reply needed", "Agent is waiting for your reply"
            action = "Open session"
        else:
            record = remotes_by_id[key]
            state = record["state"]
            if state not in agent_dispatch.ACTIVE | {"submitting", "unknown"}:
                continue
            # The dashboard already evaluates stale dispatches, changed registrations and probe errors.
            blocked = detail or state == "queued"
            action = "Open dispatch"
        entry = Entry(name, " · ".join(filter(None, (host, status, detail))), action, identity)
        (attention if blocked else live).append(entry)
    return tuple(attention), tuple(live)


def stage_entries(stages):
    entries = []
    for stage in sorted(stages, key=lambda item: (item.state not in WORKFLOW_ATTENTION, -item.at)):
        detail = " · ".join(filter(None, (
            stage.workflow, f"Stage {stage.number} of {stage.total}", stage.worker,
            text_status(stage.state), stage.reason,
        )))
        entries.append(Entry(stage.title, detail, "Open run", ("workflow", stage.run_id)))
    return tuple(entries)


def ci_summary(events):
    # Saved activity can contain creation and closure events for the same run.
    by_run = {}
    for item in events:
        if item.category == "CI" and item.state:
            key = item.key[:-1]
            if key not in by_run or item.at >= by_run[key].at:
                by_run[key] = item
    if not by_run:
        return ()
    active = sum(item.state in CI_ACTIVE for item in by_run.values())
    attention = sum(item.state in CI_ATTENTION for item in by_run.values())
    latest = max(by_run.values(), key=lambda item: (item.at, item.key))
    return (Entry(f"{active} active · {attention} flagged in saved history",
                  f"Latest · {latest.host} · {text_status(latest.state)}"),)


def capacity_summary(checks, now):
    healthy = [check for check in checks if check and check.health(now) == "Online"]
    reported = [check.resources.get("available") for check in healthy if check.resources]
    available = [value for value in reported if type(value) is int and value >= 0]
    return len(healthy), sum(available) if available else None


class Section(W.QFrame):
    def __init__(self, title, action, callback, empty):
        super().__init__(objectName="controlSection")
        layout = column(self, 13, 7)
        self.count = label("", "controlMeta")
        layout.addLayout(row(label(title, "controlTitle"), self.count, None,
                             button(action, callback, "controlAction")))
        self.body = W.QWidget()
        self.body_layout = column(self.body, gap=0)
        layout.addWidget(self.body)
        self.empty = label(empty, "controlMeta", True)
        layout.addWidget(self.empty)
        self.entries = None
        self.present = []

    def update_entries(self, entries, activate, *, limit=4):
        if self.entries == entries:
            return
        self.entries = entries
        self.empty.setVisible(not entries)
        self.body.setVisible(bool(entries))
        overflow = len(entries) > limit
        self.count.setVisible(overflow)
        if overflow:
            self.count.setText(f"{limit} of {len(entries)}")
        # Keep widgets and keyboard focus while descriptions and counters refresh.
        for index in range(len(self.present), min(limit, len(entries))):
            container = W.QWidget()
            local = column(container, gap=5)
            rule = W.QFrame(objectName="controlSeparator")
            rule.setFixedHeight(1)
            local.addWidget(rule)
            title, detail = label("", "controlItem", True), label("", "controlMeta", True)
            texts = W.QVBoxLayout()
            texts.setContentsMargins(0, 0, 0, 5)
            texts.setSpacing(2)
            texts.addWidget(title)
            texts.addWidget(detail)
            action = button("", lambda checked=False, i=index: activate(self.entries[i].target), "controlAction")
            action.setAutoDefault(False)
            line = row()
            line.addLayout(texts, 1)
            line.addWidget(action)
            local.addLayout(line)
            self.body_layout.addWidget(container)
            self.present.append((container, title, detail, action))
        for index, (container, title, detail, action) in enumerate(self.present):
            visible = index < min(limit, len(entries))
            container.setVisible(visible)
            if visible:
                item = entries[index]
                title.setText(item.title)
                detail.setText(item.detail)
                action.setText(item.action)
                action.setAccessibleName(f"{item.action}: {item.title}")
                action.setVisible(bool(item.target))


class FleetControl(W.QScrollArea):
    command_requested = C.Signal(str)
    open_session = C.Signal(tuple)
    show_sessions = C.Signal()
    show_workers = C.Signal()

    def __init__(self):
        super().__init__(objectName="controlScroll", widgetResizable=True)
        self.setFrameShape(W.QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        content = W.QWidget(objectName="controlContents")
        self.setWidget(content)
        layout = column(content, gap=12)
        self.metrics = W.QGridLayout()
        self.metrics.setSpacing(9)
        self.cards = []
        for caption, tone in (("Sessions needing attention", "attention"), ("Live sessions", ""),
                              ("Remote workers online", "healthy"), ("Reported free VM slots", "healthy")):
            card = W.QFrame(objectName="controlMetric")
            local = column(card, 11, 3)
            number = label("—", "controlNumber")
            number.setProperty("tone", tone)
            number.setAccessibleName(caption)
            local.addWidget(number)
            local.addWidget(label(caption, "controlCaption", True))
            self.cards.append((card, number))

        layout.addLayout(self.metrics)
        self.sections = W.QGridLayout()
        self.sections.setSpacing(9)
        self.left, self.right = W.QWidget(), W.QWidget()
        left, right = column(self.left, gap=9), column(self.right, gap=9)
        self.attention = Section("Needs attention", "Operations…", self.command("operations"),
                                 "No sessions currently need attention.")
        self.live = Section("Other live sessions", "All sessions", self.show_sessions.emit,
                            "No other live sessions for this project.")
        self.stages = Section("Remote workflow stages", "Workflows…", self.command("remote-workflow"),
                              "No workflow stages in progress.")
        self.workers = Section("Worker capacity", "Worker health", self.show_workers.emit,
                               "Worker capacity has not been read yet.")
        self.ci = Section("Continuous integration", "Open CI…", self.command("ci"),
                          "No saved CI activity for this project.")
        for section in (self.attention, self.live, self.stages):
            left.addWidget(section)
        for section in (self.workers, self.ci):
            right.addWidget(section)
        for layout_, title, shortcuts in ((left, "Launch", LAUNCH), (right, "Manage", MANAGE)):
            frame = W.QFrame(objectName="controlSection")
            frame_layout = column(frame, 13, 7)
            frame_layout.addWidget(label(title, "controlTitle"))
            actions = row()
            for caption, key in shortcuts:
                actions.addWidget(button(caption, self.command(key), "controlAction"), 1)
            frame_layout.addLayout(actions)
            layout_.addWidget(frame)
            layout_.addStretch(1)
        layout.addLayout(self.sections)
        layout.addStretch(1)
        self.wide = None
        self.reflow()

    def command(self, key):
        return lambda: self.command_requested.emit(key)

    def activate(self, target):
        if target[0] == "command":
            self.command_requested.emit(target[1])
        else:
            self.open_session.emit(target)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.reflow()

    def reflow(self):
        wide = self.width() >= 880
        if wide == self.wide:
            return
        self.wide = wide
        columns = 4 if wide else 2
        for index, (card, _) in enumerate(self.cards):
            self.metrics.removeWidget(card)
            self.metrics.addWidget(card, index // columns, index % columns)
        for index in range(4):
            self.metrics.setColumnStretch(index, int(index < columns))
        self.sections.removeWidget(self.left)
        self.sections.removeWidget(self.right)
        self.sections.addWidget(self.left, 0, 0)
        if wide:
            self.sections.addWidget(self.right, 0, 1)
        else:
            self.sections.addWidget(self.right, 1, 0)
        self.sections.setColumnStretch(0, 1)
        self.sections.setColumnStretch(1, int(wide))

    def set_snapshot(self, tasks, records, sessions, stages, events, worker_rows, checks, now):
        attention, live = session_entries(tasks, records, sessions)
        healthy, _ = capacity_summary(checks[1:], now)
        _, free = capacity_summary(checks, now)
        values = (str(len(attention)), str(len(attention) + len(live)),
                  f"{healthy} / {len(checks) - 1}", str(free) if free is not None else "—")
        for (_, number), value in zip(self.cards, values):
            number.setText(value)
        self.cards[3][0].setToolTip("Includes this host and remote workers with current capacity reports.")
        self.attention.update_entries(attention, self.activate)
        self.live.update_entries(live, self.activate)
        self.stages.update_entries(stage_entries(stages), self.activate)
        self.ci.update_entries(ci_summary(events), self.activate)
        entries = []
        for _, cells, _, _, _ in worker_rows:
            name, slots, _, _, response, _, health, hardware = cells
            state = health.partition(" · ")[0]
            measurements = (slots, response, hardware) if state == "Online" else ()
            detail = " · ".join((health, *(value for value in measurements if value != "—")))
            entries.append((state not in STALE, Entry(name, detail)))
        worker_entries = tuple(entry for _, entry in sorted(entries, key=lambda item: item[0]))
        self.workers.update_entries(worker_entries, self.activate)
