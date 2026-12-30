"""Guided navigation and project activity from Mission Control's task snapshots."""

from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from .approvals_panel import Button, requests
from .command_centre import TileGrid
from .fleet_panel import Line, is_live, sync, task_name, task_status
from .kitsu_chat import plain


CHOICES = (
    ("setup", "Built-in coding agent",
     "Use a local model or a hosted API. The provider can see code and command output.",
     "Review the task and its limits. Commands run in a temporary VM on a copy of your commit.",
     "Open setup guide"),
    ("t3", "T3 Code",
     "Choose your model in T3 Code on this computer.",
     "Connect one VM through Settings → Tools. Kazeni commands run there. T3 Code keeps its own host tools.",
     "Open T3 Code setup"),
    ("solenta", "Solenta",
     "Choose your model in Solenta on this computer.",
     "Connect one VM through Settings → Skills & MCP. Kazeni commands run there. Solenta keeps its own host tools.",
     "Open Solenta setup"),
    ("codex", "Codex",
     "Launch the Codex CLI in a terminal and sign in there.",
     "Add the VM’s MCP tables to your user configuration. Review Codex’s own host permissions.",
     "Open Codex setup"),
    ("claude", "Claude Code",
     "Launch Claude Code in a terminal and sign in there.",
     "Start a session with the exported MCP file. Claude Code keeps its own host tools.",
     "Open Claude Code setup"),
    ("manual", "Another MCP client",
     "Create a VM and add its server command and arguments to your client.",
     "Kazeni runs commands in this VM until the session ends. Review your client’s host tools separately.",
     "New MCP session"),
)

STYLE = """
QWidget#agentsHub, QWidget#agentsContent {background:#131a1c}
QScrollArea#agentsScroll {border:0}
QFrame#agentsCard, QFrame#agentsActivity {
    background:#192325; border:1px solid #334143; border-radius:12px;
}
QLabel#agentsHeading {color:#f7f2e7; font-size:26px; font-weight:750}
QLabel#agentsSection {color:#f7f2e7; font-size:18px; font-weight:700}
QLabel#agentsTitle {color:#f7f2e7; font-size:15px; font-weight:700}
QLabel#agentsMuted {color:#b4c6c3}
QLabel#agentsSummary {color:#92d8bd; font-weight:700}
QPushButton#agentsButton, QPushButton#agentsPrimary {
    background:#233033; color:#f7f2e7; border:2px solid #46595b;
    border-radius:8px; padding:6px 10px; min-height:20px; font-weight:650;
}
QPushButton#agentsPrimary {background:#ffbf96; color:#261b15; border-color:#ffbf96}
QPushButton#agentsButton:hover {background:#304044}
QPushButton#agentsPrimary:hover {background:#ffd0b6}
QPushButton#agentsButton:focus, QPushButton#agentsPrimary:focus {border-color:#fff6e8}
"""


class ChoiceGrid(TileGrid):
    def columns_for(self, width):
        return 2 if width >= 640 else 1


def card(name):
    frame = W.QFrame(objectName=name)
    layout = W.QVBoxLayout(frame)
    layout.setContentsMargins(14, 12, 14, 12)
    layout.setSpacing(8)
    return frame, layout


class ActivityRow(W.QWidget):
    def __init__(self, scroll, activate):
        super().__init__()
        layout = W.QHBoxLayout(self)
        layout.setContentsMargins(0, 3, 0, 3)
        labels = W.QVBoxLayout()
        labels.setSpacing(2)
        self.title = Line("agentsTitle")
        self.state = Line("agentsMuted")
        labels.addWidget(self.title)
        labels.addWidget(self.state)
        layout.addLayout(labels, 1)
        self.button = Button("Open session", "agentsButton", scroll)
        self.button.clicked.connect(activate)
        layout.addWidget(self.button, 0, Qt.AlignVCenter)

    def set_task(self, task):
        title = task_name(task)
        state, _ = task_status(task)
        self.title.show_text(title)
        self.state.show_text(state)
        self.button.setAccessibleName(f"Open session: {title} ({state})")


class AgentsHub(W.QWidget):
    """Project navigation. The owner window supplies activity and handles all routes."""

    command = C.Signal(str)
    open_task = C.Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent, objectName="agentsHub")
        self.setStyleSheet(STYLE)
        self._rows = {}
        self._task_ids = ()

        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = W.QScrollArea(objectName="agentsScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        outer.addWidget(self.scroll)
        content = W.QWidget(objectName="agentsContent")
        body = W.QVBoxLayout(content)
        body.setContentsMargins(16, 16, 16, 20)
        body.setSpacing(12)
        self.scroll.setWidget(content)

        body.addWidget(plain("Agents", "agentsHeading"))
        body.addWidget(self._activity())
        body.addWidget(plain("Set up an agent", "agentsSection", True))
        body.addWidget(ChoiceGrid([self._choice(*choice) for choice in CHOICES]))
        body.addWidget(plain("Models and resources", "agentsSection", True))
        body.addWidget(TileGrid([self._route(title, route) for title, route in (
            ("Local models", "local-models"), ("Shared models", "models"), ("Usage", "usage"), ("Quotas", "quotas"),
            ("Connect", "connect"), ("Workers", "workers"),
        )]))
        body.addStretch()
        self.set_tasks([])

    def _route(self, title, route, primary=False):
        button = Button(title, "agentsPrimary" if primary else "agentsButton", self.scroll)
        button.clicked.connect(lambda: self.command.emit(route))
        return button

    def _activity(self):
        frame, layout = card("agentsActivity")
        layout.addWidget(plain("Project activity", "agentsSection", True))
        self._summary = plain("", "agentsSummary", True)
        layout.addWidget(self._summary)
        layout.addWidget(TileGrid([self._route("Review approvals", "approvals"),
                                   self._route("Open conversations", "command")]))
        self._activity_rows = W.QVBoxLayout()
        self._activity_rows.setSpacing(4)
        layout.addLayout(self._activity_rows)
        return frame

    def _choice(self, route, title, model, tools, action):
        frame, layout = card("agentsCard")
        layout.addWidget(plain(title, "agentsTitle", True))
        layout.addWidget(plain(model, "agentsMuted", True))
        layout.addWidget(plain(tools, "agentsMuted", True))
        layout.addStretch()
        layout.addWidget(self._route(action, route, route == "setup"), 0, Qt.AlignLeft)
        return frame

    def set_tasks(self, tasks):
        live = {task["id"]: task for task in tasks or []
                if isinstance(task, dict) and isinstance(task.get("id"), str) and is_live(task)}
        queued = sum(task["state"] == "queued" for task in live.values())
        pending = len(requests(live.values()))
        self._summary.setText("Activity unavailable. Retrying…" if tasks is None else
                              f"{len(live) - queued} active · {queued} queued · {pending} awaiting approval")
        task_ids = tuple(live)
        if task_ids != self._task_ids:
            self._task_ids = task_ids
            while self._activity_rows.count():
                self._activity_rows.takeAt(0)
            for task_id in self._rows.keys() - live.keys():
                self._rows[task_id].hide()
            for row in sync(self._rows, task_ids, self._make_row):
                self._activity_rows.addWidget(row)
        for task_id, task in live.items():
            self._rows[task_id].set_task(task)

    def _make_row(self, task_id):
        return ActivityRow(self.scroll, lambda: self.open_task.emit(task_id))
