"""Kazeni Studio: a native development workspace inside Mission Control.

Studio browses the project's working tree and edits several text files at
once. Each open file keeps its own buffer, undo history and cursor; Studio
saves only when the owner asks, checks every buffer against the working tree
when the window regains focus and asks about all unsaved files before it
applies a patch, reviews a commit or closes. Git changes are shown in the
read-only review pane. Studio never runs project code, Git hooks, filters or
external diff drivers, and it needs no host terminal: the guest terminal can
be docked under the editor or opened in its own tab (studio_dock). The
opt-in Forgejo tab (studio_forgejo_panel) lists issues and pull requests
from an address the owner types; it makes no request until the owner asks.
"""
import os
import time
from pathlib import Path

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .review import ReviewPane, safe_text
from .studio_forgejo_panel import ForgejoPanel
from . import workspaces
from ._owner_store import read_json, write_json
from .studio_agents import StudioAgents
from .agent_panel import tip
from .controller import ROOT
from .studio_dock import DOCK_KEYS, TerminalDock, TerminalHost
from .studio_editor import (MAX_BUFFERS, Buffer, CodeEditor, FindBar, Highlighter, LineNumbers, _button, _label,
                            tab_titles, tab_tooltip)
from .studio_home import StudioHome
from .studio_store import Conflict, Refused, Store, split as split_path
from .studio_style import ACCENT, EDITOR, INK, MINT, MUTED, STYLE, brand_mark, icon

__all__ = ["StudioDialog", "CodeEditor", "FindBar", "Highlighter", "LineNumbers", "main"]

PATH_ROLE = Qt.UserRole
KIND_ROLE = Qt.UserRole + 1
LOADED_ROLE = Qt.UserRole + 2

STATUS_NAMES = {"M": "Modified", "A": "Added", "D": "Deleted", "R": "Renamed", "C": "Copied",
                "U": "Conflict", "?": "Untracked", "T": "Type changed"}
DISK_CHECK_SECONDS = 1.0


class PathLabel(W.QLabel):
    """Keep long paths available to accessibility tools while eliding their display."""

    def __init__(self, text, name):
        super().__init__(text, objectName=name)
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Preferred)

    def setText(self, text):
        super().setText(text)
        self.setToolTip(tip(text))

    def paintEvent(self, event):
        area = self.contentsRect()
        painter = G.QPainter(self)
        text = self.fontMetrics().elidedText(self.text(), Qt.ElideMiddle, area.width())
        self.style().drawItemText(painter, area, Qt.AlignLeft | Qt.AlignVCenter,
                                  self.palette(), self.isEnabled(), text, G.QPalette.WindowText)


def _glyph(name, color=MUTED):
    image = W.QLabel()
    image.setPixmap(icon(name, color).pixmap(16, 16))
    return image


class StudioTabs(W.QTabWidget):
    """Studio's views. The shared terminal may live in the Files dock, so callers that
    address ``studio.terminal`` as a tab are pointed at the Terminal tab page instead."""

    def __init__(self):
        super().__init__()
        self._alias = None  # (widget, page)

    def alias(self, widget, page):
        self._alias = (widget, page)

    def _page(self, widget):
        return self._alias[1] if self._alias and widget is self._alias[0] else widget

    def indexOf(self, widget):
        return super().indexOf(self._page(widget))

    def setCurrentWidget(self, widget):
        super().setCurrentWidget(self._page(widget))

    def currentWidget(self):
        current = super().currentWidget()
        if self._alias and current is self._alias[1] and self._alias[1].holds(self._alias[0]):
            return self._alias[0]
        return current

