"""Standalone Agent Studio. Each open checkout owns its own Mission and editor."""
from pathlib import Path
import subprocess
import sys

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from . import studio_projects
from .agent_panel import tip
from .controller import IMAGE, ROOT
from .mission import Mission
from .mission_ui import Window, application, fox
from .studio import StudioDialog
from .studio_editor import _button, _label
from .studio_split import SplitDesktops
from .studio_style import brand_mark

STYLE = """
QMainWindow#studioApp, QWidget#studioStart {background:#101719}
QFrame#studioBar {background:#151e20; border-bottom:1px solid #293638}
QFrame#studioBar QLabel#wordmark {color:#f8f2e7; font-weight:800; font-size:17px}
QFrame#studioBar QPushButton, QWidget#studioStart QPushButton {
    padding:7px 11px; border:1px solid transparent; background:transparent;
    border-radius:7px; color:#b6c7c7; font-size:13px; font-weight:650}
QFrame#studioBar QPushButton:hover, QWidget#studioStart QPushButton:hover {background:#233033}
QFrame#studioBar QPushButton:checked {background:#233634; color:#9de3c8}
QFrame#studioBar QPushButton#project {background:#1d292b; border-color:#374647; color:#f8f2e7}
QFrame#studioBar QPushButton#primary, QWidget#studioStart QPushButton#primary {
    background:#ffb17a; color:#291d16; font-weight:750}
QFrame#studioBar QPushButton#primary:hover, QWidget#studioStart QPushButton#primary:hover {background:#ffc198}
QFrame#studioBar QPushButton::menu-indicator {image:none}
QLabel#studioWelcome {color:#f8f2e7; font-weight:800; font-size:29px}
QLabel#studioIntro {color:#adbfbe; font-size:14px}
QLabel#studioWarning {background:#402b22; color:#ffc397; padding:6px 16px}
QWidget#studioStart QListWidget {background:#172123; border:1px solid #2a383a; border-radius:10px; outline:none}
QWidget#studioStart QListWidget::item {padding:10px 12px; color:#e7edeb}
QWidget#studioStart QListWidget::item:selected {background:#25413d; color:#abebd2}
"""


class Workspace(StudioDialog):
    """Reuse Studio tools without opening a modal dialog or closing on Escape."""
    def __init__(self, host):
        self.desktops = None
        super().__init__(host, host.mission)
        self.setWindowFlags(Qt.Widget)
        self.setSizeGripEnabled(False)
        self.findChild(W.QFrame, "studioHeader").hide()
        self.findChild(W.QFrame, "studioFooter").hide()
        self.tabs.tabBar().hide()
        self.show_agent_studio()
        self.desktops = SplitDesktops(self, self.agent_studio.service)
        self.desktops.set_tasks(list(host.tasks.values()))
        self.desktops.open_session.connect(self.show_agent_studio)
        self.tabs.addTab(self.desktops, "Split desktops")
        self.agent_studio.files.hide()
        self.agent_studio.rail.layout().addWidget(_button("New team", self.agent_studio.teams.launch.click,
                                                         tip="Review a parallel fleet", glyph="fleet"))
        self.agent_studio.terminal.hide()
        self.agent_studio.split.setSizes([240, 560, 450])
        self.agent_studio.split.setStyleSheet("QSplitter::handle {background:transparent}")
        self.agent_studio.split.setHandleWidth(14)
        self.agent_studio.setStyleSheet("""
            QFrame#studioExplorer {background:#151f21; border:1px solid #253234; border-radius:10px}
            QFrame#studioExplorer QLabel#studioHeading {font-size:16px; padding:4px 0}
            QPushButton#threadAction {font-size:12px; color:#bad0ce; border:1px solid #2b3a3b;
                                      background:#172224; border-radius:6px; padding:3px 9px}
            QPushButton#threadAction:hover {background:#243637; color:#9ce3ce}
            QPushButton#threadAction:disabled {color:#738386}
        """)
        for button in (self.agent_studio.pin, self.agent_studio.rename, self.agent_studio.archive,
                       self.agent_studio.save):
            button.setObjectName("threadAction")
        self.agent_studio.chat.refresh_button.hide()

    def update_tasks(self, tasks):
        tasks = list(tasks)
        super().update_tasks(tasks)
        if self.desktops is not None:
            self.desktops.set_tasks(tasks)

    def shutdown(self):
        if self.desktops is not None and not self._closed:
            self.desktops.shutdown()
        super().shutdown()

    def reject(self):
        if self.find_bar.isVisible():
            self.find_bar.close_bar()

    def open_session(self, key):
        self.show_agent_studio(key)

    def navigate(self, command):
        if command == "agent":
            self.parent().studio_launch(self)
        elif command in ("ci", "fleet", "workers", "approvals", "graph", "desktops", "compare",
                         "usage", "workspaces", "workflows", "schedules", "manual", "command"):
            args = ["-m", "kazeni", "--repo", str(self.mission.repo), "mission",
                    "--image", str(self.mission.image), "--open", command]
            if self.mission.state_dir:
                args.extend(["--state-dir", str(self.mission.state_dir)])
            if not C.QProcess.startDetached(sys.executable, args, str(ROOT))[0]:
                self.parent().failure("Could not open Mission Control.")


