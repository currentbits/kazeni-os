"""Project conversation workspace inside Studio, sharing its editor and terminal."""
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from . import studio_threads
from .agent_studio_desktop import DesktopPanel
from .agent_studio_team import TeamsPanel
from .command_session import ServiceCall, SessionPanel
from .studio import PathLabel
from .studio_api import Service
from .studio_editor import _button, _label
from .agent_panel import tip


class _Index(C.QObject):
    """Reuse Mission Control's task snapshot. Read the private library off the GUI thread."""
    ready = C.Signal(object, object)

    def __init__(self, mission, tasks):
        super().__init__()
        self.mission, self.tasks = mission, tasks

    def read(self):
        try:
            rows = studio_threads.list_threads(self.mission, self.tasks, include_archived=True)
        except (ValueError, OSError) as exc:
            self.ready.emit(None, str(exc))
        else:
            self.ready.emit(rows, None)


class AgentStudio(W.QWidget):
    selected = C.Signal(str)

    def __init__(self, studio):
        super().__init__(studio)
        self.studio = studio
        self.service = Service(studio.mission, allow_private=True, allow_write=True)
        self.current = self.detail = self.signature = self.index_job = None
        self.closed = self.again = False
        self.read_token = None
        self.tasks, self.rows, self.jobs = {}, {}, {}
        self.pool = C.QThreadPool.globalInstance()
        layout = W.QHBoxLayout(self)
        layout.setContentsMargins(0, 9, 0, 0)
        self.split = split = W.QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(8)
        layout.addWidget(split)
        self.rail = rail = W.QFrame(objectName="studioExplorer")
        rail.setMinimumWidth(178)
        side = W.QVBoxLayout(rail)
        side.setContentsMargins(9, 12, 9, 10)
        side.addWidget(_label("Conversations", "studioHeading"))
        self.search = W.QLineEdit(placeholderText="Find a thread…", maxLength=studio_threads.QUERY_LIMIT)
        self.search.setAccessibleName("Search conversations")
        self.search.textChanged.connect(self.render_list)
        side.addWidget(self.search)
        self.archived = W.QCheckBox("Archived only")
        self.archived.setStyleSheet("""
            QCheckBox::indicator {width:13px; height:13px; border:1px solid #536a6a; border-radius:4px;
                                  background:#131a1c}
            QCheckBox::indicator:checked {background:#92d8bd; border:2px solid #324a46}
        """)
        self.archived.toggled.connect(self.render_list)
        side.addWidget(self.archived)
        self.list = W.QListWidget(objectName="threadList")
        self.list.setAccessibleName("Project conversations")
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setStyleSheet("""
            QListWidget#threadList { background:transparent; border:none; outline:none }
            QListWidget#threadList::item { padding:9px 5px; border-radius:6px; color:#b8caca }
            QListWidget#threadList::item:selected { background:#29433f; color:#ade8d3 }
            QListWidget#threadList::item:hover:!selected { background:#202e30 }
        """)
        self.list.currentItemChanged.connect(self.select)
        side.addWidget(self.list, 1)
        self.empty = _label("Loading…", "studioMuted", wrap=True)
        side.addWidget(self.empty)
        self.guests = W.QComboBox(accessibleName="Other coding desktops")
        self.guests.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.guests.activated.connect(lambda i: self.open_session(self.guests.itemData(i)))
        side.addWidget(self.guests)
        self.files = _button("Project files", studio._focus_filter, tip="Ctrl+P · Open a file", glyph="folder")
        self.terminal = _button("Terminal", studio.open_terminal_tab,
                                tip="Open Studio’s shared terminal · Ctrl+Alt+A to return", glyph="terminal")
        side.addWidget(self.files)
        side.addWidget(self.terminal)
        split.addWidget(rail)

        center = W.QWidget()
        body = W.QVBoxLayout(center)
        body.setContentsMargins(0, 0, 0, 0)
        self.title = PathLabel("Agent Studio", "studioHeading")
        body.addWidget(self.title)
        actions = W.QHBoxLayout()
        actions.setSpacing(5)
        self.pin = _button("Pin", lambda: self.change(pinned=not self.detail["pinned"]))
        self.rename = _button("Rename", self.rename_thread)
        self.archive = _button("Archive", lambda: self.change(archived=not self.detail["archived"]))
        self.save = _button("Save draft", self.save_draft, tip="Save locally · saving empty text clears the draft")
        for button in (self.pin, self.rename, self.archive, self.save):
            actions.addWidget(button)
        body.addLayout(actions)
        self.note = _label("", "studioMuted", wrap=True)
        body.addWidget(self.note)
        self.chat = SessionPanel(self, library=True)
        self.chat.reply_queued.connect(self.sent)
        self.reload = _button("Reload saved version", self.reload_saved)
        self.reload.hide()
        body.addWidget(self.reload)
        body.addWidget(self.chat, 1)
        split.addWidget(center)

        self.tools = W.QTabWidget()
        self.desktop = DesktopPanel(self, self.service)
        self.teams = TeamsPanel(self, self.service)
        self.teams.open_session.connect(self.open_session)
        self.teams.new_team.connect(lambda: studio.parent().create(team=True, workspace_id=studio.workspace_id))
        self.tools.addTab(self.desktop, "Desktop")
        self.tools.addTab(self.teams, "Teams")
        split.addWidget(self.tools)
        split.setSizes([225, 490, 455])
        split.setStretchFactor(1, 1)
        split.setStretchFactor(2, 1)
        self.controls()
        self.message("Start a new agent or select a conversation.")

    def message(self, text):
        self.note.setText(text)
        self.note.setVisible(bool(text))

    def set_tasks(self, tasks):
        if self.closed:
            return
        self.tasks = {task["id"]: task for task in tasks}
        self.teams.set_tasks(tasks)
        signature = [(t["id"], t.get("title"), t.get("state"), (t.get("agent") or {}).get("state"),
                      (t.get("agent") or {}).get("conversation")) for t in tasks]
        if signature != self.signature:
            self.signature = signature
            self.guests.clear()
            for task in tasks:
                if (task.get("mode") == "coding" and task.get("state") != "closed"
                        and not (task.get("agent") or {}).get("conversation")):
                    self.guests.addItem("Desktop · " + task["id"][:10], task["id"])
            self.guests.setVisible(bool(self.guests.count()))
            self.refresh_index()

    def refresh_index(self):
        if self.index_job:
            self.again = True
            return
        self.index_job = _Index(self.studio.mission, list(self.tasks.values()))
        self.index_job.ready.connect(self.indexed, Qt.QueuedConnection)
        self.pool.start(self.index_job.read)

    @C.Slot(object, object)
    def indexed(self, rows, error):
        self.index_job = None
        if self.closed:
            return
        if self.again:
            self.again = False
            self.refresh_index()
            return
        if error:
            self.message(error)
            self.empty.setText("Library unavailable")
            return
        self.rows = {row["id"]: row for row in rows}
        self.render_list()
        if self.current and self.current not in self.tasks:
            self.open_session(None)
        if self.current in self.rows and self.rows[self.current]["archived"] and not self.detail:
            self.archived.setChecked(True)
        if not self.current and self.list.count():
            self.list.setCurrentRow(0)
        elif self.current in self.rows and not self.detail and not self.busy("thread"):
            self.load_detail()
        elif self.detail and self.current in self.rows and self.rows[self.current]["stamp"] != self.detail["stamp"]:
            self.message("The saved version changed in another window.")
            self.reload.show()

    def render_list(self):
        query = self.search.text().strip().casefold()
        with C.QSignalBlocker(self.list):
            self.list.clear()
            for row in self.rows.values():
                if row["archived"] != self.archived.isChecked():
                    continue
                if not any(query in row[k].casefold() for k in ("title", "model", "id", "state", "agent_state")):
                    continue
                title = ("★  " if row["pinned"] else "") + row["title"]
                state = row["agent_state"] or row["state"]
                caption = "  ·  ".join(filter(None, (state.capitalize(), "Draft" if row["has_draft"] else "", row["model"])))
                item = W.QListWidgetItem(title + "\n" + caption)
                item.setData(Qt.UserRole, row["id"])
                item.setToolTip(tip(f"{title} · {row['id']}"))
                self.list.addItem(item)
                if row["id"] == self.current:
                    self.list.setCurrentItem(item)
        self.empty.setText("No matches" if self.rows else "No conversations yet")
        self.empty.setVisible(not self.list.count())

    def select(self, item, previous):
        if item:
            self.open_session(item.data(Qt.UserRole), from_list=True)

    def show_teams(self):
        self.tools.setCurrentWidget(self.teams)

    def open_session(self, key, *, from_list=False):
        if key and key not in self.tasks:
            return
        self.current, self.detail = key, None
        self.read_token = None
        self.reload.hide()
        self.controls()
        self.chat.clear()
        self.desktop.set_session(key)
        self.tools.setCurrentWidget(self.desktop)
        self.title.setText("Agent Studio" if not key else f"Session  ·  {key[:10]}")
        self.message("")
        if key in self.rows:
            with C.QSignalBlocker(self.archived):
                self.archived.setChecked(self.rows[key]["archived"])
            self.load_detail()
        elif key:
            self.message("This session has no conversation yet.")
        if not from_list:
            self.render_list()

    def reload_saved(self):
        if not self.detail:
            return
        key = self.current
        if self.chat.entry.toPlainText() != self.detail["draft"]:
            choice = W.QMessageBox.question(self, "Reload saved version",
                "Discard the text in the editor and load the saved draft?",
                W.QMessageBox.Yes | W.QMessageBox.Cancel, W.QMessageBox.Cancel)
            if choice != W.QMessageBox.Yes or self.current != key:
                return
        self.chat.entry.clear()
        self.open_session(key)

    def load_detail(self):
        self.read_token = self.request("thread", session=self.current)

    def busy(self, name):
        return any(job.name == name and job.arguments["session"] == self.current for job in self.jobs.values())

    def request(self, name, **args):
        token = object()
        job = ServiceCall(token, self.service, name, args)
        self.jobs[token] = job
        job.signals.done.connect(self.completed, Qt.QueuedConnection)
        self.controls()
        self.pool.start(job)
        return token

    @C.Slot(object, object, object)
    def completed(self, token, result, error):
        job = self.jobs.pop(token)
        if self.closed:
            return
        self.controls()
        if job.name == "update_thread":
            self.refresh_index()
        if job.name == "thread" and token is not self.read_token:
            return
        if job.arguments["session"] != self.current:
            return
        if error:
            self.message(str(error))
            self.reload.setVisible(isinstance(error, studio_threads.ThreadConflict))
            return
        self.detail = result
        self.title.setText(result["title"])
        self.controls()
        if job.name == "thread":
            self.selected.emit(self.current)
            self.chat.set_session(self.service, self.current)
            self.reload.hide()
            if not self.chat.entry.toPlainText():
                self.chat.entry.setPlainText(result["draft"])
            if self.chat.entry.toPlainText() != result["draft"]:
                self.message("Unsaved text restored. Reload to review the saved version.")
                self.reload.show()
            else:
                self.message("Saved draft restored" if result["draft"] else "")
        else:
            if "draft" in job.arguments:
                self.reload.hide()
            self.message("Draft saved locally" if job.arguments.get("draft") else "Changes saved")
            if "archived" in job.arguments:
                self.archived.setChecked(result["archived"])

    def controls(self):
        enabled = self.detail is not None and not self.busy("update_thread")
        for button in (self.pin, self.rename, self.archive, self.save):
            button.setEnabled(enabled)
        self.pin.setText("Unpin" if self.detail and self.detail["pinned"] else "Pin")
        self.archive.setText("Restore" if self.detail and self.detail["archived"] else "Archive")

    def change(self, **fields):
        self.request("update_thread", session=self.current, stamp=self.detail["stamp"], **fields)

    def rename_thread(self):
        key = self.current
        title, ok = W.QInputDialog.getText(self, "Rename conversation", "Title", text=self.detail["title"])
        if ok and self.current == key and self.detail:
            self.change(title=title)

    def save_draft(self):
        self.change(draft=self.chat.entry.toPlainText())

    def sent(self, key, text):
        if self.current == key and self.detail and self.detail["draft"] == text:
            self.change(draft="")

    def shutdown(self):
        self.closed = True
        self.chat.shutdown()
        self.desktop.shutdown()
        self.teams.shutdown()
