"""Mission Control's owner-local workspace browser and notes editor."""
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from . import workspaces
from .agent_panel import one_line, tip
from .approvals_panel import Button, Scroll
from .fleet_panel import Line, task_name, task_status, text_label

STYLE = """
QWidget#workspacesPanel, QWidget#workspacesContent {background:#131a1c}
QScrollArea#workspacesScroll {background:transparent; border:none}
QFrame#workspaceCard {background:#1b2527; border:1px solid #2e3b3e; border-radius:12px}
QLabel#workspaceHeading {font-size:23px; font-weight:750}
QLabel#workspaceName {font-size:21px; font-weight:750}
QLabel#workspaceSection {font-size:15px; font-weight:750}
QLabel#workspaceMuted {font-size:13px; color:#a7b6b5}
QLabel#workspaceNotice {font-size:13px; color:#ffb586}
QListWidget#workspaceList, QListWidget#workspaceSessions, QPlainTextEdit#workspaceNotes {
  color:#f7f2e7; background:#131b1c; border:1px solid #334043; border-radius:8px;
  selection-background-color:#29423d; selection-color:#f7f2e7}
QListWidget#workspaceList:focus, QListWidget#workspaceSessions:focus,
QPlainTextEdit#workspaceNotes:focus {border-color:#ffb17a}
QListWidget#workspaceList::item {border-radius:5px; padding:7px 9px}
QListWidget#workspaceList::item:hover {background:#263437}
QListWidget#workspaceList::item:selected {background:#29423d; color:#b9eed8}
QPlainTextEdit#workspaceNotes {padding:8px}
QPushButton#workspacePrimary {background:#ffb17a; color:#271d19; border-color:#ffb17a; font-weight:750}
QPushButton#workspacePrimary:hover {background:#ffbf96; border-color:#ffbf96}
QPushButton#workspacePrimary:focus {border-color:#f7f2e7}
QPushButton#workspacePrimary:disabled {background:#1b2325; color:#849191; border-color:#293437}
QPushButton#workspaceDelete {color:#f3a29b}
"""

ID_ROLE = Qt.UserRole
STATUS_ROLE = Qt.UserRole + 1
COLOR_ROLE = Qt.UserRole + 2


class SessionDelegate(W.QStyledItemDelegate):
    def sizeHint(self, option, index):
        return C.QSize(100, 54)

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(G.QPainter.Antialiasing)
        rect = option.rect.adjusted(4, 2, -4, -2)
        if option.state & (W.QStyle.State_Selected | W.QStyle.State_MouseOver):
            painter.setBrush(G.QColor("#29423d" if option.state & W.QStyle.State_Selected else "#243234"))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(rect, 7, 7)
        font = painter.font()
        for offset, size, value, color in (
            (20, 14, index.data(Qt.DisplayRole), "#f7f2e7"),
            (39, 12, index.data(STATUS_ROLE), index.data(COLOR_ROLE)),
        ):
            font.setPixelSize(size)
            font.setBold(size == 14)
            painter.setFont(font)
            painter.setPen(G.QColor(color))
            line = painter.fontMetrics().elidedText(value, Qt.ElideRight, max(0, rect.width() - 20))
            painter.drawText(rect.left() + 10, rect.top() + offset, line)
        painter.restore()


