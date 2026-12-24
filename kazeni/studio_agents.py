"""Owner-side agent activity and exported patch review inside Studio."""
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from .agent_panel import AgentPanel, one_line, tip
from .review import ReviewPane
from .studio_chat import StudioChat
from .conversation_usage import ConversationUsage


class StudioAgents(W.QWidget):
    open_session = C.Signal(str)
    stop_agent = C.Signal(str)
    apply_requested = C.Signal(str)
    merge_requested = C.Signal(str)
    publish_requested = C.Signal(str)
    worktree_requested = C.Signal(str)
    handoff_requested = C.Signal(str)

    def __init__(self, mission, workspace_id):
        super().__init__()
        self.mission, self.workspace_id = mission, workspace_id
        self.tasks = {}
        self.key = self.patch_id = self.current = None
        layout = W.QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        split = W.QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        layout.addWidget(split)
        left = W.QWidget()
        column = W.QVBoxLayout(left)
        column.setContentsMargins(0, 0, 10, 0)
        self.search = W.QLineEdit(placeholderText="Find an agent or issue")
        self.search.setAccessibleName("Filter agent sessions")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.render)
        column.addWidget(self.search)
        self.scoped = W.QCheckBox("Current workspace only", checked=bool(workspace_id))
        self.scoped.setVisible(bool(workspace_id))
        self.scoped.toggled.connect(self.render)
        column.addWidget(self.scoped)
        self.sessions = W.QListWidget()
        self.sessions.setAccessibleName("Agent sessions")
        self.sessions.setStyleSheet("QListWidget::item {padding:10px 7px; border-bottom:1px solid #263334}")
        self.sessions.currentItemChanged.connect(self.show_task)
        column.addWidget(self.sessions, 1)
        self.memory_button = W.QPushButton("Agent memory…", clicked=self.manage_memory)
        self.memory_button.setToolTip("Manage reusable notes saved privately for this project.")
        column.addWidget(self.memory_button)
        split.addWidget(left)
        right = W.QWidget()
        body = W.QVBoxLayout(right)
        body.setContentsMargins(10, 0, 0, 0)
        header = W.QHBoxLayout()
        self.title = W.QLabel(textFormat=Qt.PlainText, wordWrap=True)
        self.title.setStyleSheet("font-weight:700; font-size:16px")
        header.addWidget(self.title, 1)
        self.open_button = W.QPushButton("Open session", clicked=lambda: self.open_session.emit(self.current))
        header.addWidget(self.open_button)
        body.addLayout(header)
        self.source = W.QLabel(textFormat=Qt.PlainText, wordWrap=True, objectName="studioMuted")
        self.source.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        self.source.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        body.addWidget(self.source)
        self.empty = W.QWidget()
        actions = W.QHBoxLayout(self.empty)
        actions.setContentsMargins(0, 10, 0, 0)
        self.start_button = W.QPushButton("New agent…", objectName="primary")
        self.forgejo_button = W.QPushButton("Browse Forgejo")
        actions.addWidget(self.start_button)
        actions.addWidget(self.forgejo_button)
        actions.addStretch()
        body.addWidget(self.empty)
        self.space = W.QWidget()
        body.addWidget(self.space, 1)
        self.views = W.QTabWidget()
        self.activity = AgentPanel()
        self.activity.stop_requested.connect(lambda: self.stop_agent.emit(self.current))
        self.review = ReviewPane()
        self.views.addTab(self.activity, "Activity")
        self.views.addTab(self.review, "Agent patch")
        self.chat = StudioChat(mission)
        self.chat.stop.connect(self.stop_agent)
        self.views.addTab(self.chat, "Conversation")
        from .studio_team import TeamChat
        self.team = TeamChat(mission)
        self.team.direct.connect(self.direct_message)
        self.views.addTab(self.team, "Team")
        self.remember = W.QPushButton("Remember…", clicked=self.capture_memory)
        self.remember.setToolTip("Review selected conversation or activity text, or the agent’s final summary.")
        self.views.setCornerWidget(self.remember, Qt.TopRightCorner)
        self.handoff_button = W.QPushButton("Hand off…")
        self.handoff_button.setToolTip("Start another agent from this patch in a fresh VM.")
        self.handoff_button.clicked.connect(lambda: self.handoff_requested.emit(self.current))
        self.handoff_button.hide()
        patch_actions = W.QHBoxLayout()
        patch_actions.setContentsMargins(0, 0, 0, 0)
        self.worktree_button = W.QPushButton("New worktree…")
        self.worktree_button.setToolTip("Review these changes on a separate local branch at the agent’s original commit.")
        self.worktree_button.clicked.connect(lambda: self.worktree_requested.emit(self.current))
        self.apply_button = W.QPushButton("Review and apply…", objectName="primary")
        self.apply_button.clicked.connect(lambda: self.apply_requested.emit(self.current))
        self.merge_button = W.QPushButton("Merge…")
        self.merge_button.setToolTip("Resolve changes against a newer local commit.")
        self.merge_button.clicked.connect(lambda: self.merge_requested.emit(self.current))
        self.publish_button = W.QPushButton("Draft pull request…")
        self.publish_button.clicked.connect(lambda: self.publish_requested.emit(self.current))
        self.patch_actions = (self.handoff_button, self.worktree_button, self.publish_button,
                              self.merge_button, self.apply_button)
        patch_actions.addStretch()
        primary = W.QHBoxLayout()
        primary.addStretch()
        for action in self.patch_actions:
            action.hide()
            (primary if action in (self.merge_button, self.apply_button) else patch_actions).addWidget(action)
        self.views.currentChanged.connect(self.show_patch)
        body.addWidget(self.views, 1)
        body.addLayout(patch_actions)
        body.addLayout(primary)
        self.usage = ConversationUsage(mission)
        body.addWidget(self.usage)
        self.views.currentChanged.connect(self.update_usage)
        split.addWidget(right)
        split.setSizes([280, 900])
        split.setStretchFactor(1, 1)
        self.show_task()

    def manage_memory(self, *, draft="", source=""):
        from .agent_memory import MemoryLibrary
        from .memory_editor import MemoryEditor
        library = MemoryLibrary(self.mission.repo, self.mission.state_dir)
        dialog = MemoryEditor(library, self, draft=draft, source=source)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def capture_memory(self):
        task = self.tasks.get(self.current)
        if not task:
            return
        reader = {self.chat: self.chat.thread, self.team: self.team.thread,
                  self.activity: self.activity.activity}.get(self.views.currentWidget())
        text = reader.textCursor().selection().toPlainText() if reader else ""
        if not text.strip():
            events = task["agent"].get("events", [])
            text = next((event["text"] for event in reversed(events) if event["kind"] == "finish"), "")
        self.manage_memory(draft=text, source=f"Studio session {task['id']}")

    def update_tasks(self, tasks, focus=None):
        self.tasks = {task["id"]: task for task in tasks if task.get("agent")}
        if focus:
            self.search.clear()
            if self.tasks.get(focus, {}).get("workspace_id") != self.workspace_id:
                self.scoped.setChecked(False)
        self.render(focus=focus)

    def render(self, *_args, focus=None):
        query = self.search.text().casefold().strip()
        rows = []
        for key, task in self.tasks.items():
            if self.scoped.isChecked() and task.get("workspace_id") != self.workspace_id:
                continue
            run = task["agent"]
            title = one_line(task.get("title") or run.get("prompt") or key, 100)
            state = (task.get("outcome") if task["state"] == "closed" else run.get("state")) or task["state"]
            reference = run.get("origin", {}).get("reference", "")
            if query not in " ".join((key, title, reference, run.get("model", ""), task.get("source_branch", ""))).casefold():
                continue
            rows.append((key, title, one_line(state), one_line(run.get("model"), 50)))
        if self.key != rows or focus:
            self.key = rows
            selected = focus or self.current
            with C.QSignalBlocker(self.sessions):
                self.sessions.clear()
                index = 0
                for i, (key, title, state, model) in enumerate(rows):
                    item = W.QListWidgetItem(f"{title}\n{state.capitalize()}  ·  {model}")
                    item.setData(Qt.UserRole, key)
                    item.setToolTip(tip(title + "\n" + key))
                    self.sessions.addItem(item)
                    if key == selected:
                        index = i
                self.sessions.setCurrentRow(index if rows else -1)
        self.show_task()

    def direct_message(self, key):
        self.update_tasks(self.tasks.values(), focus=key)
        self.views.setCurrentWidget(self.chat)
        self.chat.entry.setFocus()

    def show_task(self, *_):
        item = self.sessions.currentItem()
        key = item.data(Qt.UserRole) if item else None
        task = self.tasks.get(key)
        self.chat.set_task(task)
        conversational = bool(task and task["agent"].get("conversation"))
        team = bool(task and task["agent"].get("team_chat"))
        self.team.set_team(self.tasks.get(task.get("fleet_id")) if team else None, self.tasks)
        self.views.setTabVisible(2, conversational)
        self.views.setTabVisible(3, team)
        if key != self.current:
            self.current = key
            self.activity.set_run(None)
            self.patch_id = None
            self.review.set_patch(b"", "No patch selected")
            self.views.setCurrentIndex(3 if team else 2 if conversational else 0)
        self.update_usage()
        self.open_button.setVisible(bool(task))
        self.open_button.setEnabled(bool(task))
        self.empty.setVisible(not task)
        self.space.setVisible(not task)
        self.views.setVisible(bool(task))
        if not task:
            for action in self.patch_actions:
                action.hide()
            self.title.setText("No matching sessions" if self.tasks else "Start your first coding agent")
            self.source.setText("Change the search or workspace filter to find a session." if self.tasks else
                                "Run a task in a temporary desktop. Follow the agent here and review its patch when it finishes.")
            return
        run = task["agent"]
        self.title.setText(one_line(task.get("title") or run.get("prompt") or key, 120))
        origin = run.get("origin", {})
        parts = [task["commit"][:12], one_line(task.get("outcome") or task["state"])]
        if "worktree_result" in task:
            parts.append(one_line(task["worktree_result"] or "Preparing worktree…", 180))
        if task.get("source_branch"):
            parts.insert(0, one_line(task["source_branch"], 120))
        if task.get("repair_source"):
            source = task["repair_source"]
            parts.append("CI repair · " + one_line(source["job"], 100) + " · " + source["run_id"][:12])
            if check := task.get("repair_verification"):
                parts.append("Verification · " + one_line(check["state"]))
        if task.get("restored_from"):
            parts.append("From " + task["restored_from"][:12])
        if task.get("recovery_attempt"):
            parts.append("Restarting VM" if task["state"] == "provisioning" else "VM restart attempted")
        elif task.get("automatic_recovery"):
            parts.append("Early recovery enabled")
        if origin:
            parts.append(one_line(origin["url"], 800))
        self.source.setText("   ·   ".join(parts))
        self.activity.set_run(run)
        available = task["state"] == "closed" and task.get("outcome") == "success"
        self.views.setTabEnabled(1, available)
        self.show_patch()

    def update_usage(self, *_):
        task = self.tasks.get(self.current)
        team = self.views.currentWidget() is self.team
        records = []
        if task and task["agent"].get("conversation"):
            if team:
                key = task.get("fleet_id")
                lead = self.tasks.get(key, {})
                records = [self.tasks[k] for k in [key, *lead.get("children", [])]
                           if k in self.tasks and self.tasks[k].get("fleet_id") == key]
            else:
                records = [task]
        self.usage.update_usage(records, team=team)

    def show_patch(self, *_):
        task = self.tasks.get(self.current, {})
        eligible = (self.views.currentWidget() is self.review and task.get("mode") == "coding"
                    and task.get("state") == "closed" and task.get("outcome") == "success")
        if self.views.currentWidget() is self.review and self.current and self.current != self.patch_id:
            try:
                patch = self.mission.patch(self.current)
            except (ValueError, OSError, LookupError) as exc:
                self.review.set_patch(b"", one_line(exc))
            else:
                self.review.set_patch(patch, "This agent exported no changes.")
                self.patch_id = self.current
        visible = bool(eligible and self.current == self.patch_id and self.review.patch)
        for action in self.patch_actions:
            action.setVisible(visible)
