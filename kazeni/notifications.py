"""Private, in-window Kitsu notifications for Mission Control."""
from dataclasses import dataclass

from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt


OUTCOMES = {
    "success": "CI build passed",
    "failed": "CI build failed",
    "cancelled": "CI build cancelled",
}
MAX_CI_NOTICES = 5


@dataclass(frozen=True)
class Notice:
    kind: str
    target: str
    text: str


class KitsuNotifications(W.QFrame):
    ci_requested = C.Signal(str)
    task_requested = C.Signal(str)

    def __init__(self, portrait, parent=None, *, settings=None):
        super().__init__(parent, objectName="kitsuNotifications")
        self.settings = settings if settings is not None else C.QSettings("Kazeni", "Mission Control")
        self.repository = None
        self.seen_runs = None
        self.pending = {}
        self.dismissed = {}
        self.builds = []
        self.current = None
        self.setStyleSheet("""
            QFrame#kitsuNotifications {
                background: #202b2b; border: 1px solid #3c4e49; border-radius: 10px
            }
            QLabel#kitsuTitle { color: #ffae79; font-size: 13px; font-weight: 750 }
            QLabel#kitsuDetail { color: #f3efe6; font-size: 13px }
            QPushButton { padding: 3px 6px; min-height: 18px; font-size: 12px }
        """)
        card = W.QVBoxLayout(self)
        card.setContentsMargins(8, 8, 8, 8)
        card.setSpacing(6)
        top = W.QHBoxLayout()
        mascot = W.QLabel()
        mascot.setPixmap(portrait)
        top.addWidget(mascot)
        top.addWidget(W.QLabel("Kitsu", objectName="kitsuTitle"))
        top.addStretch()
        self.mute = W.QPushButton()
        self.mute.setCheckable(True)
        self.mute.setChecked(self.settings.value("kitsu/muted", False, type=bool))
        self.mute.toggled.connect(self.set_muted)
        top.addWidget(self.mute)
        card.addLayout(top)
        self.detail = W.QLabel(objectName="kitsuDetail")
        self.detail.setTextFormat(Qt.PlainText)
        self.detail.setWordWrap(True)
        card.addWidget(self.detail)
        self.actions = W.QWidget()
        actions = W.QHBoxLayout(self.actions)
        actions.setContentsMargins(0, 0, 0, 0)
        self.jump = W.QPushButton()
        self.jump.clicked.connect(self.open_current)
        self.dismiss = W.QPushButton("Dismiss")
        self.dismiss.clicked.connect(self.dismiss_current)
        actions.addWidget(self.jump)
        actions.addWidget(self.dismiss)
        card.addWidget(self.actions)
        self.render()

    def set_repository(self, repository):
        if repository == self.repository:
            return
        self.repository = repository
        self.seen_runs = None
        self.pending.clear()
        self.dismissed.clear()
        self.builds.clear()
        self.render()

    def observe_tasks(self, repository, tasks):
        if repository != self.repository:
            return
        self.pending = {
            task["id"]: (("package", task.get("request_id") or task["pending_package"])
                         if task.get("pending_package") else ("delegation", task["delegation"]["id"]))
            for task in tasks
            if task["state"] == "running" and (task.get("pending_package") or task.get("delegation"))
        }
        self.dismissed = {task: package for task, package in self.dismissed.items()
                          if self.pending.get(task) == package}
        self.render()

    def observe_runs(self, repository, runs):
        if repository != self.repository:
            return
        terminal = {run["id"]: run["state"] for run in runs if run["state"] in OUTCOMES}
        if self.seen_runs is not None and not self.mute.isChecked():
            recent = [Notice("ci", run, OUTCOMES[state]) for run, state in terminal.items()
                      if run not in self.seen_runs]
            self.builds = (recent + self.builds)[:MAX_CI_NOTICES]
        if self.seen_runs is None:
            self.seen_runs = set(terminal)
        else:
            self.seen_runs.update(terminal)
        self.render()

    def set_muted(self, muted):
        self.settings.setValue("kitsu/muted", muted)
        if muted:
            self.builds.clear()
        self.render()

    def open_current(self):
        notice = self.current
        if notice is None:
            return
        if notice.kind == "ci":
            self.dismiss_current()
            self.ci_requested.emit(notice.target)
        else:
            self.task_requested.emit(notice.target)

    def dismiss_current(self):
        notice = self.current
        if notice is None:
            return
        if notice.kind == "ci":
            self.builds.remove(notice)
        else:
            self.dismissed[notice.target] = self.pending[notice.target]
        self.render()

    def render(self):
        muted = self.mute.isChecked()
        self.mute.setText("Unmute" if muted else "Mute")
        self.mute.setAccessibleName("Unmute Kitsu notifications" if muted else "Mute Kitsu notifications")
        notices = []
        if not muted:
            notices = [
                Notice("task", task, "Package approval requested" if request[0] == "package"
                       else "Follow-up agent requested")
                for task, request in self.pending.items() if self.dismissed.get(task) != request
            ]
            notices.extend(self.builds)
        self.current = notices[0] if notices else None
        self.detail.setVisible(bool(notices))
        self.actions.setVisible(bool(notices))
        if self.current:
            more = f" · +{len(notices) - 1} more" if len(notices) > 1 else ""
            self.detail.setText(self.current.text + more)
            self.jump.setText("View CI" if self.current.kind == "ci" else "View session")
        else:
            self.detail.clear()
