"""Studio command runner and interactive shell for owner-controlled coding guests."""
from dataclasses import dataclass, field
from threading import Event

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from . import coding
from .agent_panel import clean, one_line
from .mission_ui import Job
from .studio_pty import GuestScreen, INPUT_LIMIT, OUTPUT_LIMIT as PTY_OUTPUT_LIMIT, POLL_MS
from .terminal_screen import TerminalScreen

HISTORY_LIMIT = 50
OUTPUT_LIMIT = 32 * 1024
TRANSCRIPT_LIMIT = 128 * 1024
TRANSCRIPT_LINES = 2000
_CANCELLED = object()


@dataclass
class _Session:
    identity: object = field(default_factory=object)
    history: list[str] = field(default_factory=list)
    position: int = 0
    draft: str = ""
    transcript: str = ""
    error: str = ""
    interactive: bool = False
    shell: TerminalScreen | None = None
    connected: bool = False
    running: bool = False
    open_requested: bool = False
    close_requested: bool = False
    shell_error: str = ""

    @property
    def command(self):
        return self.history[self.position] if self.position < len(self.history) else self.draft

    def append(self, text):
        text = (self.transcript + text)[-TRANSCRIPT_LIMIT:]
        self.transcript = "\n".join(text.split("\n")[-TRANSCRIPT_LINES:])


def _status(task):
    state = task["state"]
    if state == "closed":
        outcome = one_line(task.get("outcome"), 60)
        return f"Stopped · {outcome}" if outcome else "Stopped"
    if state == "running":
        if task.get("suspend_requested"):
            return "Suspending"
        if task.get("operator"):
            return "Remote operator has control"
        if task.get("paused"):
            return "Paused in Kitsu"
    return {"queued": "Queued", "provisioning": "Starting guest", "running": "Guest ready",
            "suspending": "Suspending", "suspended": "Suspended", "resuming": "Resuming guest",
            "exporting": "Exporting patch", "cleaning": "Stopping guest"}.get(state, "Guest unavailable")