class WorkspacesPanel(W.QWidget):
    open_task = C.Signal(str)
    new_agent = C.Signal(str)
    new_fleet = C.Signal(str)
    new_workflow = C.Signal(str)
    sync_requested = C.Signal()

    def __init__(self, parent=None):
        super().__init__(parent, objectName="workspacesPanel")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setStyleSheet(STYLE)
        self.setMinimumWidth(300)
        self.mission = None
        self.records, self.drafts, self.missing = {}, {}, set()
        self.tasks, self.session_rows = (), None
        self.selected_id = None
        self.selected_session = None

        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = Scroll(self._reflow)
        self.scroll.setObjectName("workspacesScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setFocusPolicy(Qt.NoFocus)
        content = W.QWidget(objectName="workspacesContent")
        content.setAttribute(Qt.WA_StyledBackground)
        layout = W.QVBoxLayout(content)
        layout.setContentsMargins(24, 22, 24, 24)
        layout.setSpacing(14)

        header = W.QHBoxLayout()
        heading = W.QVBoxLayout()
        heading.setSpacing(3)
        heading.addWidget(text_label("Agent workspaces", "workspaceHeading", True))
        self.project = Line("workspaceMuted")
        heading.addWidget(self.project)
        header.addLayout(heading, 1)
        self.create_button = self._button("New workspace", self._create, "workspacePrimary")
        header.addWidget(self.create_button, 0, Qt.AlignTop)
        layout.addLayout(header)

        self.notice = text_label("", "workspaceNotice", True)
        self.notice.hide()
        layout.addWidget(self.notice)

        self.columns = W.QBoxLayout(W.QBoxLayout.LeftToRight)
        self.columns.setSpacing(14)
        self.sidebar, sidebar = self._card()
        sidebar.addWidget(text_label("Workspaces", "workspaceSection"))
        self.workspace_list = self._list("workspaceList", "Workspaces in this project", 124)
        self.workspace_list.currentItemChanged.connect(self._selection_changed)
        self.workspace_list.itemClicked.connect(self._activate)
        self.workspace_list.itemActivated.connect(self._activate)
        sidebar.addWidget(self.workspace_list)
        sidebar.addWidget(self._button("Reload workspaces", self.reload))
        sidebar.addWidget(self._button("Sync workspaces…", lambda: self.sync_requested.emit()))
        self.columns.addWidget(self.sidebar, 1, Qt.AlignTop)

        self.main = W.QWidget()
        detail = W.QVBoxLayout(self.main)
        detail.setContentsMargins(0, 0, 0, 0)
        detail.setSpacing(14)
        self.empty, empty = self._card()
        self.empty_text = text_label("", "workspaceMuted", True)
        empty.addWidget(self.empty_text)
        detail.addWidget(self.empty)

        self.workspace, workspace = self._card()
        self.workspace_header = W.QBoxLayout(W.QBoxLayout.LeftToRight)
        self.workspace_title = Line("workspaceName")
        self.workspace_header.addWidget(self.workspace_title, 1)
        self.rename_button = self._button("Rename", self._rename)
        self.rename_button.setAccessibleName("Rename workspace")
        self.delete_button = self._button("Delete", self._delete, "workspaceDelete")
        self.delete_button.setAccessibleName("Delete workspace")
        workspace_actions = W.QHBoxLayout()
        workspace_actions.addWidget(self.rename_button)
        workspace_actions.addWidget(self.delete_button)
        self.workspace_header.addLayout(workspace_actions)
        workspace.addLayout(self.workspace_header)
        self.launches = W.QBoxLayout(W.QBoxLayout.LeftToRight)
        self.agent_button = self._button("New agent", lambda: self._launch(self.new_agent))
        self.fleet_button = self._button("New fleet", lambda: self._launch(self.new_fleet))
        self.workflow_button = self._button("New workflow", lambda: self._launch(self.new_workflow))
        for button in (self.agent_button, self.fleet_button, self.workflow_button):
            self.launches.addWidget(button, 1)
        workspace.addLayout(self.launches)
        detail.addWidget(self.workspace)

        self.memory_card, memory = self._card()
        memory_header = W.QHBoxLayout()
        memory_header.addWidget(text_label("Project memory", "workspaceSection"), 1)
        self.size = text_label("", "workspaceMuted")
        memory_header.addWidget(self.size)
        memory.addLayout(memory_header)
        explanation = ("Saved on this host. You can choose to include these notes when launching an agent, "
                       "fleet or workflow. Keep credentials out of these notes.")
        memory.addWidget(text_label(explanation, "workspaceMuted", True))
        self.notes = W.QPlainTextEdit(objectName="workspaceNotes")
        self.notes.setMinimumHeight(140)
        self.notes.setMaximumHeight(210)
        self.notes.setTabChangesFocus(True)
        self.notes.setAccessibleName("Project memory notes")
        self.notes.setAccessibleDescription(explanation)
        self.notes.setPlaceholderText("Add project conventions, decisions or context for future sessions.")
        self.notes.textChanged.connect(self._notes_changed)
        self.notes.installEventFilter(self)
        memory.addWidget(self.notes)
        self.edit_notice = text_label("", "workspaceNotice", True)
        memory.addWidget(self.edit_notice)
        actions = W.QHBoxLayout()
        self.save_button = self._button("Save notes", self._save_memory, "workspacePrimary")
        self.discard_button = self._button("Discard edits", self._discard)
        actions.addWidget(self.save_button)
        actions.addWidget(self.discard_button)
        actions.addStretch(1)
        memory.addLayout(actions)
        detail.addWidget(self.memory_card)

        self.sessions_card, sessions = self._card()
        sessions_header = W.QHBoxLayout()
        sessions_header.addWidget(text_label("Sessions", "workspaceSection"), 1)
        self.session_count = text_label("", "workspaceMuted")
        sessions_header.addWidget(self.session_count)
        self.open_button = self._button("Open session", lambda: self._open(self.session_list.currentItem()))
        sessions_header.addWidget(self.open_button)
        sessions.addLayout(sessions_header)
        self.session_empty = text_label("New sessions in this workspace will appear here.", "workspaceMuted", True)
        sessions.addWidget(self.session_empty)
        self.session_list = self._list("workspaceSessions", "Sessions in this workspace", 166)
        self.session_list.setItemDelegate(SessionDelegate(self.session_list))
        self.session_list.itemActivated.connect(self._open)
        self.session_list.currentItemChanged.connect(self._session_selection_changed)
        sessions.addWidget(self.session_list)
        self.setTabOrder(self.session_list, self.open_button)
        detail.addWidget(self.sessions_card)
        self.columns.addWidget(self.main, 3)
        layout.addLayout(self.columns)
        layout.addStretch(1)
        self.scroll.setWidget(content)
        outer.addWidget(self.scroll)
        self.set_mission(None)

    def _card(self):
        frame = W.QFrame(objectName="workspaceCard")
        frame.setAttribute(Qt.WA_StyledBackground)
        layout = W.QVBoxLayout(frame)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)
        return frame, layout

    def _list(self, name, accessible_name, height):
        widget = W.QListWidget(objectName=name)
        widget.setAccessibleName(accessible_name)
        widget.setFixedHeight(height)
        widget.setMinimumWidth(0)
        widget.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        widget.setTextElideMode(Qt.ElideRight)
        widget.setUniformItemSizes(True)
        widget.setMouseTracking(True)
        widget.installEventFilter(self)
        return widget

    def _button(self, name, slot, object_name=""):
        button = Button(name, object_name, self.scroll)
        button.clicked.connect(slot)
        return button

    def _reflow(self, width):
        wide = width >= 660
        self.columns.setDirection(W.QBoxLayout.LeftToRight if wide else W.QBoxLayout.TopToBottom)
        self.sidebar.setMaximumWidth(228 if wide else 16777215)
        compact = width < 460
        direction = W.QBoxLayout.TopToBottom if compact else W.QBoxLayout.LeftToRight
        self.workspace_header.setDirection(direction)
        self.launches.setDirection(direction)

    def eventFilter(self, watched, event):
        if event.type() == C.QEvent.FocusIn:
            self.scroll.ensureWidgetVisible(watched, 12, 12)
        return super().eventFilter(watched, event)

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_tasks()

    def set_mission(self, mission):
        """Switch projects and clear the previous project's session and editor state."""
        self.mission = mission
        self.records, self.drafts, self.missing = {}, {}, set()
        self.selected_id = None
        self.selected_session = None
        self.tasks = ()
        with C.QSignalBlocker(self.notes):
            self.notes.setPlainText("")
        project = one_line(mission.repo.name) if mission else ""
        self.project.show_text(project)
        self.project.setToolTip(tip(str(mission.repo)) if mission else "")
        self.project.setVisible(mission is not None)
        self.create_button.setEnabled(mission is not None)
        self.sidebar.setVisible(mission is not None)
        self._message("")
        self._fill_list()
        self.reload()

    def reload(self):
        """Refresh workspace records on request without replacing unsaved notes."""
        if self.mission is None:
            return
        try:
            records = {record["id"]: record for record in workspaces.list_workspaces(self.mission)}
        except (ValueError, LookupError, OSError) as exc:
            self._message(str(exc))
            return
        self.missing = self.drafts.keys() - records.keys()
        # Keep a deleted workspace's unsaved notes accessible until discarded.
        for key in self.missing:
            records[key] = self.records[key]
        self.records = records
        self._message("")
        preferred = self.selected_id
        if preferred is None:
            try:
                preferred = workspaces.active_id(self.mission)
            except (ValueError, OSError) as exc:
                self._message(str(exc))
        self._fill_list(preferred)

    def set_tasks(self, tasks):
        """Refresh session data only. Project notes are never loaded by the session timer."""
        self.tasks = tasks or ()
        if self.isVisible():
            self._refresh_tasks()

    def _message(self, text):
        self.notice.setText(text)
        self.notice.setVisible(bool(text))

    def _fill_list(self, prefer=None):
        with C.QSignalBlocker(self.workspace_list):
            self.workspace_list.clear()
            preferred_row = 0
            for record in sorted(self.records.values(), key=lambda record: record["name"].casefold()):
                key = record["id"]
                name = record["name"] + (" (deleted)" if key in self.missing else "")
                item = W.QListWidgetItem(name)
                item.setData(ID_ROLE, key)
                item.setToolTip(tip(name))
                self.workspace_list.addItem(item)
                if key == prefer:
                    preferred_row = self.workspace_list.count() - 1
            self.workspace_list.setCurrentRow(preferred_row if self.records else -1)
        self._show_workspace(self.workspace_list.currentItem())

    def _selection_changed(self, current, previous=None):
        self._show_workspace(current)
        self._activate(current)

    def _activate(self, item):
        key = item.data(ID_ROLE) if item else None
        if key is not None and key not in self.missing:
            self._apply(workspaces.select, key)

    def _show_workspace(self, current):
        key = current.data(ID_ROLE) if current else None
        switched = key != self.selected_id
        self.selected_id = key
        live = key is not None and key not in self.missing
        if switched:
            self.selected_session = None
            if live:
                try:
                    self.selected_session = workspaces.selected_session(self.mission, key)
                except (ValueError, OSError) as exc:
                    self._message(str(exc))
        self.workspace.setVisible(key is not None)
        self.memory_card.setVisible(key is not None)
        self.sessions_card.setVisible(live)
        self.empty.setVisible(key is None)
        self.empty_text.setText("Create a workspace to group sessions and save project notes."
                                if self.mission else "Open a project to use agent workspaces.")
        for button in (self.rename_button, self.delete_button, self.agent_button, self.fleet_button,
                       self.workflow_button):
            button.setEnabled(live)
        record = self.records.get(key)
        if record:
            self.workspace_title.show_text(record["name"])
            self.workspace_title.setToolTip(tip(record["name"]))
        text = self.drafts.get(key, (None, record["memory"] if record else ""))[1]
        with C.QSignalBlocker(self.notes):
            if switched or text != self._text():
                self.notes.setPlainText(text)
        self._refresh_editor()
        self._refresh_tasks()

    def _text(self):
        return self.notes.document().toRawText().replace("\u2029", "\n")

    def _notes_changed(self):
        key = self.selected_id
        if key is None:
            return
        record = self.records[key]
        text = self._text()
        if key not in self.missing and text == record["memory"]:
            self.drafts.pop(key, None)
        else:
            revision = self.drafts.get(key, (record["revision"], ""))[0]
            self.drafts[key] = (revision, text)
        self._refresh_editor()

    def _refresh_editor(self):
        key = self.selected_id
        draft = self.drafts.get(key)
        try:
            size = len(self._text().encode("utf-8"))
        except UnicodeEncodeError:
            size = workspaces.MEMORY_LIMIT + 1
        self.size.setText(f"{size:,} / {workspaces.MEMORY_LIMIT:,} bytes")
        stale = bool(draft and draft[0] != self.records[key]["revision"])
        missing = key in self.missing
        if missing:
            message = "This workspace was deleted. Copy your notes before discarding them."
        elif stale:
            message = "Saved notes changed in another window. Copy your edits before discarding them."
        elif size > workspaces.MEMORY_LIMIT:
            message = "Reduce the notes to 4,096 UTF-8 bytes before saving."
        else:
            message = "Unsaved edits" if draft else ""
        self._memory_message(message)
        self.save_button.setEnabled(bool(draft and not stale and not missing and size <= workspaces.MEMORY_LIMIT))
        self.discard_button.setEnabled(draft is not None)

    def _refresh_tasks(self):
        key = self.selected_id
        rows = []
        if key is not None and key not in self.missing:
            rows = [(task["id"], task_name(task), *task_status(task)) for task in self.tasks
                    if isinstance(task, dict) and task.get("workspace_id") == key
                    and isinstance(task.get("id"), str)]
        if rows == self.session_rows:
            return
        self.session_rows = rows
        with C.QSignalBlocker(self.session_list):
            self.session_list.clear()
            for task_id, title, status, color in rows:
                context = f"{status}  ·  {one_line(task_id[:8])}"
                item = W.QListWidgetItem(title)
                item.setData(ID_ROLE, task_id)
                item.setData(STATUS_ROLE, context)
                item.setData(COLOR_ROLE, color)
                item.setData(Qt.AccessibleTextRole, f"{title}, {context}")
                item.setToolTip(tip(f"{title}\n{context}"))
                self.session_list.addItem(item)
                if task_id == self.selected_session:
                    self.session_list.setCurrentItem(item)
        self.session_count.setText(str(len(rows)))
        self.session_empty.setVisible(not rows)
        self.session_list.setVisible(bool(rows))
        self.open_button.setVisible(bool(rows))
        self._session_selection_changed()

    def _session_selection_changed(self, current=None, previous=None):
        self.open_button.setEnabled(self.session_list.currentItem() is not None)
        if current is not None:
            task_id = current.data(ID_ROLE)
            self.selected_session = task_id
            self._apply(workspaces.select_session, self.selected_id, task_id)

    def _open(self, item):
        if item is not None:
            self.open_task.emit(item.data(ID_ROLE))

    def _launch(self, signal):
        if self.selected_id is not None and self.selected_id not in self.missing:
            signal.emit(self.selected_id)

    def _memory_message(self, message):
        self.edit_notice.setText(message)
        self.edit_notice.setVisible(bool(message))

    def _apply(self, function, *args, problem=None):
        try:
            result = function(self.mission, *args)
        except (ValueError, LookupError, OSError) as exc:
            report = problem or self._message
            report(str(exc))
            return False, None
        self._message("")
        return True, result

    def _create(self):
        mission = self.mission
        name, accepted = W.QInputDialog.getText(self, "New workspace", "Workspace name")
        if accepted and self.mission is mission:
            ok, record = self._apply(workspaces.create, name)
            if ok:
                self.records[record["id"]] = record
                self._fill_list(record["id"])
                self._activate(self.workspace_list.currentItem())
                self.workspace_list.setFocus()

    def _rename(self):
        mission = self.mission
        key = self.selected_id
        record = self.records[key]
        name, accepted = W.QInputDialog.getText(self, "Rename workspace", "Workspace name", text=record["name"])
        if accepted and self.mission is mission:
            ok, renamed = self._apply(workspaces.rename, key, name, record["revision"])
            if ok:
                draft = self.drafts.get(key)
                if draft and draft[0] == record["revision"]:
                    self.drafts[key] = (renamed["revision"], draft[1])
                self.records[key] = renamed
                self._fill_list(key)

    def _save_memory(self):
        key = self.selected_id
        revision, text = self.drafts[key]
        ok, saved = self._apply(workspaces.save_memory, key, text, revision, problem=self._memory_message)
        if ok:
            self.records[key] = saved
            del self.drafts[key]
            self._refresh_editor()

    def _discard(self):
        key = self.selected_id
        self.drafts.pop(key, None)
        if key in self.missing:
            self.missing.remove(key)
            del self.records[key]
            self._fill_list()
        else:
            self._show_workspace(self.workspace_list.currentItem())

    def _delete(self):
        mission = self.mission
        key = self.selected_id
        record = self.records[key]
        dialog = W.QMessageBox(self)
        dialog.setWindowTitle("Delete workspace")
        dialog.setIcon(W.QMessageBox.Warning)
        dialog.setTextFormat(Qt.PlainText)
        dialog.setText(f"Delete “{record['name']}” and its notes?")
        dialog.setInformativeText("Existing sessions remain available in Mission Control.")
        confirm = dialog.addButton("Delete workspace", W.QMessageBox.DestructiveRole)
        cancel = dialog.addButton(W.QMessageBox.Cancel)
        dialog.setDefaultButton(cancel)
        dialog.setEscapeButton(cancel)
        dialog.exec()
        if dialog.clickedButton() is confirm and self.mission is mission:
            ok, _ = self._apply(workspaces.delete, key, record["revision"])
            if ok:
                del self.records[key]
                self.drafts.pop(key, None)
                self._fill_list()
                focus = self.workspace_list if self.records else self.create_button
                focus.setFocus()