class Project(Window):
    """Keep Mission Control's task lifecycle and launch forms behind one Studio page."""
    def __init__(self, shell, mission):
        self.shell = shell
        super().__init__(mission)
        self.background = self.takeCentralWidget()
        self.background.setParent(self)
        self.background.hide()
        self.studio = Workspace(self)
        self.setCentralWidget(self.studio)
        self.studio.tabs.currentChanged.connect(self.sync)
        self.studio.agent_studio.selected.connect(self.selected)

    def show_commands(self):
        self.shell.projects.showMenu()

    def sync(self):
        if self.shell.current is self:
            self.shell.sync()

    def selected(self, key):
        if self.shell.current is self:
            self.shell.remember(self, key)


class StudioApp(W.QMainWindow):
    def __init__(self, image=IMAGE, state_dir=None):
        super().__init__(objectName="studioApp")
        self.image, self.state_dir = image, state_dir
        self.opened = {}
        self.current = None
        self.setWindowTitle("Kazeni Agent Studio")
        self.resize(1280, 800)
        self.setStyleSheet(STYLE)
        root = W.QWidget()
        self.setCentralWidget(root)
        layout = W.QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.bar = W.QFrame(objectName="studioBar")
        row = W.QHBoxLayout(self.bar)
        row.setContentsMargins(16, 11, 16, 11)
        row.setSpacing(5)
        logo = _label()
        logo.setPixmap(brand_mark(24))
        row.addWidget(logo)
        row.addWidget(_label("Agent Studio", "wordmark"))
        row.addSpacing(13)
        self.projects = _button("Projects", name="project", tip="Switch project · Ctrl+K", glyph="folder")
        self.menu = W.QMenu(self.projects)
        self.menu.aboutToShow.connect(self.populate)
        self.projects.setMenu(self.menu)
        row.addWidget(self.projects)
        row.addStretch()
        self.navigation = {}
        for title, key in (("Chat", "agent_studio"), ("Files", "files_page"), ("Git", "git"),
                           ("Terminal", "terminal"), ("Desktops", "desktops")):
            button = _button(title, lambda checked=False, name=key: self.view(name))
            button.setCheckable(True)
            row.addWidget(button)
            self.navigation[key] = button
        more = _button("More  ▾")
        menu = W.QMenu(more)
        for title, key in (("Project overview", "home"), ("Changes", "changes"), ("Forgejo", "forgejo"),
                           ("Agent review", "agents"), ("Fleet", "dashboard"), ("Orchestration", "orchestration")):
            menu.addAction(title, lambda checked=False, name=key: self.view(name))
        menu.addSeparator()
        menu.addAction("Workflows…", lambda: self.current.studio.workflow_button.click())
        menu.addAction("Command Centre…", lambda: self.current.studio.navigate("command"))
        menu.addAction("Refresh", lambda: self.current.studio.refresh_all())
        more.setMenu(menu)
        row.addWidget(more)
        row.addStretch()
        self.new = _button("New agent", lambda: self.current.studio_launch(self.current.studio),
                           "primary", "Review a new agent · Ctrl+Shift+A", glyph="plus")
        row.addWidget(self.new)
        layout.addWidget(self.bar)
        self.bar.hide()
        self.notice = _label("", "studioWarning", wrap=True)
        self.notice.hide()
        layout.addWidget(self.notice)
        self.stack = W.QStackedWidget()
        layout.addWidget(self.stack, 1)
        self.start = W.QWidget(objectName="studioStart")
        self.stack.addWidget(self.start)
        box = W.QVBoxLayout(self.start)
        box.addStretch()
        card = W.QWidget()
        card.setMaximumWidth(590)
        body = W.QVBoxLayout(card)
        body.setSpacing(14)
        mark = _label()
        mark.setPixmap(fox(88))
        wordmark = W.QHBoxLayout()
        wordmark.setSpacing(18)
        wordmark.addWidget(mark)
        wordmark.addWidget(_label("Agent Studio", "studioWelcome"), 1)
        body.addLayout(wordmark)
        body.addWidget(_label("Choose a trusted Git project to pick up your work.", "studioIntro"))
        self.recent = W.QListWidget(accessibleName="Recent projects")
        self.recent.setMinimumWidth(480)
        self.recent.itemActivated.connect(lambda item: self.open_path(item.data(Qt.UserRole)))
        body.addWidget(self.recent)
        actions = W.QHBoxLayout()
        self.back = _button("Back to workspace", self.return_to_project)
        actions.addWidget(self.back)
        self.remove = _button("Forget", self.forget)
        self.resume = _button("Open selected", self.open_selected)
        actions.addWidget(self.remove)
        actions.addStretch()
        actions.addWidget(self.resume)
        actions.addWidget(_button("Open folder…", self.choose, "primary", glyph="folder"))
        body.addLayout(actions)
        box.addWidget(card, 0, Qt.AlignHCenter)
        box.addStretch()
        self.load_recents()
        G.QShortcut(G.QKeySequence("Ctrl+O"), self, self.choose)
        G.QShortcut(G.QKeySequence("Ctrl+Alt+D"), self, lambda: self.view("desktops"))

    def warning(self, message):
        self.notice.setText(message)
        self.notice.setVisible(bool(message))

    def load_recents(self):
        try:
            rows = studio_projects.recent(self.state_dir)
        except (ValueError, OSError) as exc:
            self.warning(str(exc))
            rows = []
        self.back.setVisible(bool(self.opened))
        self.recent.clear()
        for row in rows:
            path = row["path"]
            item = W.QListWidgetItem(f"{Path(path).name}\n{path}")
            item.setData(Qt.UserRole, path)
            item.setToolTip(tip(path))
            self.recent.addItem(item)
        self.recent.setCurrentRow(0)
        for widget in (self.recent, self.resume, self.remove):
            widget.setVisible(bool(rows))
        return rows

    def choose(self):
        path = W.QFileDialog.getExistingDirectory(self, "Open a trusted Git project")
        if path:
            self.open_path(path)

    def forget(self):
        item = self.recent.currentItem()
        if item:
            try:
                studio_projects.forget(item.data(Qt.UserRole), self.state_dir)
            except (ValueError, OSError) as exc:
                self.warning(str(exc))
            self.load_recents()

    def open_selected(self):
        if self.recent.currentItem():
            self.open_path(self.recent.currentItem().data(Qt.UserRole))

    def populate(self):
        self.menu.clear()
        self.menu.addAction("Open folder…    Ctrl+O", self.choose)
        self.menu.addAction("Manage recent projects…", self.home)
        paths = list(self.opened)
        paths.extend(r["path"] for r in self.load_recents() if r["path"] not in self.opened)
        self.menu.addSeparator()
        for path in paths:
            label = f"{Path(path).name}    {path}".replace("&", "&&")
            action = self.menu.addAction(label, lambda checked=False, p=path: self.open_path(p))
            action.setCheckable(True)
            action.setChecked(self.current is self.opened.get(path))
            action.setData(path)

    def remember(self, project, key):
        try:
            studio_projects.remember(project.mission.repo, self.state_dir, session=key)
        except (ValueError, OSError) as exc:
            self.warning("Could not save your place. " + str(exc))

    def return_to_project(self):
        if self.opened:
            self.open_path(self.previous_path)

    def home(self):
        if self.current:
            self.previous_path = str(self.current.mission.repo)
            self.current.timer.stop()
        self.current = None
        self.stack.setCurrentWidget(self.start)
        self.bar.hide()
        self.setWindowTitle("Kazeni Agent Studio")
        self.load_recents()

    def open_path(self, path):
        self.warning("")
        try:
            known = self.opened.get(str(path))
            mission = known.mission if known else Mission(path, self.image, self.state_dir)
            key = str(mission.repo)
            if key not in self.opened:
                project = Project(self, mission)
                self.stack.addWidget(project)
                self.opened[key] = project
                last = next((r["session"] for r in self.load_recents() if r["path"] == key), None)
                if last and (project.tasks.get(last, {}).get("agent") or {}).get("conversation"):
                    project.studio.show_agent_studio(last)
            project = self.opened[key]
        except (ValueError, OSError, LookupError, subprocess.SubprocessError) as exc:
            self.warning(f"Could not open this Git project. {exc}")
            return False
        if self.current and self.current is not project:
            self.current.timer.stop()
        self.current = project
        self.stack.setCurrentWidget(project)
        self.bar.show()
        self.projects.setFocus()
        project.refresh()
        project.timer.start()
        self.setWindowTitle(f"{mission.repo.name} · Kazeni Agent Studio")
        name = self.projects.fontMetrics().elidedText(mission.repo.name, Qt.ElideMiddle, 160)
        self.projects.setText(name.replace("&", "&&") + "   ▾")
        self.projects.setToolTip(tip(key))
        selected = project.studio.agent_studio.current
        self.remember(project, selected if (project.tasks.get(selected, {}).get("agent") or {}).get("conversation") else None)
        self.sync()
        return True

    def view(self, name):
        if not self.current:
            return
        studio = self.current.studio
        if name == "terminal":
            studio.open_terminal_tab()
        elif name == "changes":
            studio.tabs.setCurrentIndex(1)
        else:
            studio.tabs.setCurrentWidget(getattr(studio, name))
        self.sync()

    def sync(self):
        studio = self.current.studio
        for key, button in self.navigation.items():
            button.setChecked(studio.tabs.currentWidget() is getattr(studio, key))

    def closeEvent(self, event):
        for project in self.opened.values():
            if not project.studio.confirm_dirty(f"closing {project.mission.repo}"):
                event.ignore()
                return
        for project in self.opened.values():
            project.studio.shutdown()
            project.close()
        super().closeEvent(event)


def run(repo, image, state_dir):
    app = application()
    app.setApplicationName("Kazeni Agent Studio")
    app.setDesktopFileName("org.kazeni.AgentStudio")
    shell = StudioApp(image, state_dir)
    if repo is not None:
        shell.open_path(repo)
    shell.show()
    return app.exec()
