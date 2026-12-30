"""One owner window for the local queue and explicitly selected worker sessions."""
from functools import partial
import hashlib

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from . import agent_desktop, command_sources as sources, studio_api
from .command_ci import CiPanel
from .command_inbox import InboxPanel
from .command_session import SessionPanel
from .mission import Mission
from .mission_ui import Job, button, label
from .studio_style import icon, ACCENT, MINT
from .workers import display_text


STYLE = """
QDialog#commandWindow {background:#131a1c}
QLabel#sourceTitle {color:#b4c6c3; font-weight:700}
QLabel#commandTitle {color:#f7f2e7; font-size:21px; font-weight:750}
QLabel#commandState {color:#92d8bd; font-size:13px}
QLabel#commandError {color:#ffb17a; font-size:13px}
QLabel#workerHeading {font-size:18px; font-weight:700}
QFrame#workerDetail {background:#192325; border-radius:12px; border:1px solid #2c3c3d}
QListWidget#commandList {background:#101719; border:1px solid #293638; padding:4px;
    border-radius:10px; outline:none}
QListWidget#commandList::item {border-radius:7px; padding:10px 8px; margin:1px}
QListWidget#commandList::item:hover {background:#202d30}
QListWidget#commandList::item:selected {background:#2b423f; color:#f1fff7}
QListWidget#commandList:focus {border:1px solid #578b7f}
QPushButton#compact {padding:4px 9px; font-size:13px}
QPushButton#compact:disabled {color:#708385}
QTabBar::tab {padding:12px 16px}
"""


def session_title(row):
    title = display_text(row.get("title"), 120)
    if title:
        return title
    if row.get("chat"):
        return "Coding agent"
    return "Git report" if row.get("mode") == "report" else "Session"


def session_state(row):
    if row.get("attention"):
        return "Needs you"
    if row.get("paused"):
        return "Paused"
    if row["state"] == "scoped":
        return "Single session"
    return display_text(row.get("outcome") or row.get("agent_state") or row["state"], 36).capitalize()


def listing(title):
    view = W.QListWidget(objectName="commandList", accessibleName=title)
    view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    view.setTextElideMode(Qt.ElideRight)
    return view


def elided(text, name):
    item = label(text, name)
    item.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Preferred)
    return item


class DesktopService(studio_api.Service):
    def __init__(self, mission, record):
        super().__init__(mission, allow_private=True, allow_write=True)
        self.record = record

    def call(self, name, arguments):
        agent_desktop.require_current(self.record)
        return super().call(name, arguments)


class ConsoleSession(SessionPanel):
    def _visible(self):
        # Hyprland can hide a special workspace without unmapping Qt's window.
        return super()._visible() and self.window().isActiveWindow()

    def eventFilter(self, watched, event):
        if watched is self.window() and event.type() == C.QEvent.ActivationChange:
            C.QTimer.singleShot(0, self, self.sync_timers)
        return super().eventFilter(watched, event)


def desktop_page(service, view, offset, focus):
    from .studio_ops import _page, _requests, _session

    agent_desktop.require_current(service.record)
    tasks = service.mission.tasks()
    matching = [task for task in tasks if agent_desktop.task_matches(task, view)]
    requests = _requests(tasks)
    attention = {item["session"] for item in requests}
    if focus:
        pos = next((i for i, task in enumerate(matching) if task["id"] == focus), None)
        if pos is not None:
            offset = pos // sources.PAGE_SIZE * sources.PAGE_SIZE
    if offset >= len(matching):
        offset = 0
    sessions = _page(matching, offset, sources.PAGE_SIZE)
    sessions["items"] = [dict(_session(task), title=(task.get("title") or "")[:256],
                              mode=task.get("mode"), paused=bool(task.get("paused")),
                              attention=task["id"] in attention) for task in sessions["items"]]
    return dict(sessions=sessions, active=sum(task["state"] == "running" for task in tasks),
                requests={"total": len(requests), "items": []}, ci={"total": 0, "items": []}, workers=[])


