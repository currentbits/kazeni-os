"""Project home for the full Mission Control Studio."""
from dataclasses import dataclass
import os
import subprocess

from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from . import ci
from .agent_panel import ElidedLabel, one_line, plain_label, tip
from .approvals_panel import requests
from .fleet_panel import package_name, task_name, task_status
from .studio_style import ACCENT, MINT, MUTED, icon

ROW_LIMIT = 4
TOOLS = (
    ("files", "Files", "Find and edit", "folder"),
    ("git", "Git", "Stage and commit", "git"),
    ("forgejo", "Forgejo", "Issues and pull requests", "forge"),
    ("terminal", "Terminal", "Guest shell", "terminal"),
    ("workflows", "Workflows", "Edit the agent graph", "workflow"),
    ("agents", "Agents", "Activity and patches", "agent"),
)


@dataclass(frozen=True)
class Row:
    key: str
    title: str
    detail: str
    glyph: str
    color: str
    action: str
    target: str


def _button(text, slot, name="", *, glyph=None, color=MINT):
    button = W.QPushButton(text, objectName=name)
    button.setCursor(Qt.PointingHandCursor)
    button.setAutoDefault(False)
    button.clicked.connect(slot)
    if glyph:
        button.setIcon(icon(glyph, color))
        button.setIconSize(C.QSize(17, 17))
    return button


def _set_text(label, text, tooltip=None):
    label.set_full(text)
    label.setAccessibleName(text)
    label.setToolTip(tip(text if tooltip is None else tooltip))


def _created(task):
    value = task.get("created_at")
    return value if isinstance(value, (int, float)) else 0


class Activity(W.QFrame):
    def __init__(self, title, action, empty, navigate, activate):
        super().__init__(objectName="homePanel")
        self.setAccessibleName(title)
        self.activate = activate
        self.rows = ()
        column = W.QVBoxLayout(self)
        column.setContentsMargins(15, 11, 15, 11)
        column.setSpacing(0)
        heading = W.QHBoxLayout()
        self.heading = plain_label(title, "homeSection")
        heading.addWidget(self.heading)
        heading.addStretch()
        heading.addWidget(_button(action, navigate, "homeLink"))
        column.addLayout(heading)
        column.addSpacing(6)
        self.empty = plain_label(empty, "homeEmpty", wrap=True)
        self.empty.setAlignment(Qt.AlignCenter)
        column.addWidget(self.empty, 1)
        self.slots = []
        for index in range(ROW_LIMIT):
            entry = W.QFrame(objectName="homeRow")
            bar = W.QHBoxLayout(entry)
            bar.setContentsMargins(0, 5, 0, 5)
            bar.setSpacing(9)
            mark = W.QLabel(objectName="homeRowIcon", alignment=Qt.AlignCenter)
            mark.setFixedSize(29, 29)
            labels = W.QVBoxLayout()
            labels.setSpacing(0)
            title_label = ElidedLabel("homeRowTitle")
            detail_label = ElidedLabel("homeDetail")
            labels.addWidget(title_label)
            labels.addWidget(detail_label)
            button = _button("", lambda checked=False, i=index: self.activate(self.rows[i]), "homeRowAction")
            bar.addWidget(mark)
            bar.addLayout(labels, 1)
            bar.addWidget(button)
            column.addWidget(entry)
            entry.hide()
            self.slots.append((entry, mark, title_label, detail_label, button))
        self.stretch = W.QWidget()
        column.addWidget(self.stretch, 1)
        self.stretch.hide()

    def update_rows(self, rows, title):
        visible = tuple(rows[:ROW_LIMIT])
        self.heading.setText(title)
        if self.rows == visible:
            return
        focus = next((row.key for row, slot in zip(self.rows, self.slots) if slot[-1].hasFocus()), None)
        self.rows = visible
        self.empty.setVisible(not visible)
        self.stretch.setVisible(bool(visible))
        for index, (entry, mark, title_label, detail_label, button) in enumerate(self.slots):
            if index >= len(visible):
                entry.hide()
                continue
            row = visible[index]
            mark.setPixmap(icon(row.glyph, row.color).pixmap(16, 16))
            _set_text(title_label, row.title)
            _set_text(detail_label, row.detail)
            button.setText(row.action)
            button.setAccessibleName(f"{row.action} · {row.title}")
            entry.show()
            if row.key == focus:
                button.setFocus()