class StudioTerminal(W.QWidget):
    new_session = C.Signal()

    def __init__(self, mission):
        super().__init__()
        self.mission = mission
        self.tasks = {}
        self.current = None
        self._selection = None
        self._rows = []
        self._sessions = {}
        self._jobs = {}
        self._closed = Event()
        self._shell_job = None
        self._shell_cancel = Event()
        self._keys = bytearray()
        self._poll_timer = C.QTimer(self, interval=POLL_MS)
        self._poll_timer.timeout.connect(self._step_shell)

        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        row = W.QHBoxLayout()
        self.sessions = W.QComboBox()
        self.sessions.setAccessibleName("Guest session")
        self.sessions.setPlaceholderText("Choose a guest session")
        self.sessions.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.sessions.setMinimumContentsLength(24)
        self.sessions.currentIndexChanged.connect(self._select)
        label = W.QLabel("&Guest session")
        label.setBuddy(self.sessions)
        row.addWidget(label)
        row.addWidget(self.sessions, 1)
        self.status = W.QLabel(textFormat=Qt.PlainText, objectName="studioMuted")
        self.status.setAccessibleName("Guest terminal status")
        row.addWidget(self.status)
        self.new_button = W.QPushButton("New session…")
        self.new_button.setAutoDefault(False)
        self.new_button.clicked.connect(self.new_session)
        row.addWidget(self.new_button)
        layout.addLayout(row)
        self._pages = W.QStackedWidget()
        layout.addWidget(self._pages, 1)

        commands = W.QWidget()
        self._pages.addWidget(commands)
        command_page = W.QVBoxLayout(commands)
        command_page.setContentsMargins(0, 0, 0, 0)
        command_page.setSpacing(8)
        tools = W.QHBoxLayout()
        tools.addWidget(W.QLabel("Command runner", objectName="studioMuted"))
        tools.addStretch()
        self.shell_button = W.QPushButton("Open interactive shell", objectName="primary")
        self.shell_button.setAutoDefault(False)
        self.shell_button.clicked.connect(self.open_shell)
        tools.addWidget(self.shell_button)
        command_page.addLayout(tools)
        self.output = W.QPlainTextEdit(objectName="studioEditor", readOnly=True)
        self.output.setAccessibleName("Guest command output")
        self.output.setLineWrapMode(W.QPlainTextEdit.NoWrap)
        command_page.addWidget(self.output, 1)

        entry = W.QHBoxLayout()
        self.command = W.QLineEdit(placeholderText="Enter a command to run in the guest")
        self.command.setAccessibleName("Guest command")
        self.command.setToolTip("Up and Down recall commands from this session.")
        self.command.installEventFilter(self)
        self.command.textChanged.connect(self._update_run_button)
        self.command.textEdited.connect(self._edit)
        self.command.returnPressed.connect(self.execute)
        entry.addWidget(self.command, 1)
        self.run_button = W.QPushButton("Run in guest")
        self.run_button.setAutoDefault(False)
        self.run_button.clicked.connect(self.execute)
        entry.addWidget(self.run_button)
        command_page.addLayout(entry)
        self.error = W.QLabel(textFormat=Qt.PlainText, objectName="studioError", wordWrap=True)
        self.error.setAccessibleName("Guest command validation")
        command_page.addWidget(self.error)

        self._shell_page = W.QWidget()
        self._pages.addWidget(self._shell_page)
        shell_page = W.QVBoxLayout(self._shell_page)
        shell_page.setContentsMargins(0, 0, 0, 0)
        shell_page.setSpacing(8)
        shell_tools = W.QHBoxLayout()
        self.shell_status = W.QLabel("Guest shell", textFormat=Qt.PlainText, objectName="studioMuted")
        self.shell_status.setAccessibleName("Interactive shell status")
        shell_tools.addWidget(self.shell_status, 1)
        self.reconnect_button = W.QPushButton("Reconnect shell", objectName="primary")
        self.reconnect_button.setAutoDefault(False)
        self.reconnect_button.clicked.connect(self.open_shell)
        shell_tools.addWidget(self.reconnect_button)
        self.command_button = W.QPushButton("Command runner")
        self.command_button.setAutoDefault(False)
        self.command_button.clicked.connect(self._show_commands)
        shell_tools.addWidget(self.command_button)
        self.end_button = W.QPushButton("End shell")
        self.end_button.setAutoDefault(False)
        self.end_button.clicked.connect(self._end_shell)
        shell_tools.addWidget(self.end_button)
        shell_page.addLayout(shell_tools)
        self.screen = GuestScreen()
        self.screen.setPlaceholderText("Guest shell output appears here.")
        self.screen.keystrokes.connect(self._queue_keys)
        shell_page.addWidget(self.screen, 1)
        self.shell_error = W.QLabel(textFormat=Qt.PlainText, objectName="studioError", wordWrap=True)
        shell_page.addWidget(self.shell_error)
        hint = W.QLabel("Ctrl+C interrupts · Ctrl+Shift+C copies · Ctrl+Shift+V pastes",
                        objectName="studioMuted", wordWrap=True)
        shell_page.addWidget(hint)
        self._update_controls()

    def update_tasks(self, tasks):
        if self._closed.is_set():
            return
        self.tasks = {task["id"]: task for task in tasks if task.get("mode") == "coding"
                      and not (task.get("agent") or task.get("fleet_id") or task.get("delegated_from"))}
        self._sessions = {key: value for key, value in self._sessions.items() if key in self.tasks}
        rows = [(key, f"{one_line(task.get('title'), 80) or 'Coding session'}  ·  {key[:12]}")
                for key, task in self.tasks.items()]
        selected = self._selection if self._selection in self.tasks else self.current
        if self._rows != rows:
            self._rows = rows
            with C.QSignalBlocker(self.sessions):
                self.sessions.clear()
                for key, title in rows:
                    self.sessions.addItem(title, key)
                index = self.sessions.findData(selected) if selected in self.tasks else 0
                self.sessions.setCurrentIndex(index if rows else -1)
        self._show_selection()

    def focus_session(self, task_id):
        if self._closed.is_set():
            return
        index = self.sessions.findData(task_id)
        if index < 0:
            self._selection = task_id
            return
        self.sessions.setCurrentIndex(index)
        self._selection = None
        if self._sessions[task_id].interactive:
            self.screen.setFocus()
        elif self.command.isEnabled():
            self.command.setFocus()

    def shutdown(self):
        self._closed.set()
        self._shell_cancel.set()
        self._keys.clear()
        self._poll_timer.stop()
        self.tasks.clear()
        self._rows.clear()
        self._selection = None
        self._sessions.clear()
        self._jobs.clear()
        self.sessions.clear()
        self.new_button.setEnabled(False)
        self._show_selection()

    def _select(self, *_):
        self._selection = None
        self._show_selection()

    def _show_selection(self):
        key = self.sessions.currentData()
        if key == self._selection:
            self._selection = None
        if key != self.current:
            self._drop_pending_input()
            self.current = key
            session = self._sessions.setdefault(key, _Session()) if key is not None else None
            self.command.setText(session.command if session else "")
            self._show_output()
        self._update_controls()

    def _ready(self):
        task = self.tasks.get(self.current)
        return bool(task and task["state"] == "running"
                    and not (task.get("paused") or task.get("operator") or task.get("suspend_requested")))

    def _update_controls(self):
        task = self.tasks.get(self.current)
        ready = self._ready()
        self.sessions.setEnabled(bool(self.tasks))
        self.command.setEnabled(ready)
        status = _status(task) if task else ""
        if ready and self.current in self._jobs:
            status = "Running command…"
        self.status.setText(status)
        self.output.setPlaceholderText("Guest command output appears here." if task
                                       else "Start a manual coding session to run commands in a guest.")
        self._show_error()
        self._update_run_button()
        self._update_shell()

    def _update_run_button(self, *_):
        self.run_button.setEnabled(self._ready() and self.current not in self._jobs and
                                   bool(self.command.text().strip()))

    def showEvent(self, event):
        super().showEvent(event)
        self._update_shell()

    def hideEvent(self, event):
        self._drop_pending_input()
        self._poll_timer.stop()
        self.screen.accept_input = False
        super().hideEvent(event)

    def _drop_pending_input(self):
        self._keys.clear()
        self._shell_cancel.set()
        session = self._sessions.get(self.current)
        if session is not None:
            session.open_requested = False

    def _shell_available(self):
        return (not self._closed.is_set() and self.isVisible() and not self.window().isMinimized()
                and self._ready())

    def _update_shell(self):
        session = self._sessions.get(self.current)
        interactive = bool(session and session.interactive)
        self._pages.setCurrentIndex(int(interactive))
        self.shell_button.setEnabled(self._ready())
        self.shell_button.setText("Return to interactive shell" if session and session.running
                                  else "Open interactive shell")
        model = session.shell if interactive else None
        if self.screen.model is not model:
            self.screen.update_screen(model)
        available = interactive and self._shell_available()
        self.screen.accept_input = available and session.connected and not session.close_requested
        if not available:
            self._drop_pending_input()
            self._poll_timer.stop()
        elif session.connected or session.open_requested:
            if not self._poll_timer.isActive():
                self._poll_timer.start()
        else:
            self._poll_timer.stop()
        if not interactive:
            return
        opening = self._shell_job is not None and self._shell_job.key[:3] == (self.current, session.identity, "open")
        self.reconnect_button.setVisible(not (session.connected or opening or session.open_requested))
        self.reconnect_button.setEnabled(available and not session.close_requested)
        self.reconnect_button.setText("Reconnect shell" if session.running or session.shell_error else "Open shell")
        self.end_button.setVisible(session.running)
        self.end_button.setEnabled(available and not session.close_requested)
        if session.close_requested:
            status = "Ending guest shell…"
        elif opening or session.open_requested:
            status = "Opening guest shell…"
        elif session.connected:
            status = "Interactive Bash" if available else "Guest shell on hold"
        elif session.shell_error:
            status = "Guest shell disconnected"
        else:
            status = "Guest shell ended"
        self.shell_status.setText(status)
        self.shell_error.setText(session.shell_error)
        self.shell_error.setVisible(bool(session.shell_error))

    def open_shell(self):
        if not self._shell_available():
            return
        session = self._sessions[self.current]
        session.interactive = True
        if not session.connected and not session.close_requested:
            session.open_requested = True
        self._update_shell()
        self.screen.setFocus()
        self._step_shell()

    def _show_commands(self):
        self._drop_pending_input()
        self._sessions[self.current].interactive = False
        self._update_shell()
        if self.command.isEnabled():
            self.command.setFocus()

    def _end_shell(self):
        if not self.end_button.isEnabled():
            return
        self._drop_pending_input()
        self._sessions[self.current].close_requested = True
        self._update_shell()
        self._step_shell()

    def _queue_keys(self, data):
        if not (self.screen.accept_input and self._shell_available()):
            return
        if len(self._keys) + len(data) > INPUT_LIMIT:
            if data != b"\x03":
                return
            self._keys.clear()
        self._keys.extend(data)
        self._step_shell()

    def _step_shell(self):
        if self._closed.is_set() or self._shell_job is not None:
            return
        for key, session in self._sessions.items():
            if session.close_requested:
                self._shell_rpc(key, session, "close")
                return
        if not self._shell_available():
            self._drop_pending_input()
            return
        key, session = self.current, self._sessions[self.current]
        if not session.interactive:
            return
        dimensions = self.screen.geometry_cells()
        if session.open_requested:
            session.open_requested = False
            if session.shell is None or not (session.running or session.shell_error):
                session.shell = TerminalScreen(*dimensions)
            self._shell_rpc(key, session, "open", dimensions)
        elif session.connected:
            if self._keys:
                data = bytes(self._keys)
                self._keys.clear()
                self._shell_rpc(key, session, "write", dimensions, data)
            elif dimensions != (session.shell.rows, session.shell.cols):
                self._shell_rpc(key, session, "resize", dimensions)
            else:
                self._shell_rpc(key, session, "poll", dimensions)

    def _shell_rpc(self, key, session, action, dimensions=(24, 80), data=b""):
        mission = self.mission
        rows, cols = dimensions
        cancelled = self._shell_cancel = Event()

        def work():
            if action != "close" and cancelled.is_set():
                return _CANCELLED
            return mission.terminal(key, action, data=data, rows=rows, cols=cols)

        job = Job((key, session.identity, action, dimensions), work)
        job.signals.done.connect(self._shell_completed, Qt.QueuedConnection)
        self._shell_job = job
        self._update_shell()
        C.QThreadPool.globalInstance().start(job)

    @C.Slot(object, object, object)
    def _shell_completed(self, request, reply, error):
        self._shell_job = None
        if self._closed.is_set():
            return
        key, identity, action, dimensions = request
        session = self._sessions.get(key)
        if session is None or session.identity is not identity or reply is _CANCELLED:
            self._update_shell()
            if any(other.close_requested for other in self._sessions.values()):
                self._step_shell()
            return
        valid = (isinstance(reply, dict) and reply.get("ok") is True
                 and isinstance(reply.get("output"), bytes) and type(reply.get("running")) is bool)
        if action == "close":
            session.close_requested = False
        if valid:
            session.connected = session.running = reply["running"]
            session.shell_error = ""
            if action in ("resize", "open"):
                session.shell.resize(*dimensions)
            session.shell.feed(reply["output"][:PTY_OUTPUT_LIMIT])
            if key == self.current and session.interactive and (
                    reply["output"] or action in ("resize", "open")):
                self.screen.update_screen(session.shell)
        else:
            session.connected = False
            session.shell_error = one_line(error or "Invalid guest shell response")
        if key == self.current and not session.connected:
            self._keys.clear()
        self._update_shell()
        if any(other.close_requested for other in self._sessions.values()):
            self._step_shell()

    def _show_output(self):
        session = self._sessions.get(self.current)
        self.output.setPlainText(session.transcript if session else "")
        self.output.moveCursor(G.QTextCursor.End)

    def _show_error(self):
        session = self._sessions.get(self.current)
        error = session.error if session else ""
        self.error.setText(error)
        self.error.setVisible(bool(error))

    def _edit(self, text):
        session = self._sessions.get(self.current)
        if session is not None:
            session.draft = text
            session.position = len(session.history)
            session.error = ""
            self._show_error()

    def eventFilter(self, source, event):
        if (source is self.command and event.type() == C.QEvent.KeyPress
                and event.modifiers() == Qt.NoModifier and event.key() in (Qt.Key_Up, Qt.Key_Down)):
            session = self._sessions.get(self.current)
            if session is not None:
                delta = -1 if event.key() == Qt.Key_Up else 1
                session.position = max(0, min(len(session.history), session.position + delta))
                session.error = ""
                self._show_error()
                self.command.setText(session.command)
            return True
        return super().eventFilter(source, event)

    def execute(self):
        if not self.run_button.isEnabled():
            return
        key = self.current
        session = self._sessions[key]
        command = self.command.text()
        try:
            coding.validate("exec", {"command": command})
        except ValueError as exc:
            session.error = one_line(exc)
            self._show_error()
            return
        if not session.history or session.history[-1] != command:
            session.history = (session.history + [command])[-HISTORY_LIMIT:]
        session.position = len(session.history)
        session.draft = session.error = ""
        session.append(f"$ {clean(command, 16384)}\n")
        self.command.clear()
        self._show_output()

        mission, closed = self.mission, self._closed

        def work():
            if not closed.is_set():
                return mission.execute(key, command)

        job = Job((key, session.identity), work)
        job.signals.done.connect(self._completed, Qt.QueuedConnection)
        self._jobs[key] = job
        self._update_controls()
        C.QThreadPool.globalInstance().start(job)

    @C.Slot(object, object, object)
    def _completed(self, request, reply, error):
        if self._closed.is_set():
            return
        key, identity = request
        self._jobs.pop(key, None)
        session = self._sessions.get(key)
        if session is not None and session.identity is identity:
            if error is not None:
                session.append(f"Error · {one_line(error)}\n\n")
            elif (isinstance(reply, dict) and reply.get("ok") is True
                  and isinstance(reply.get("output"), str) and type(reply.get("exit_code")) is int):
                output = clean(reply["output"], OUTPUT_LIMIT)
                session.append((output.removesuffix("\n") + "\n" if output else "") +
                               f"Exit {reply['exit_code']}\n\n")
            else:
                session.append("Error · Invalid guest command response\n\n")
            if self.current == key:
                self._show_output()
        self._update_controls()