class StudioDialog(W.QDialog):
    """Browse, edit and review the mission's repository. Opened with ``StudioDialog(parent, mission).exec()``."""

    def __init__(self, parent, mission):
        super().__init__(parent, objectName="studio")
        self.mission = mission
        self.store = Store(mission.repo)
        self.buffers = {}  # repository path -> Buffer, in tab order
        self.current = None
        self.files = None
        self.agent_studio = None
        self.can_launch = callable(getattr(parent, "studio_launch", None))
        self.home = None
        self.orchestration = None
        self.terminal = None
        self.terminal_page = None
        self.dock = None
        self._dock_sizes = None
        self._checked = 0.0
        self._closed = False
        self.workspace_id = None
        self.workspace_name = ""
        try:
            active = workspaces.active_id(mission)
            if active:
                self.workspace_name = workspaces.get(mission, active)["name"]
                self.workspace_id = active
        except (ValueError, LookupError, OSError):
            pass
        self.setWindowTitle(f"Studio · {os.path.basename(os.fspath(mission.repo))}")
        if "Manrope" not in G.QFontDatabase.families():
            G.QFontDatabase.addApplicationFont(str(ROOT / "desktop/Manrope.ttf"))
        font = self.font()
        font.setFamilies(["Manrope", "DejaVu Sans"])
        self.setFont(font)
        palette = self.palette()
        palette.setColor(G.QPalette.Window, G.QColor("#131a1c"))
        palette.setColor(G.QPalette.Base, G.QColor(EDITOR))
        palette.setColor(G.QPalette.WindowText, G.QColor(INK))
        palette.setColor(G.QPalette.Text, G.QColor(INK))
        palette.setColor(G.QPalette.ButtonText, G.QColor(INK))
        palette.setColor(G.QPalette.PlaceholderText, G.QColor(MUTED))
        self.setPalette(palette)
        self.setStyleSheet(STYLE)
        self.resize(1160, 735)
        self.setSizeGripEnabled(True)
        self._build()
        self._shortcuts()
        self.refresh_tree()
        self.refresh_changes()
        self.restore_tabs()
        if self.home is not None and not self.path:
            self.open_home()
        else:
            self.tree.setFocus()

    @property
    def path(self):
        """The repository path of the file in the editor, or None."""
        return self.current.path if self.current is not None else None

    @property
    def stamp(self):
        return self.current.stamp if self.current is not None else None

    # ------------------------------------------------------------------ layout

    def _build(self):
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        header = W.QFrame(objectName="studioHeader")
        heading = W.QHBoxLayout(header)
        heading.setContentsMargins(14, 9, 14, 9)
        heading.setSpacing(9)
        mark = W.QLabel(objectName="studioMark", alignment=Qt.AlignCenter)
        mark.setFixedSize(33, 33)
        mark.setPixmap(brand_mark(20))
        heading.addWidget(mark)
        title = _label("Studio", "studioHeading")
        title.setAccessibleName("Studio")
        heading.addWidget(title)
        divider = W.QFrame(objectName="studioDivider")
        divider.setFixedSize(1, 21)
        heading.addWidget(divider)
        checkout = Path(self.mission.repo)
        context = W.QVBoxLayout()
        context.setSpacing(0)
        project = PathLabel(safe_text(checkout.name or str(checkout)), "studioProject")
        project.setAccessibleName("Project")
        project.setToolTip(tip(checkout))
        path = PathLabel(safe_text(str(checkout)), "studioMuted")
        context.addWidget(project)
        context.addWidget(path)
        heading.addLayout(context, 1)
        if self.workspace_id:
            workspace = _label(safe_text(self.workspace_name)[:32], "studioWorkspace")
            workspace.setToolTip(tip(f"Workspace · {self.workspace_name}"))
            heading.addWidget(workspace)
        heading.addWidget(_button("Refresh", self.refresh_all, tip="F5 · reload the tree, Git changes and open files",
                                  glyph="refresh"))
        self.workflow_button = _button("Workflows…", tip="Open the project’s workflow editor", glyph="workflow")
        self.workflow_button.setAccessibleName("Workflows")
        heading.addWidget(self.workflow_button)
        self.workflow_button.setVisible(self.can_launch)
        if self.can_launch:
            heading.addWidget(_button("Agent Studio", lambda: self.show_agent_studio(),
                                      tip="Ctrl+Alt+A · Conversations, teams and live desktops", glyph="agent"))
            self.workflow_button.clicked.connect(lambda: self.parent().edit_workflow(self.workspace_id))
            heading.addWidget(_button("New agent…", lambda: self.parent().studio_launch(self),
                                      "primary", "Ctrl+Shift+A · Review a new task for this checkout", glyph="plus"))
        layout.addWidget(header)

        self.tabs = StudioTabs()
        self.tabs.setAccessibleName("Studio views")
        self.tabs.setIconSize(C.QSize(16, 16))
        self.tabs.setElideMode(Qt.ElideRight)
        self.tabs.tabBar().setObjectName("studioNav")
        body = W.QVBoxLayout()
        body.setContentsMargins(14, 7, 14, 9)
        body.addWidget(self.tabs)
        layout.addLayout(body, 1)

        # Files tab
        self.files_page = files = W.QWidget()
        split = W.QSplitter(Qt.Horizontal, objectName="studioFilesSplit")
        split.setHandleWidth(8)
        side = W.QFrame(objectName="studioExplorer")
        side_layout = W.QVBoxLayout(side)
        side_layout.setContentsMargins(9, 8, 9, 8)
        side_layout.setSpacing(7)
        side_layout.addWidget(_label("Project files", "studioExplorerTitle"))
        self.filter = W.QLineEdit(placeholderText="Go to file  (Ctrl+P)")
        self.filter.setAccessibleName("Go to file")
        self.filter.addAction(icon("search"), W.QLineEdit.LeadingPosition)
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self._filter_changed)
        self.filter.returnPressed.connect(self._open_first_match)
        self.tree = W.QTreeWidget(objectName="studioTree")
        self.tree.setIconSize(C.QSize(16, 16))
        self.tree.setIndentation(17)
        self.tree.setHeaderHidden(True)
        self.tree.setAccessibleName("Project files")
        self.tree.setUniformRowHeights(True)
        self.tree.itemExpanded.connect(self._expand)
        self.tree.itemActivated.connect(self._activate)
        self.tree.itemClicked.connect(self._activate)
        self.matches = W.QListWidget(objectName="studioMatches")
        self.matches.setIconSize(C.QSize(16, 16))
        self.matches.setAccessibleName("Matching files")
        self.matches.itemActivated.connect(lambda item: self.open_path(item.data(PATH_ROLE)))
        self.matches.itemClicked.connect(lambda item: self.open_path(item.data(PATH_ROLE)))
        self.matches.hide()
        side_layout.addWidget(self.filter)
        side_layout.addWidget(self.tree, 1)
        side_layout.addWidget(self.matches, 1)

        pane = W.QFrame(objectName="studioEditorPane")
        pane_layout = W.QVBoxLayout(pane)
        pane_layout.setContentsMargins(1, 1, 1, 1)
        pane_layout.setSpacing(0)
        toolbar = W.QVBoxLayout()
        toolbar.setContentsMargins(9, 7, 9, 7)
        toolbar.setSpacing(6)
        self.file_tabs = W.QTabBar(objectName="studioFileTabs")
        self.file_tabs.setAccessibleName("Open files")
        self.file_tabs.setToolTip("Ctrl+Tab or Ctrl+Page Down · next file · Alt+1 to Alt+9 · go to a file · "
                                  "Ctrl+W · close")
        self.file_tabs.setIconSize(C.QSize(16, 16))
        self.file_tabs.setExpanding(False)
        self.file_tabs.setDrawBase(False)
        self.file_tabs.setTabsClosable(True)
        self.file_tabs.setMovable(True)
        self.file_tabs.setUsesScrollButtons(True)
        self.file_tabs.setElideMode(Qt.ElideMiddle)
        self.file_tabs.currentChanged.connect(self.switch_file)
        self.file_tabs.tabCloseRequested.connect(self.close_file)
        self.file_tabs.tabMoved.connect(self._tabs_moved)
        self.file_tabs.hide()
        toolbar.addWidget(self.file_tabs)
        bar = W.QHBoxLayout()
        bar.setSpacing(6)
        bar.addWidget(_glyph("file", MINT))
        self.file_label = PathLabel("No file open", "studioFilePath")
        self.file_label.setAccessibleName("Open file")
        self.save_button = _button("Save", self.save, "primary", "Ctrl+S · write this file to the working tree",
                                   glyph="save")
        self.save_all_button = _button("Save all", self.save_all,
                                       tip="Ctrl+Shift+S · write every unsaved file to the working tree")
        self.reload_button = _button("Reload", self.reload, tip="Ctrl+R · discard edits and read from disk",
                                     glyph="refresh")
        self.find_button = _button("Find", lambda: self.find_bar.open(), tip="Ctrl+F", glyph="search")
        bar.addWidget(self.file_label, 1)
        bar.addWidget(self.find_button)
        bar.addWidget(self.reload_button)
        self.terminal_button = None
        if self.can_launch:
            self.terminal_button = _button("Terminal", tip=f"{DOCK_KEYS} · show the guest terminal under the editor",
                                           glyph="terminal")
            self.terminal_button.setCheckable(True)
            self.terminal_button.setAccessibleName("Docked terminal")
            self.terminal_button.toggled.connect(
                lambda shown: self.show_terminal_dock() if shown else self.hide_terminal_dock())
            bar.addWidget(self.terminal_button)
        bar.addWidget(self.save_all_button)
        bar.addWidget(self.save_button)
        self.editor = CodeEditor()
        self.editor.setReadOnly(True)
        self.editor.setPlaceholderText("Choose a file in the tree. Arrow keys move, Enter opens.")
        self.editor.cursorPositionChanged.connect(self._update_cursor)
        self.editor.next_buffer.connect(self.cycle_file)
        self.find_bar = FindBar(self.editor, self._message)
        self.message = _label(name="studioMuted", wrap=True)
        self.message.setAccessibleName("Studio status")
        self.cursor_label = _label(name="studioCursor")
        footer = W.QHBoxLayout()
        footer.setContentsMargins(9, 4, 9, 4)
        footer.addWidget(self.message, 1)
        footer.addWidget(self.cursor_label)
        toolbar.addLayout(bar)
        toolbar.addWidget(self.find_bar)
        pane_layout.addLayout(toolbar)
        pane_layout.addWidget(self.editor, 1)
        pane_layout.addLayout(footer)

        # The editor and the optional docked terminal share a resizable vertical split.
        self.editor_split = W.QSplitter(Qt.Vertical, objectName="studioEditorSplit")
        self.editor_split.setHandleWidth(8)
        self.editor_split.setChildrenCollapsible(False)
        self.editor_split.addWidget(pane)
        if self.can_launch:
            self.dock = TerminalDock()
            self.dock.full_tab.connect(self.open_terminal_tab)
            self.dock.hide_requested.connect(self.hide_terminal_dock)
            self.dock.editor_requested.connect(self.editor.setFocus)
            self.editor_split.addWidget(self.dock)
            self.editor_split.setStretchFactor(0, 1)
            self.dock.hide()

        split.addWidget(side)
        split.addWidget(self.editor_split)
        split.setStretchFactor(1, 1)
        split.setSizes([245, 870])
        W.QVBoxLayout(files).addWidget(split)
        files.layout().setContentsMargins(0, 0, 0, 0)
        self._add_view(files, "Files", "folder")

        # Changes tab
        changes = W.QWidget()
        changes_layout = W.QVBoxLayout(changes)
        changes_layout.setContentsMargins(0, 0, 0, 0)
        changes_layout.setSpacing(8)
        top = W.QHBoxLayout()
        self.changes_summary = _label("", "studioMuted")
        top.addWidget(self.changes_summary, 1)
        top.addWidget(_button("Open in editor", self._open_change, tip="Open the selected changed file"))
        changes_layout.addLayout(top)
        csplit = W.QSplitter(Qt.Horizontal)
        self.change_list = W.QListWidget()
        self.change_list.setAccessibleName("Changed files")
        self.change_list.currentItemChanged.connect(self._show_change)
        self.change_list.itemActivated.connect(lambda *_: self._open_change())
        self.review = ReviewPane()
        csplit.addWidget(self.change_list)
        csplit.addWidget(self.review)
        csplit.setSizes([300, 900])
        changes_layout.addWidget(csplit, 1)
        self._add_view(changes, "Changes", "changes")

        # Forgejo tab: opt-in, read-only, no request until the owner chooses Load.
        self.forgejo = ForgejoPanel(state_dir=_private_state(self.mission), repo=self.mission.repo)
        self._add_view(self.forgejo, "Forgejo", "forge")
        if self.can_launch:
            self.forgejo.agent_requested.connect(lambda request: self.parent().studio_launch(self, request))
            self.agents = StudioAgents(self.mission, self.workspace_id)
            self.agents.start_button.clicked.connect(lambda: self.parent().studio_launch(self))
            self.agents.forgejo_button.clicked.connect(lambda: self.tabs.setCurrentWidget(self.forgejo))
            self.agents.open_session.connect(self.open_session)
            self.agents.stop_agent.connect(self.stop_agent)
            self._add_view(self.agents, "Agents", "agent")
            self.agents.apply_requested.connect(self.apply_export)
            self.agents.merge_requested.connect(lambda key: self.apply_export(key, merge=True))
            self.agents.publish_requested.connect(self.publish_export)
            self.agents.worktree_requested.connect(self.review_worktree)
            self.agents.handoff_requested.connect(lambda key: self.parent().studio_handoff(self, key))
            from .studio_terminal import StudioTerminal
            from .studio_git import StudioGit
            from .studio_fleet import StudioFleet
            # One terminal, shown either in this tab or docked under the editor.
            self.terminal = StudioTerminal(self.mission)
            self.terminal.new_session.connect(lambda: self.parent().create(manual=True))
            self.terminal_page = TerminalHost("The terminal is docked under the editor in Files. "
                                              "Press Ctrl+J there to hide it, or stay here to use it full size.",
                                              "studioTerminalPage")
            self.terminal_page.adopt(self.terminal)
            self.tabs.alias(self.terminal, self.terminal_page)
            self._add_view(self.terminal_page, "Terminal", "terminal")
            self.git = StudioGit(self.mission)
            self.git.changed.connect(self.refresh_changes)
            self.git.before_commit = lambda: self.confirm_dirty("reviewing a commit", revert=True)
            self.git.before_switch = self.before_branch_switch
            self.git.switched.connect(self.branch_switched)
            self.git.branch_agent_requested.connect(
                lambda branch, commit: self.parent().studio_launch(self, branch_revision=(branch, commit)))
            self.git.worktrees_requested.connect(self.manage_worktrees)
            self._add_view(self.git, "Git", "git")
            self.dashboard = StudioFleet(self.mission)
            self.dashboard.open_session.connect(self.open_session)
            self.dashboard.open_source.connect(self.open_source)
            self.dashboard.repair_requested.connect(lambda proposal: self.parent().studio_launch(self, repair=proposal))
            self.dashboard.reply_requested.connect(self.reply_to_agent)
            self.dashboard.navigate.connect(self.navigate)
            self.dashboard.new_fleet.connect(lambda: self.parent().create(team=True))
            self._add_view(self.dashboard, "Fleet", "fleet")
            self.home = StudioHome(self.mission.repo,
                                   planning=callable(getattr(self.parent(), "studio_plan", None)),
                                   profiles=callable(getattr(self.parent(), "studio_profiles", None)))
            self.home.navigate.connect(self.navigate_home)
            self.home.open_session.connect(self.open_session)
            self.home.reply_requested.connect(self.reply_to_agent)
            self._add_view(self.home, "Home", "home")
            from .studio_orchestration import StudioOrchestration
            self.orchestration = StudioOrchestration(self)
            self._add_view(self.orchestration, "Orchestration", "orchestration")
            self.tabs.setTabToolTip(self.tabs.indexOf(self.home), "Home · Ctrl+0 or Ctrl+8")
            self.tabs.setTabToolTip(self.tabs.indexOf(self.terminal_page),
                                    f"Terminal · Ctrl+{self.tabs.indexOf(self.terminal_page) + 1} or Ctrl+` · "
                                    f"{DOCK_KEYS} docks it under the editor")
            self.tabs.currentChanged.connect(self.tab_changed)
            self.update_tasks(list(self.parent().tasks.values()))
        status = W.QFrame(objectName="studioFooter")
        scope = W.QHBoxLayout(status)
        scope.setContentsMargins(14, 4, 14, 4)
        scope.setSpacing(6)
        scope.addWidget(_glyph("folder"))
        scope.addWidget(_label("Files and Git use your local checkout", "studioMuted"))
        scope.addStretch(1)
        scope.addWidget(_glyph("terminal"))
        scope.addWidget(_label("Agents and terminal commands run in disposable VMs", "studioMuted"))
        layout.addWidget(status)
        self._update_state()

    def _add_view(self, widget, text, glyph):
        index = self.tabs.addTab(widget, icon(glyph, active=ACCENT), text)
        self.tabs.setTabToolTip(index, f"{text} · Ctrl+{index + 1}")

    def _shortcuts(self):
        if self.can_launch:
            for index in range(3, self.tabs.count()):
                G.QShortcut(G.QKeySequence(f"Ctrl+{index + 1}"), self,
                            lambda index=index: self.tabs.setCurrentIndex(index))
            G.QShortcut(G.QKeySequence("Ctrl+`"), self, self.open_terminal_tab)
            G.QShortcut(G.QKeySequence(DOCK_KEYS), self, self.toggle_terminal_dock)
            G.QShortcut(G.QKeySequence("Ctrl+Shift+A"), self, lambda: self.parent().studio_launch(self))
            G.QShortcut(G.QKeySequence("Ctrl+Alt+A"), self, self.show_agent_studio)
            G.QShortcut(G.QKeySequence("Ctrl+0"), self, self.open_home)
        for keys, slot in (("Ctrl+S", self.save), ("Ctrl+Shift+S", self.save_all), ("Ctrl+R", self.reload),
                           ("Ctrl+W", self.close_current), ("Ctrl+F", lambda: self.find_bar.open()),
                           ("F3", lambda: self.find_bar.next()), ("Shift+F3", lambda: self.find_bar.previous()),
                           ("Ctrl+P", self._focus_filter), ("F5", self.refresh_all),
                           ("Ctrl+PgDown", lambda: self.cycle_file(1)), ("Ctrl+PgUp", lambda: self.cycle_file(-1)),
                           ("Ctrl+1", lambda: self.tabs.setCurrentIndex(0)),
                           ("Ctrl+2", lambda: self.tabs.setCurrentIndex(1)),
                           ("Ctrl+3", lambda: self.tabs.setCurrentIndex(2)),
                           ("Ctrl+E", self.editor.setFocus), ("Ctrl+Shift+E", self.tree.setFocus)):
            G.QShortcut(G.QKeySequence(keys), self, slot)
        for number in range(1, 10):
            G.QShortcut(G.QKeySequence(f"Alt+{number}"), self, lambda index=number - 1: self.go_to_file(index))

    def update_tasks(self, tasks):
        tasks = list(tasks)
        questions = sum(1 for task in tasks if (task.get("agent") or {}).get("state") == "question")
        self.tabs.setTabText(self.tabs.indexOf(self.agents), "Agents" + (f" · {questions} waiting" if questions else ""))
        self.agents.update_tasks(tasks)
        self.orchestration.update_tasks(tasks)
        self.terminal.update_tasks(tasks)
        if self.agent_studio is not None:
            self.agent_studio.set_tasks(tasks)
        if self.home is not None:
            self.home.update_tasks(tasks)
        if self.tabs.currentWidget() is self.dashboard:
            self.dashboard.update_tasks(tasks)

    def tab_changed(self, *_):
        self._place_terminal()
        current = self.tabs.currentWidget()
        if current is self.git:
            self.git.refresh()
        elif current is self.dashboard:
            self.dashboard.update_tasks(list(self.parent().tasks.values()))
        elif current is self.orchestration:
            self.orchestration.render()
        elif current is self.home:
            self.home.refresh_checkout()

    def show_agent_studio(self, key=None):
        if self.agent_studio is None:
            from .agent_studio import AgentStudio
            self.agent_studio = AgentStudio(self)
            index = self.tabs.addTab(self.agent_studio, icon("agent", active=ACCENT), "Conversations")
            self.tabs.setTabToolTip(index, "Agent Studio · Ctrl+Alt+A")
            self.agent_studio.set_tasks(list(self.parent().tasks.values()))
        self.tabs.setCurrentWidget(self.agent_studio)
        if key:
            self.agent_studio.open_session(key)

    def show_orchestration(self, key=None):
        if self.orchestration is not None:
            self.tabs.setCurrentWidget(self.orchestration)
            self.orchestration.focus_session(key)

    def open_orchestration_review(self, key):
        self.agents.update_tasks(self.parent().tasks.values(), focus=key)
        if self.agents.current == key:
            self.tabs.setCurrentWidget(self.agents)
            self.agents.views.setCurrentWidget(self.agents.review)

    def open_home(self):
        self.tabs.setCurrentWidget(self.home)
        self.home.start.setFocus()

    def navigate_home(self, command):
        tabs = {"files": self.tabs.widget(0), "changes": self.tabs.widget(1), "git": self.git,
                "forgejo": self.forgejo, "terminal": self.terminal, "agents": self.agents, "fleet": self.dashboard}
        if command in tabs:
            self.tabs.setCurrentWidget(tabs[command])
        elif command == "orchestration":
            self.show_orchestration()
        elif command == "workflows":
            self.workflow_button.click()
        elif command == "plan":
            self.parent().studio_plan(self)
        elif command == "profiles":
            self.parent().studio_profiles(self)
        elif command == "new":
            self.parent().studio_launch(self)
        elif command == "approvals":
            self.navigate(command)

    def reply_to_agent(self, key):
        if not self.agents.tasks.get(key, {}).get("agent", {}).get("conversation"):
            return
        self.agents.update_tasks(self.parent().tasks.values(), focus=key)
        self.tabs.setCurrentWidget(self.agents)
        self.agents.views.setCurrentWidget(self.agents.chat)
        self.agents.chat.entry.setFocus()

    def navigate(self, command):
        if command == "agent":
            self.parent().studio_launch(self)
            return
        if command in ("ci", "fleet", "workers", "approvals", "graph", "desktops", "compare", "usage",
                       "workspaces", "workflows", "schedules", "manual") and self.confirm_discard():
            parent = self.parent()
            self.shutdown()
            self.accept()
            C.QTimer.singleShot(0, parent, lambda: parent.open_command(command))

    def open_source(self, path, line, column):
        if not self.open_path(path):
            return
        doc = self.editor.document()
        block = doc.findBlockByNumber(max(0, min(line, doc.blockCount()) - 1))
        cursor = G.QTextCursor(block)
        prefix = block.text()[:max(0, column - 1)]
        cursor.setPosition(block.position() + len(prefix.encode("utf-16-le")) // 2)
        self.editor.setTextCursor(cursor)
        self.editor.centerCursor()
        self.editor.setFocus()

    def publish_export(self, key):
        self.tabs.setCurrentWidget(self.forgejo)
        self.forgejo.new_agent_pull_request(self.mission, key)

    def apply_export(self, key, *, merge=False):
        if merge:
            from .studio_merge_dialog import review_merge as review_patch
        else:
            from .studio_patch_dialog import review_patch
        if not self.confirm_dirty("applying a patch", revert=True):
            self._message("Patch review cancelled. Your unsaved edits are unchanged.")
            return
        if not review_patch(self, self.mission, key):
            return
        self.refresh_tree()
        self.refresh_changes()
        if self.can_launch:
            self.tab_changed()
        self.check_disk(close_missing=True)
        self.tabs.setCurrentIndex(1)
        self._message("Applied the reviewed patch. Check the local changes before staging.", ok=True)

    def before_branch_switch(self):
        dirty = self.dirty_paths()
        if not dirty:
            return True
        message = W.QMessageBox(W.QMessageBox.Information, "Unsaved files",
                               "Save or close these tabs before switching branches. "
                               "You can also review an agent patch in a separate worktree.",
                               W.QMessageBox.Ok, self)
        message.setTextFormat(Qt.PlainText)
        message.setInformativeText("\n".join(safe_text(path) for path in dirty))
        message.exec()
        return False

    def branch_switched(self):
        self.refresh_tree()
        self.check_disk(close_missing=True)
        self.refresh_changes()
        self.home.refresh_checkout()

    def review_worktree(self, key):
        from .studio_patch_dialog import review_in_worktree
        review_in_worktree(self, self.mission, key)

    def manage_worktrees(self):
        from .studio_patch_dialog import manage_worktrees
        manage_worktrees(self, self.mission)
        self.git.refresh()

    def open_session(self, key):
        if key in self.parent().tasks and self.confirm_discard():
            self.shutdown()
            self.parent().select(key)
            self.accept()

    def stop_agent(self, key):
        mission = self.mission
        self.parent().dispatch("stop", lambda: mission.stop_agent(key), task_id=key)

    # --------------------------------------------------------------- terminal

    def open_terminal_tab(self):
        if self.terminal_page is not None:
            self.tabs.setCurrentWidget(self.terminal_page)
            self._focus_terminal()

    def show_terminal_dock(self, focus=True):
        """Show the shared terminal under the editor in Files."""
        if self.dock is None:
            return
        if self.dock.isHidden():
            self.dock.show()
            total = sum(self.editor_split.sizes()) or 600
            self.editor_split.setSizes(self._dock_sizes or [max(200, total * 3 // 5), max(160, total * 2 // 5)])
        if self.tabs.currentIndex() != 0:
            self.tabs.setCurrentIndex(0)
        self._place_terminal()
        with C.QSignalBlocker(self.terminal_button):
            self.terminal_button.setChecked(True)
        if focus:
            self._focus_terminal()

    def hide_terminal_dock(self):
        if self.dock is None or self.dock.isHidden():
            return
        focus = W.QApplication.focusWidget()
        inside = focus is not None and self.dock.isAncestorOf(focus)
        self._dock_sizes = self.editor_split.sizes()
        self.dock.hide()
        with C.QSignalBlocker(self.terminal_button):
            self.terminal_button.setChecked(False)
        if inside:
            self.editor.setFocus()

    def toggle_terminal_dock(self):
        if self.dock is None:
            return
        focus = W.QApplication.focusWidget()
        if self.dock.isHidden() or self.tabs.currentIndex() != 0:
            self.show_terminal_dock()
        elif focus is not None and self.dock.isAncestorOf(focus):
            self.hide_terminal_dock()
        else:
            self._focus_terminal()

    def _place_terminal(self):
        if self.terminal is None:
            return
        page = W.QTabWidget.currentWidget(self.tabs)
        if page is self.terminal_page:
            self.terminal_page.adopt(self.terminal)
        elif page is self.files_page and not self.dock.isHidden():
            self.dock.host.adopt(self.terminal)

    def _focus_terminal(self):
        terminal = self.terminal
        if terminal is None:
            return
        for widget in (terminal.screen, terminal.command, terminal.sessions, terminal.new_button):
            if widget.isVisible() and widget.isEnabled():
                widget.setFocus()
                return

    # ---------------------------------------------------------- open buffers

    def restore_tabs(self):
        if not self.workspace_id:
            return
        try:
            with workspaces._directory(self.mission) as directory:
                if directory is None:
                    return
                saved = read_json(directory, f"studio-{self.workspace_id}.position", 65536)
        except (OSError, ValueError):
            return
        if not isinstance(saved, dict) or len(saved) > MAX_BUFFERS:
            return
        active = None
        for path, cursor in saved.items():
            try:
                valid = bool(split_path(path)) and type(cursor) is int and cursor >= 0
            except Refused:
                valid = False
            if valid and self.open_path(path, activate=False, cursor=cursor):
                active = path
        if active is not None:
            self.open_path(active)

    def saved_positions(self):
        """Relative paths and cursor offsets in tab order, the active file last."""
        self.editor.remember()
        positions = {path: (buffer.cursor.position() if buffer.cursor is not None else 0)
                     for path, buffer in self.buffers.items()}
        if self.path in positions:
            positions[self.path] = positions.pop(self.path)
        return positions

    def dirty_paths(self):
        return [path for path, buffer in self.buffers.items() if buffer.dirty]

    def _tab_index(self, path):
        for index in range(self.file_tabs.count()):
            if self.file_tabs.tabData(index) == path:
                return index
        return -1

    def _refresh_tabs(self):
        titles = tab_titles(self.buffers.values())
        for index in range(self.file_tabs.count()):
            buffer = self.buffers.get(self.file_tabs.tabData(index))
            if buffer is None:
                continue
            self.file_tabs.setTabText(index, titles[buffer.path])
            self.file_tabs.setTabToolTip(index, tab_tooltip(buffer))
            self.file_tabs.setTabIcon(index, icon("refresh" if buffer.disk else "file", active=MINT))
        self.file_tabs.setVisible(bool(self.buffers))
        dirty = len(self.dirty_paths())
        self.tabs.setTabText(0, f"Files · {dirty} unsaved" if dirty else "Files")

    def _show(self, buffer):
        if buffer is not self.current or self.editor.buffer is not buffer:
            self.editor.show_buffer(buffer)
            self.current = buffer
        if buffer is not None:
            with C.QSignalBlocker(self.file_tabs):
                self.file_tabs.setCurrentIndex(self._tab_index(buffer.path))
        else:
            self.cursor_label.clear()
        self._update_state()
        self._update_cursor()

    def open_path(self, path, *, activate=True, cursor=None):
        """Open ``path`` in its own buffer, or switch to the buffer that already holds it."""
        try:
            path = "/".join(split_path(path))
        except Refused as exc:
            self._message(str(exc), error=True)
            return False
        if not path:
            return False
        buffer = self.buffers.get(path)
        created = buffer is None
        if created:
            if len(self.buffers) >= MAX_BUFFERS and not self._make_room():
                self._message(f"Studio keeps up to {MAX_BUFFERS} open files. Save or close one first.", error=True)
                return False
            try:
                text, stamp = self.store.read(path)
            except (OSError, Refused) as exc:
                self._message(str(exc), error=True)
                return False
            buffer = Buffer(path, text, stamp, self.editor, self)
            if cursor is not None:
                buffer.place_cursor(cursor)
            buffer.document.modificationChanged.connect(lambda _=False, item=buffer: self._buffer_changed(item))
            self.buffers[path] = buffer
            with C.QSignalBlocker(self.file_tabs):
                index = self.file_tabs.addTab(icon("file", active=MINT), "")
                self.file_tabs.setTabData(index, path)
                if self.current is not None:
                    self.file_tabs.setCurrentIndex(self._tab_index(self.current.path))
            self._refresh_tabs()
        if activate:
            switched = buffer is not self.current
            self._show(buffer)
            if not created and switched:
                self.check_disk([buffer])
            self.tabs.setCurrentIndex(0)
            if created:
                self._message(f"Opened {path}")
        return True

    def _make_room(self):
        """Close the oldest clean background buffer, if there is one."""
        for buffer in list(self.buffers.values()):
            if buffer is not self.current and not buffer.dirty:
                self._drop(buffer)
                return True
        return False

    def _drop(self, buffer):
        index = self._tab_index(buffer.path)
        del self.buffers[buffer.path]
        with C.QSignalBlocker(self.file_tabs):
            self.file_tabs.removeTab(index)
        if buffer is self.current:
            remaining = [self.file_tabs.tabData(i) for i in range(self.file_tabs.count())]
            following = remaining[min(index, len(remaining) - 1)] if remaining else None
            self._show(self.buffers.get(following))
        buffer.close()
        self._refresh_tabs()
        self._update_state()

    def _buffer_changed(self, buffer):
        if buffer.path in self.buffers:
            self._refresh_tabs()
            if buffer is self.current:
                self._update_state()

    def switch_file(self, index):
        buffer = self.buffers.get(self.file_tabs.tabData(index)) if index >= 0 else None
        if buffer is not None and buffer is not self.current:
            self._show(buffer)
            self.check_disk([buffer])

    def _tabs_moved(self, *_):
        order = [self.file_tabs.tabData(index) for index in range(self.file_tabs.count())]
        self.buffers = {path: self.buffers[path] for path in order if path in self.buffers}

    def cycle_file(self, step):
        """Move between open files on the Files tab; elsewhere move between Studio views."""
        if self.tabs.currentIndex() != 0:
            self.tabs.setCurrentIndex((self.tabs.currentIndex() + step) % self.tabs.count())
            return
        count = self.file_tabs.count()
        if count:
            self.file_tabs.setCurrentIndex((self.file_tabs.currentIndex() + step) % count)
            self.editor.setFocus()

    def go_to_file(self, index):
        if 0 <= index < self.file_tabs.count():
            self.tabs.setCurrentIndex(0)
            self.file_tabs.setCurrentIndex(index)
            self.editor.setFocus()

    def close_current(self):
        if self.tabs.currentIndex() == 0 and self.current is not None:
            return self.close_file(self._tab_index(self.current.path))
        return False

    def close_file(self, index):
        buffer = self.buffers.get(self.file_tabs.tabData(index))
        if buffer is None:
            return False
        if buffer.dirty:
            answer = self._ask("Unsaved changes", f"Save changes to {buffer.path}?",
                               W.QMessageBox.Save | W.QMessageBox.Discard | W.QMessageBox.Cancel,
                               W.QMessageBox.Save)
            if answer == W.QMessageBox.Save:
                if not self.save(buffer):
                    return False
            elif answer != W.QMessageBox.Discard:
                return False
        self._drop(buffer)
        return True

    # ---------------------------------------------------------- disk changes

    def check_disk(self, buffers=None, *, close_missing=False):
        """Compare open buffers with the working tree and return a status note.

        Clean buffers follow the disk: a changed file is reloaded and, with
        ``close_missing``, a removed one is closed. Dirty buffers keep the
        owner's edits and are marked; saving them is refused until reloaded.
        """
        reloaded, kept, closed = [], [], []
        for buffer in list(buffers if buffers is not None else self.buffers.values()):
            if buffer.path not in self.buffers:
                continue
            state, text, stamp = buffer.compare(self.store)
            if state == "changed" and not buffer.dirty:
                self._reload(buffer, text, stamp)
                reloaded.append(buffer.path)
            elif state in ("deleted", "unreadable") and close_missing and not buffer.dirty:
                self._drop(buffer)
                closed.append(buffer.path)
            else:
                if state and state != buffer.disk:
                    kept.append(buffer.path)
                buffer.disk = state
        if buffers is None:
            self._checked = time.monotonic()
        self._refresh_tabs()
        self._update_state()
        notes = []
        if reloaded:
            notes.append(f"Reloaded {', '.join(reloaded)} from disk.")
        if closed:
            notes.append(f"Closed {', '.join(closed)}: no longer a readable file in the working tree.")
        if kept:
            notes.append(f"{', '.join(kept)} changed on disk. Your edits are kept; "
                         "Reload discards them, and Save is refused until then.")
        note = " ".join(notes)
        if note:
            self._message(note, error=bool(kept))
        return note

    def changeEvent(self, event):
        super().changeEvent(event)
        orchestration = getattr(self, "orchestration", None)
        if orchestration is not None and event.type() in (C.QEvent.ActivationChange, C.QEvent.WindowStateChange):
            orchestration.sync_preview()
        if (event.type() == C.QEvent.ActivationChange and self.isActiveWindow() and self.buffers
                and not self._closed and time.monotonic() - self._checked > DISK_CHECK_SECONDS):
            self._checked = time.monotonic()
            C.QTimer.singleShot(0, self, lambda: None if self._closed else self.check_disk())

    def _reload(self, buffer, text, stamp):
        active = buffer is self.current
        if active:
            self.editor.remember()
        buffer.load(text, stamp)
        if active:
            self.editor.setTextCursor(buffer.cursor)
            self.editor.verticalScrollBar().setValue(buffer.scroll[1])
            self.editor.horizontalScrollBar().setValue(buffer.scroll[0])

    def _revert(self, buffer):
        try:
            text, stamp = self.store.read(buffer.path)
        except (OSError, Refused):
            self._drop(buffer)
            return
        self._reload(buffer, text, stamp)

    # ------------------------------------------------------------- file tree

    def refresh_tree(self):
        self.tree.clear()
        self.files = None
        self._fill(self.tree.invisibleRootItem(), "")
        if self.tree.topLevelItemCount():
            self.tree.setCurrentItem(self.tree.topLevelItem(0))

    def _fill(self, parent, path):
        try:
            entries = self.store.list_dir(path)
        except (OSError, Refused) as exc:
            self._message(f"Could not list {path or 'the repository'}: {exc}", error=True)
            return
        for name, kind, size in entries:
            rel = f"{path}/{name}" if path else name
            item = W.QTreeWidgetItem([safe_text(name) + ("  →  link" if kind == "link" else "")])
            item.setData(0, PATH_ROLE, rel)
            item.setData(0, KIND_ROLE, kind)
            item.setToolTip(0, safe_text(rel))
            if kind == "dir":
                item.setIcon(0, icon("folder", MINT, active=MINT))
                item.setChildIndicatorPolicy(W.QTreeWidgetItem.ShowIndicator)
            else:
                item.setIcon(0, icon("link" if kind == "link" else "file", active=INK))
                if kind != "file":
                    item.setForeground(0, G.QBrush(G.QColor("#8fa3a2")))
                    item.setToolTip(0, f"{safe_text(rel)} · Studio does not open {kind}s")
            parent.addChild(item)

    def _expand(self, item):
        if item.data(0, LOADED_ROLE):
            return
        item.setData(0, LOADED_ROLE, True)
        self._fill(item, item.data(0, PATH_ROLE))
        if not item.childCount():
            item.setChildIndicatorPolicy(W.QTreeWidgetItem.DontShowIndicator)

    def _activate(self, item, _column=0):
        kind = item.data(0, KIND_ROLE)
        if kind == "dir":
            item.setExpanded(not item.isExpanded())
        elif kind == "file":
            self.open_path(item.data(0, PATH_ROLE))
        else:
            self._message(f"{item.data(0, PATH_ROLE)} is a {kind}; Studio only opens regular files.", error=True)

    def _focus_filter(self):
        self.tabs.setCurrentIndex(0)
        self.filter.setFocus()
        self.filter.selectAll()

    def _filter_changed(self, text):
        text = text.strip().lower()
        self.tree.setVisible(not text)
        self.matches.setVisible(bool(text))
        if not text:
            return
        if self.files is None:
            self.files = self.store.walk()
        self.matches.clear()
        words = text.split()
        hits = [p for p in self.files if all(w in p.lower() for w in words)]
        hits.sort(key=lambda p: (text not in os.path.basename(p).lower(), len(p)))
        for path in hits[:300]:
            item = W.QListWidgetItem(safe_text(path))
            item.setIcon(icon("file", active=INK))
            item.setData(PATH_ROLE, path)
            self.matches.addItem(item)
        if self.matches.count():
            self.matches.setCurrentRow(0)

    def _open_first_match(self):
        item = self.matches.currentItem()
        if item is not None and self.open_path(item.data(PATH_ROLE)):
            self.editor.setFocus()

    # ---------------------------------------------------------------- editing

    def _ask(self, title, text, buttons, default):
        return W.QMessageBox.question(self, title, text, buttons, default)

    def confirm_dirty(self, action, *, revert=False):
        """Ask once about every unsaved buffer before ``action``. Returns True to continue.

        Save writes them all (and stops if any save is refused). Discard keeps
        going; with ``revert`` the buffers are first read back from disk.
        """
        dirty = [self.buffers[path] for path in self.dirty_paths()]
        if not dirty:
            return True
        if len(dirty) == 1:
            answer = self._ask("Unsaved changes", f"Save changes to {dirty[0].path} before {action}?",
                               W.QMessageBox.Save | W.QMessageBox.Discard | W.QMessageBox.Cancel,
                               W.QMessageBox.Save)
        else:
            listing = "\n".join(f"• {buffer.path}" for buffer in dirty)
            answer = self._ask("Unsaved changes",
                               f"{len(dirty)} files have unsaved changes:\n{listing}\n\n"
                               f"Save all of them before {action}?",
                               W.QMessageBox.SaveAll | W.QMessageBox.Discard | W.QMessageBox.Cancel,
                               W.QMessageBox.SaveAll)
        if answer in (W.QMessageBox.Save, W.QMessageBox.SaveAll):
            return self.save_all()
        if answer != W.QMessageBox.Discard:
            return False
        if revert:
            for buffer in dirty:
                self._revert(buffer)
            self._refresh_tabs()
            self._update_state()
        return True

    def confirm_discard(self):
        return self.confirm_dirty("leaving Studio")

    def _write(self, buffer):
        """Save one buffer. Returns None on success or a message for the owner."""
        expected = None if buffer.disk == "deleted" else buffer.stamp
        try:
            buffer.stamp = self.store.save(buffer.path, buffer.document.toPlainText(), expected)
        except Conflict as exc:
            buffer.disk = buffer.disk or "changed"
            return str(exc)
        except (OSError, Refused) as exc:
            return f"Not saved: {exc}"
        buffer.disk = ""
        buffer.document.setModified(False)
        return None

    def save(self, buffer=None):
        buffer = buffer if isinstance(buffer, Buffer) else self.current
        if buffer is None:
            return False
        error = self._write(buffer)
        self._refresh_tabs()
        self._update_state()
        if error:
            self._message(error, error=True)
            return False
        self._message(f"Saved {buffer.path}. Nothing was staged or committed.", ok=True)
        self.refresh_changes()
        return True

    def save_all(self):
        """Save every unsaved buffer. Returns True when all of them were written."""
        dirty = [self.buffers[path] for path in self.dirty_paths()]
        if not dirty:
            return True
        failed = [(buffer, error) for buffer in dirty if (error := self._write(buffer))]
        self._refresh_tabs()
        self._update_state()
        saved = len(dirty) - len(failed)
        if saved:
            self.refresh_changes()
        if failed:
            self._message(f"Saved {saved} of {len(dirty)} files. " + " ".join(error for _, error in failed),
                          error=True)
            if failed[0][0] is not self.current:
                self._show(failed[0][0])
            return False
        self._message(f"Saved {saved} file{'s' * (saved != 1)}. Nothing was staged or committed.", ok=True)
        return True

    def reload(self):
        buffer = self.current
        if buffer is None:
            return False
        if buffer.dirty:
            answer = self._ask("Reload from disk", f"Discard your edits to {buffer.path}?",
                               W.QMessageBox.Discard | W.QMessageBox.Cancel, W.QMessageBox.Cancel)
            if answer != W.QMessageBox.Discard:
                return False
        try:
            text, stamp = self.store.read(buffer.path)
        except (OSError, Refused) as exc:
            buffer.disk = "deleted" if isinstance(exc, FileNotFoundError) else "unreadable"
            self._refresh_tabs()
            self._update_state()
            self._message(str(exc), error=True)
            return False
        self._reload(buffer, text, stamp)
        self._refresh_tabs()
        self._update_state()
        self._message(f"Reloaded {buffer.path}")
        return True

    def _update_state(self, *_):
        buffer = self.current
        open_ = buffer is not None
        modified = open_ and buffer.dirty
        self.save_button.setEnabled(modified)
        self.save_all_button.setEnabled(bool(self.dirty_paths()))
        self.reload_button.setEnabled(open_)
        self.find_button.setEnabled(open_)
        self.editor.mark_current_line()
        if open_:
            note = buffer.note()
            self.file_label.setText(safe_text(buffer.path) + (f"  ·  {note}" if note else ""))
        else:
            self.file_label.setText("No file open")

    def _update_cursor(self):
        cursor = self.editor.textCursor()
        if self.path:
            self.cursor_label.setText(f"Ln {cursor.blockNumber() + 1}, Col {cursor.positionInBlock() + 1}")
        self.editor.mark_current_line()

    def _message(self, text, error=False, ok=False):
        self.message.setObjectName("studioError" if error else "studioOk" if ok else "studioMuted")
        self.message.setStyleSheet("")
        self.message.style().unpolish(self.message)
        self.message.style().polish(self.message)
        self.message.setText(safe_text(text))

    # ---------------------------------------------------------------- changes

    def refresh_changes(self):
        current = self.change_list.currentItem()
        keep = current.data(PATH_ROLE) if current else None
        self.change_list.blockSignals(True)
        self.change_list.clear()
        try:
            entries = self.store.status()
        except (OSError, ValueError, Exception) as exc:  # git missing, not a repo, timeout
            self.change_list.blockSignals(False)
            self.changes_summary.setText(f"Git status unavailable: {safe_text(str(exc))}")
            self.review.set_patch(b"", "Git changes unavailable")
            if self.home is not None:
                self.home.set_change_count(None)
            return
        all_item = W.QListWidgetItem(f"All changes ({len(entries)})")
        all_item.setData(PATH_ROLE, None)
        self.change_list.addItem(all_item)
        selected = 0
        for code, path in entries:
            letter = (code.strip() or "?")[0]
            item = W.QListWidgetItem(f"{STATUS_NAMES.get(letter, code)} · {safe_text(path)}")
            item.setData(PATH_ROLE, path)
            item.setToolTip(f"{code} {safe_text(path)}")
            self.change_list.addItem(item)
            if path == keep:
                selected = self.change_list.count() - 1
        self.change_list.blockSignals(False)
        count = len(entries)
        if self.home is not None:
            self.home.set_change_count(count)
        self.changes_summary.setText("Working tree is clean" if not count else
                                     f"{count} changed file{'s' * (count != 1)} against HEAD · read only")
        self.tabs.setTabText(1, f"Changes ({count})" if count else "Changes")
        self.change_list.setCurrentRow(selected)
        self._show_change(self.change_list.currentItem())

    def _show_change(self, item, *_):
        if item is None:
            return
        path = item.data(PATH_ROLE)
        try:
            patch = self.store.diff([path] if path else None)
        except Exception as exc:  # noqa: BLE001 - shown to the owner
            self.review.set_patch(b"", f"Diff unavailable: {exc}")
            return
        self.review.set_patch(patch, "No changes against HEAD")

    def _open_change(self):
        item = self.change_list.currentItem()
        path = item.data(PATH_ROLE) if item else None
        if path and self.open_path(path):
            self.editor.setFocus()

    def refresh_all(self):
        self.refresh_tree()
        self.refresh_changes()
        if self.can_launch:
            self.tab_changed()
        if self.agent_studio is not None:
            self.agent_studio.refresh_index()
        if not self.check_disk():
            self._message("Refreshed")

    # ------------------------------------------------------------------ close

    def shutdown(self):
        if self._closed:
            return
        self._closed = True
        self.forgejo.shutdown()
        if self.can_launch:
            if self.agent_studio is not None:
                self.agent_studio.shutdown()
            self.terminal.shutdown()
            self.orchestration.shutdown()
        if not self.workspace_id:
            return
        positions = self.saved_positions()
        try:
            with workspaces._directory(self.mission, write=True) as directory:
                workspaces._read(directory, self.workspace_id)
                write_json(directory, f"studio-{self.workspace_id}.position", positions, ensure_ascii=False)
        except (LookupError, OSError, ValueError):
            pass  # The workspace was deleted or its state became unavailable.

    def reject(self):
        if self.find_bar.isVisible() and self.find_bar.field.hasFocus():
            self.find_bar.close_bar()
            return
        if self.confirm_discard():
            self.shutdown()
            super().reject()

    def closeEvent(self, event):
        if self._closed or self.confirm_discard():
            self.shutdown()
            event.accept()
        else:
            event.ignore()


def _private_state(mission):
    """The project's private Kazeni state directory, when Mission Control has one."""
    owner = getattr(mission, "_owner", None)
    return getattr(owner, "tasks", None) or getattr(mission, "studio_state", None)


def main(argv=None):
    import argparse
    import sys
    from types import SimpleNamespace
    parser = argparse.ArgumentParser(description="Open Kazeni Studio for a repository")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--open", dest="path", action="append",
                        help="Open a repository-relative file; repeat to open several")
    parser.add_argument("--screenshot")
    args = parser.parse_args(argv)
    app = W.QApplication.instance() or W.QApplication(sys.argv)
    dialog = StudioDialog(None, SimpleNamespace(repo=os.path.abspath(args.repo)))
    for path in args.path or ():
        dialog.open_path(path)
    if args.screenshot:
        dialog.show()
        app.processEvents()
        return 0 if dialog.grab().save(args.screenshot) else 1
    return dialog.exec()


if __name__ == "__main__":
    raise SystemExit(main())