class StudioHome(W.QScrollArea):
    navigate = C.Signal(str)
    open_session = C.Signal(str)
    reply_requested = C.Signal(str)

    def __init__(self, repo, *, planning=False, profiles=False):
        super().__init__(objectName="studioHome")
        self.repo = repo
        self.setWidgetResizable(True)
        self.setFrameShape(W.QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        surface = W.QWidget(objectName="homeSurface")
        self.setWidget(surface)
        layout = W.QVBoxLayout(surface)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(13)

        hero = W.QFrame(objectName="homeHero")
        hero_layout = W.QHBoxLayout(hero)
        hero_layout.setContentsMargins(23, 18, 19, 18)
        hero_layout.setSpacing(20)
        introduction = W.QVBoxLayout()
        introduction.setSpacing(8)
        introduction.addWidget(plain_label("Plan the next change" if planning else "Start your next task",
                                           "homeTitle", wrap=True))
        introduction.addWidget(plain_label(
            "Describe a goal and review the proposed assignments before launching a fleet." if planning else
            "Write a task, choose a model, and review the launch settings.", "homeLead", wrap=True))
        introduction.addSpacing(4)
        actions = W.QHBoxLayout()
        self.start = _button("Plan a task…" if planning else "New agent…",
                             lambda: self.navigate.emit("plan" if planning else "new"),
                             "primary", glyph="workflow" if planning else "plus", color="#271d19")
        actions.addWidget(self.start)
        if profiles:
            actions.addWidget(_button("Agent profiles…", lambda: self.navigate.emit("profiles"),
                                      "homeProfile", glyph="agent"))
        actions.addWidget(_button("Orchestration", lambda: self.navigate.emit("orchestration"),
                                  "homeProfile", glyph="orchestration"))
        actions.addStretch()
        introduction.addLayout(actions)
        hero_layout.addLayout(introduction, 3)
        hero_layout.addWidget(self._checkout(), 2)
        layout.addWidget(hero)

        tools = W.QVBoxLayout()
        tools.setSpacing(7)
        tools.addWidget(plain_label("Project tools", "homeSection"))
        grid = W.QGridLayout()
        grid.setSpacing(9)
        for index, (key, title, description, glyph) in enumerate(TOOLS):
            tile = _button("", lambda checked=False, k=key: self.navigate.emit(k), "homeTool")
            tile.setAccessibleName(title)
            tile.setAccessibleDescription(description)
            tile.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Preferred)
            row = W.QHBoxLayout(tile)
            row.setContentsMargins(10, 7, 10, 7)
            row.setSpacing(9)
            image = W.QLabel(objectName="homeRowIcon", alignment=Qt.AlignCenter)
            image.setFixedSize(31, 31)
            image.setPixmap(icon(glyph, MINT).pixmap(17, 17))
            row.addWidget(image)
            labels = W.QVBoxLayout()
            labels.setSpacing(0)
            labels.addWidget(plain_label(title, "homeRowTitle"))
            labels.addWidget(plain_label(description, "homeDetail"))
            row.addLayout(labels, 1)
            grid.addWidget(tile, index // 3, index % 3)
        tools.addLayout(grid)
        layout.addLayout(tools)

        panels = W.QHBoxLayout()
        panels.setSpacing(13)
        self.recent = Activity("Recent sessions", "Open Fleet", "Project sessions will appear here.",
                               lambda: self.navigate.emit("fleet"), lambda row: self.open_session.emit(row.target))
        self.attention = Activity("Needs attention", "Open Approvals", "You’re caught up.",
                                  lambda: self.navigate.emit("approvals"), self._respond)
        panels.addWidget(self.recent, 1)
        panels.addWidget(self.attention, 1)
        layout.addLayout(panels, 1)

    def _checkout(self):
        card = W.QFrame(objectName="homeCheckout")
        layout = W.QVBoxLayout(card)
        layout.setContentsMargins(14, 11, 14, 11)
        layout.setSpacing(4)
        heading = W.QHBoxLayout()
        mark = W.QLabel()
        mark.setPixmap(icon("git", MINT).pixmap(16, 16))
        heading.addWidget(mark)
        heading.addWidget(plain_label("Local checkout", "homeCheckoutTitle"), 1)
        heading.addWidget(_button("Changes", lambda: self.navigate.emit("changes"), "homeLink"))
        layout.addLayout(heading)
        self.branch = ElidedLabel("homeBranch")
        layout.addWidget(self.branch)
        metadata = W.QHBoxLayout()
        self.commit = ElidedLabel("homeCommit")
        self.changes = plain_label(name="homeChanges")
        metadata.addWidget(self.commit, 1)
        metadata.addWidget(self.changes)
        layout.addLayout(metadata)
        return card

    def refresh_checkout(self):
        try:
            branch = os.fsdecode(ci.git(self.repo, "symbolic-ref", "--quiet", "HEAD")).strip()
        except (OSError, subprocess.SubprocessError):
            branch = ""
        try:
            commit = ci.revision(self.repo, "HEAD")
        except (OSError, ValueError, subprocess.SubprocessError):
            commit = ""
        branch = one_line(branch.removeprefix("refs/heads/"), 255)
        if branch or commit:
            _set_text(self.branch, branch or "Detached HEAD")
            _set_text(self.commit, commit[:12] or "No commits yet", commit or None)
        else:
            _set_text(self.branch, "Git revision unavailable")
            _set_text(self.commit, "")

    def set_change_count(self, count):
        if count is None:
            summary = "Status unavailable"
        elif not count:
            summary = "Clean working tree"
        else:
            summary = f"{count:,} changed {'file' if count == 1 else 'files'}"
        self.changes.setText(summary)

    def update_tasks(self, tasks):
        tasks = [task for task in tasks if isinstance(task, dict) and isinstance(task.get("id"), str)]
        tasks.sort(key=_created, reverse=True)
        sessions = []
        for task in tasks[:ROW_LIMIT]:
            label, color = task_status(task)
            key = task["id"]
            sessions.append(Row(key, task_name(task), label, "agent" if task.get("agent") else "terminal",
                                color, "Open", key))
        approvals = []
        for (kind, key, request_id, subject), task in requests(tasks):
            title = "Start a follow-up agent" if kind == "delegation" else (
                f"Install {package_name(subject)}" if isinstance(subject, str) else "Package request")
            approvals.append(Row(f"{kind}:{key}:{request_id}", title, task_name(task),
                                 "approval", ACCENT, "Review", "approvals"))
        questions = []
        for task in tasks:
            run = task.get("agent")
            if (task.get("state") == "running" and isinstance(run, dict) and run.get("state") == "question"
                    and run.get("conversation") and run.get("reply_id")):
                key = task["id"]
                question = next((one_line(event.get("text"), 160) for event in reversed(run.get("events") or [])
                                 if isinstance(event, dict) and event.get("kind") == "question"), "")
                questions.append(Row(f"question:{key}:{run['reply_id']}", f"Question from {task_name(task)}",
                                     question or "This agent is waiting for your reply.", "agent", ACCENT,
                                     "Reply", key))
        # Show at least one of each kind when approvals and questions arrive together.
        if approvals and questions:
            featured = [approvals[0], questions[0], *approvals[1:], *questions[1:]]
        else:
            featured = approvals or questions
        self.recent.update_rows(sessions, "Recent sessions")
        self.attention.update_rows(featured, f"Needs attention · {len(featured)}" if featured else "Needs attention")

    def _respond(self, row):
        if row.target == "approvals":
            self.navigate.emit("approvals")
        else:
            self.reply_requested.emit(row.target)