class CommandWindow(W.QDialog):
    def __init__(self, parent, mission, *, desktop_view=None, desktop_record=None):
        super().__init__(parent, objectName="commandWindow")
        heading = {"console": "Agent Console", "running": "Running tasks", "queued": "Queued tasks",
                   "failed": "Failed work"}.get(desktop_view, "Agent Command Centre")
        self.setWindowTitle(heading)
        self.setStyleSheet(STYLE)
        self.desktop_view = desktop_view
        self.console = desktop_view == "console"
        self.filtered = desktop_view in ("console", "running", "queued", "failed")
        self.resize(1060 if self.console else 1170, 620 if self.console else 710)
        self.route = None
        self.closed = False
        # The background reader owns its task history cache independently of Mission Control.
        self.mission = Mission(mission.repo, mission.image, mission.state_dir)
        self.local = (DesktopService(self.mission, desktop_record) if desktop_record else
                      studio_api.Service(self.mission, allow_private=True, allow_write=True))
        self.remote = self.device = None
        self.board = None
        self.jobs = {}
        self.rows = []
        self.devices = []
        self.offset = 0
        self.preferences = None
        self.focus_id = None
        if self.console:
            self.preferences = C.QSettings("Kazeni", "Agent Console")
            key = repr((desktop_record["repo"], desktop_record["identity"], desktop_record["state_dir"]))
            self.selection_key = "selection/" + hashlib.sha256(key.encode(errors="surrogateescape")).hexdigest()
            self.focus_id = self.preferences.value(self.selection_key, "", type=str) or None
        self.current = None
        self.pending_refresh = False
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(21, 17, 21, 18)
        layout.setSpacing(10)
        header = W.QHBoxLayout()
        header.setSpacing(12)
        mark = label()
        mark.setPixmap(icon("orchestration", MINT).pixmap(32, 32))
        header.addWidget(mark)
        header.addWidget(label(heading, "commandTitle"))
        header.addWidget(elided(display_text(mission.repo.name, 50), "muted"), 1)
        self.health = label("Loading project…", "commandState")
        header.addWidget(self.health)
        refresh = button("", self.refresh)
        refresh.setIcon(icon("refresh", MINT))
        refresh.setAccessibleName("Refresh")
        refresh.setToolTip("Refresh  ·  Ctrl+R")
        header.addWidget(refresh)
        if desktop_view is None:
            launch = button("New agent", lambda: self.leave("command", "agent"), "primary")
            launch.setIcon(icon("plus", "#271d19"))
            header.addWidget(launch)
        if self.console:
            header.addWidget(button("Close", self.reject))
        layout.addLayout(header)
        self.notice = label("", "commandError", True)
        self.notice.hide()
        layout.addWidget(self.notice)
        self.tabs = W.QTabWidget(accessibleName="Command Centre views")
        layout.addWidget(self.tabs, 1)
        self.agents = self._agents()
        self.inbox = InboxPanel(self, self.local)
        self.ci = CiPanel(self, self.local)
        self.workers = self._workers()
        for index, (panel, glyph, name) in enumerate(((self.agents, "agent", "Agents"),
                                                      (self.inbox, "approval", "Approvals"),
                                                      (self.ci, "workflow", "CI"),
                                                      (self.workers, "link", "Workers"))):
            self.tabs.addTab(panel, icon(glyph, active=ACCENT), name)
            self.tabs.setTabToolTip(index, f"{name}  ·  Ctrl+{index + 1}")
            if desktop_view is None:
                G.QShortcut(G.QKeySequence(f"Ctrl+{index + 1}"), self,
                            activated=partial(self.tabs.setCurrentIndex, index))
        if self.filtered:
            self.tabs.tabBar().hide()
        elif desktop_view == "approvals":
            self.tabs.setCurrentWidget(self.inbox)
            self.tabs.setTabEnabled(3, False)
            self.switch.hide()
        self.inbox.open_session.connect(self.open_session)
        self.inbox.review_delegation.connect(partial(self.leave, "session"))
        self.inbox.changed.connect(self.refresh)
        self.ci.open_ci.connect(partial(self.leave, "ci"))
        self.tabs.currentChanged.connect(self._tab_changed)
        G.QShortcut(G.QKeySequence("Ctrl+R"), self, activated=self.refresh)
        self.timer = C.QTimer(self, interval=3500)
        self.timer.timeout.connect(self.poll)
        for control in self.findChildren(W.QPushButton):
            control.setAutoDefault(False)
        self._empty("Loading sessions…")

    def _agents(self):
        page = W.QWidget()
        body = W.QHBoxLayout(page)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(16)
        sidebar = W.QWidget()
        sidebar.setMinimumWidth(185)
        sidebar.setMaximumWidth(250)
        rail = W.QVBoxLayout(sidebar)
        rail.setContentsMargins(0, 0, 0, 0)
        rail.setSpacing(9)
        self.source = elided("This computer", "sourceTitle")
        self.switch = button("Workers", self._switch, "compact")
        heading = W.QHBoxLayout()
        heading.addWidget(self.source, 1)
        heading.addWidget(self.switch)
        self.switch.setVisible(self.desktop_view is None)
        rail.addLayout(heading)
        self.sessions = listing("Sessions on the selected computer")
        self.sessions.currentItemChanged.connect(self._choose)
        rail.addWidget(self.sessions, 1)
        self.pager = W.QWidget()
        nav = W.QHBoxLayout(self.pager)
        nav.setContentsMargins(0, 0, 0, 0)
        self.previous = button("‹", lambda: self._page(-1), "compact")
        self.previous.setAccessibleName("Previous sessions")
        self.next = button("›", lambda: self._page(1), "compact")
        self.next.setAccessibleName("Next sessions")
        self.range = label("", "muted")
        self.range.setAlignment(Qt.AlignCenter)
        nav.addWidget(self.previous)
        nav.addWidget(self.range, 1)
        nav.addWidget(self.next)
        self.pager.hide()
        rail.addWidget(self.pager)
        body.addWidget(sidebar, 1)
        detail = W.QVBoxLayout()
        head = W.QHBoxLayout()
        self.session_name = elided("", "workerHeading")
        self.session_id = label("", "muted")
        self.session_id.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        inspect_text = {"console": "Open desktop", "failed": "Review session", "running": "Open controls",
                        "queued": "Open controls"}.get(self.desktop_view, "Open session")
        self.inspect = button(inspect_text, self._inspect, "compact")
        head.addWidget(self.session_name, 1)
        head.addWidget(self.session_id)
        head.addWidget(self.inspect)
        detail.addLayout(head)
        self.stack = W.QStackedWidget()
        self.session = ConsoleSession(page) if self.console else SessionPanel(page)
        self.session.changed.connect(self.refresh)
        self.blank = W.QWidget()
        empty = W.QVBoxLayout(self.blank)
        logo = label()
        logo.setPixmap(icon("screen", MINT).pixmap(40, 40))
        self.message = label("", "sourceTitle", True)
        self.message.setAlignment(Qt.AlignCenter)
        self.start = button("New coding agent", lambda: self.leave("command", "agent"))
        empty.addStretch()
        empty.addWidget(logo, 0, Qt.AlignCenter)
        empty.addWidget(self.message)
        empty.addWidget(self.start, 0, Qt.AlignCenter)
        empty.addStretch()
        self.stack.addWidget(self.session)
        self.stack.addWidget(self.blank)
        detail.addWidget(self.stack, 1)
        body.addLayout(detail, 4)
        return page

    def _workers(self):
        page = W.QWidget()
        body = W.QHBoxLayout(page)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(16)
        self.worker_list = listing("Registered workers")
        self.worker_list.setMaximumWidth(310)
        self.worker_list.currentItemChanged.connect(self._worker_details)
        body.addWidget(self.worker_list, 1)
        box = W.QFrame(objectName="workerDetail")
        layout = W.QVBoxLayout(box)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(14)
        self.worker_name = label("", "workerHeading", True)
        self.endpoint = label("", "commandState", True)
        self.pin = label("", "muted", True)
        self.pin.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        for widget in (self.worker_name, self.endpoint, self.pin):
            layout.addWidget(widget)
        layout.addWidget(label("Open a worker to view its sessions under the Studio grant. "
                               "Approvals and CI stay on this computer.", "muted", True))
        layout.addStretch()
        actions = W.QHBoxLayout()
        self.connect = button("Open worker", self.open_worker, "primary")
        actions.addWidget(self.connect)
        actions.addWidget(button("Kazeni Connect", self.manage_devices))
        actions.addStretch()
        layout.addLayout(actions)
        body.addWidget(box, 3)
        self._worker_details()
        return page

    def _worker_details(self, *_):
        item = self.worker_list.currentItem()
        self.connect.setEnabled(item is not None)
        if item is None:
            self.worker_name.setText("Add a worker in Kazeni Connect")
            self.endpoint.clear()
            self.pin.clear()
            return
        device = item.data(Qt.UserRole)
        self.worker_name.setText(device["name"])
        self.endpoint.setText(f'{device["address"]}:{device["port"]}')
        digest = device["fingerprint"]
        self.pin.setText("Certificate SHA-256\n" + " ".join(digest[i:i+8] for i in range(0, len(digest), 8)))

    def manage_devices(self):
        from .connect_ui import ConnectDialog
        dialog = ConnectDialog(self, self.mission)
        try:
            dialog.exec()
        finally:
            dialog.shutdown()
            dialog.deleteLater()
            self.refresh()

    def _populate_workers(self, devices):
        if devices == self.devices:
            return
        self.devices = devices
        selected = self.worker_list.currentItem()
        name = selected.data(Qt.UserRole)["name"] if selected else None
        with C.QSignalBlocker(self.worker_list):
            self.worker_list.clear()
            index = 0
            for i, device in enumerate(devices):
                item = W.QListWidgetItem(device["name"] + "\n" + device["address"])
                item.setData(Qt.UserRole, device)
                self.worker_list.addItem(item)
                if name == device["name"]:
                    index = i
            self.worker_list.setCurrentRow(index)
        self._worker_details()
        if self.device and self.device not in devices:
            self._disconnect("The worker registration changed. Review it in Workers.")

    def _submit(self, kind, work):
        job = Job((kind, object()), work)
        self.jobs[kind] = job
        job.signals.done.connect(self._receive, Qt.QueuedConnection)
        C.QThreadPool.globalInstance().start(job)

    def poll(self):
        if self.closed or not self.isVisible() or not self.isActiveWindow():
            return
        self._read_local()
        if self.remote and self.tabs.currentWidget() is self.agents and "remote" not in self.jobs:
            self._submit("remote", partial(sources.worker_page, self.remote, self.offset))

    def _read_local(self):
        if "local" not in self.jobs:
            offset = 0 if self.device else self.offset
            work = (partial(desktop_page, self.local, self.desktop_view, offset, self.focus_id)
                    if self.filtered else partial(sources.local_page, self.local, offset, self.focus_id))
            self._submit("local", work)

    def refresh(self):
        if self.closed:
            return
        self.pending_refresh = "local" in self.jobs
        self.poll()
        if self.current and self.tabs.currentWidget() is self.agents:
            self.session.refresh()

    def _receive(self, key, result, error):
        kind = key[0]
        if self.closed or kind not in self.jobs or self.jobs[kind].key != key:
            return
        del self.jobs[kind]
        if kind == "local":
            if self.pending_refresh:
                self.pending_refresh = False
                self._read_local()
                return
            if error is not None:
                self.health.setText("Project unavailable")
                self._notice(error)
                self.focus_id = None
                self.board = None
                self.inbox.set_requests([])
                self.ci.set_runs([])
                self._populate_workers([])
                if not self.device:
                    self._empty("Could not load this project.")
                return
            self._display_board(result)
        elif error is not None:
            self._disconnect(error)
        else:
            if kind == "open":
                self.remote, result = result
            self._display_page(result)

    def _display_board(self, board):
        self.board = board
        self.health.setText(f'Local   ·   {board["active"]} running   ·   {board["requests"]["total"]} waiting')
        self.inbox.set_requests(board["requests"]["items"])
        self.ci.set_runs(board["ci"]["items"])
        self._populate_workers(board["workers"])
        for index, name, count in ((1, "Approvals", board["requests"]["total"]),
                                   (2, "CI", board["ci"]["total"]), (3, "Workers", len(self.devices))):
            self.tabs.setTabText(index, f"{name}  {count}" if count else name)
        if self.device is None:
            self._notice("")
            self._display_page(board["sessions"], self.focus_id)
            self.focus_id = None

    def _notice(self, text):
        self.notice.setText(display_text(text, 220))
        self.notice.setVisible(bool(text))

    def _switch(self):
        if self.device:
            self.open_session()
        else:
            self.tabs.setCurrentWidget(self.workers)

    def _reset_source(self, device=None):
        self.jobs.pop("remote", None)
        self.jobs.pop("open", None)
        self.device = device
        self.remote = None
        self.offset = 0
        self.focus_id = None
        self._notice("")
        self.source.setText(device["name"] if device else "This computer")
        self.switch.setText("Go local" if device else "Workers")
        self._empty("Connecting…" if device else "Loading sessions…")

    def open_session(self, session=None):
        self._reset_source()
        self.focus_id = session
        self.tabs.setCurrentWidget(self.agents)
        self.refresh()

    def open_worker(self):
        item = self.worker_list.currentItem()
        if item is None:
            return
        device = item.data(Qt.UserRole)
        self._reset_source(device)
        self._submit("open", partial(sources.open_worker, self.mission, device))
        self.tabs.setCurrentWidget(self.agents)

    def _disconnect(self, reason):
        self.jobs.pop("remote", None)
        self.jobs.pop("open", None)
        self.remote = None
        self._empty("Disconnected. Select a worker in Workers to reconnect.")
        self._notice(reason)

    def _page(self, direction):
        self.offset = max(0, self.offset + direction * sources.PAGE_SIZE)
        self.jobs.pop("remote", None)
        self._empty("Loading sessions…")
        self.refresh()

    def _empty(self, message):
        self.current = None
        self.session.clear()
        self.rows = []
        with C.QSignalBlocker(self.sessions):
            self.sessions.clear()
        self.session_id.clear()
        self.session_name.clear()
        self.inspect.hide()
        self.pager.hide()
        self.stack.setCurrentWidget(self.blank)
        self.message.setText(message)
        self.start.setVisible(self.desktop_view is None and not self.device and self.board is not None)

    def _display_page(self, page, focus=None):
        rows = page["items"]
        self.offset = page["offset"]
        if not rows:
            empty = {"console": "No agent conversations in this project.", "running": "No running tasks.",
                     "queued": "No queued tasks.", "failed": "No failed work."}
            self._empty(empty.get(self.desktop_view, "No sessions on this worker." if self.device else
                                  "Start an agent to follow its work here."))
            if self.offset:
                self.offset = 0
                self.poll()
            return
        if self.rows == rows and not focus and self.range.property("total") == page["total"]:
            return
        self.rows = rows
        self.range.setProperty("total", page["total"])
        self.range.setText(f'{self.offset + 1}–{self.offset + len(rows)} of {page["total"]}')
        self.previous.setEnabled(self.offset > 0)
        self.next.setEnabled(self.offset + len(rows) < page["total"])
        self.pager.setVisible(self.offset > 0 or self.next.isEnabled())
        preferred = focus or self.current
        index = 0
        with C.QSignalBlocker(self.sessions):
            self.sessions.clear()
            for i, row in enumerate(rows):
                state = session_state(row)
                color = ACCENT if row.get("attention") else MINT if row["state"] != "closed" else "#91a4a4"
                item = W.QListWidgetItem(icon("agent" if row.get("chat") else "screen", color),
                                         f'{session_title(row)}\n{state}  ·  {row["id"][:8]}')
                item.setData(Qt.UserRole, row["id"])
                self.sessions.addItem(item)
                if row["id"] == preferred:
                    index = i
            self.sessions.setCurrentRow(index)
        self._choose()

    def _choose(self, *_):
        index = self.sessions.currentRow()
        if not 0 <= index < len(self.rows):
            return
        row = self.rows[index]
        heading = f"{session_title(row)}  ·  {session_state(row)}"
        if self.device:
            heading = f'{self.device["name"]}   /   {heading}'
        self.session_name.setText(heading)
        self.session_id.setText(row["id"])
        self.inspect.setVisible(self.device is None)
        if self.current != row["id"]:
            self.current = row["id"]
            if self.preferences is not None:
                self.preferences.setValue(self.selection_key, self.current)
                self.preferences.sync()
            self.stack.setCurrentWidget(self.session)
            self.session.set_session(self.remote if self.device else self.local, self.current,
                                     worker=self.device["name"] if self.device else None)

    def _inspect(self):
        if self.current and not self.device:
            self.leave("session", self.current)

    def _tab_changed(self, *_):
        if self.tabs.currentWidget() is self.agents:
            self.poll()

    def leave(self, action, key):
        self.route = (action, key)
        self.accept()

    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start()
        self._read_local()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def shutdown(self):
        if not self.closed:
            self.closed = True
            self.timer.stop()
            self.jobs.clear()
            for panel in (self.inbox, self.ci, self.session):
                panel.shutdown()

    def done(self, result):
        self.shutdown()
        super().done(result)
