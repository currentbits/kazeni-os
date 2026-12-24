"""Device-scoped access to a manual guest PTY."""
from dataclasses import dataclass
import secrets
import threading
import time

from . import coding
from .controller import TASK_ID
from .terminal_screen import TerminalScreen

ROWS, COLS = 24, 80
IDLE_SECONDS = 60
MAX_SESSIONS = 64
MAX_INPUT_BYTES = 4096


@dataclass
class _Session:
    mission: object
    project: tuple
    device: str
    task: str
    vm: tuple
    screen: TerminalScreen
    expires: float = 0


class TerminalService:
    def __init__(self):
        self._lock = threading.Lock()
        self._sessions = {}
        self._timer = None

    @staticmethod
    def _project(mission):
        return mission.repo, mission._owner.tasks

    @staticmethod
    def _target(mission, task):
        status = mission._owner.status(task)
        coding._terminal_access(mission._owner.path(task), status)
        identity = coding.terminal_identity(status)
        pid = identity[0]
        if type(pid) is not int or pid <= 0:
            raise ValueError("Wait for a running coding VM")
        return identity

    @staticmethod
    def _exchange(session, action, handle, data=b""):
        return session.mission.terminal(session.task, action, data=data, rows=ROWS,
                                        cols=COLS, session=handle, expected_vm=session.vm)

    def _discard(self, handle, session):
        self._sessions.pop(handle, None)
        try:
            if self._target(session.mission, session.task) == session.vm:
                self._exchange(session, "close", handle)
        except (OSError, LookupError, ValueError):
            # The guest also expires its PTY if the owner channel is unavailable.
            pass

    def _schedule(self):
        if self._sessions and self._timer is None:
            deadline = min(session.expires for session in self._sessions.values())
            timer = threading.Timer(max(0, deadline - time.monotonic()), self._expire)
            self._timer = timer
            timer.daemon = True
            timer.start()
        elif not self._sessions and self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _expire(self):
        with self._lock:
            if self._timer is not threading.current_thread():
                return
            self._timer = None
            self._expire_idle()
            self._schedule()

    def _expire_idle(self):
        now = time.monotonic()
        for handle, session in list(self._sessions.items()):
            if session.expires <= now:
                self._discard(handle, session)

    def revoke(self, device):
        """Close all current terminal sessions belonging to this device."""
        with self._lock:
            for handle, session in list(self._sessions.items()):
                if session.device == device:
                    self._discard(handle, session)
            self._schedule()

    def call(self, mission, device, task, action, handle, data):
        if not isinstance(task, str) or not TASK_ID.fullmatch(task):
            raise ValueError("Invalid terminal task")
        if action not in coding.TERMINAL_SESSION_ACTIONS:
            raise ValueError("Unknown terminal action")
        if not isinstance(handle, str) or (handle != "" if action == "open"
                                           else not coding.TERMINAL_SESSION.fullmatch(handle)):
            raise ValueError("Invalid terminal handle")
        if (not isinstance(data, str) or len(data) > MAX_INPUT_BYTES
                or (action != "write" and data)):
            raise ValueError("Terminal write requires at most 4096 input bytes")
        raw = data.encode("utf-8")
        if len(raw) > MAX_INPUT_BYTES:
            raise ValueError("Terminal write requires at most 4096 input bytes")

        with self._lock:
            try:
                return self._call(mission, device, task, action, handle, raw)
            finally:
                self._schedule()

    def _call(self, mission, device, task, action, handle, raw):
        self._expire_idle()
        project = self._project(mission)
        session = self._sessions.get(handle)
        if action != "open" and (session is None or (session.project, session.device, session.task)
                                 != (project, device, task)):
            raise PermissionError("Terminal session is unavailable")
        vm = self._target(mission, task)
        if session is not None and session.vm != vm:
            del self._sessions[handle]
            raise PermissionError("Terminal session is unavailable")
        if action == "open":
            if len(self._sessions) >= MAX_SESSIONS:
                raise ValueError("Too many terminal sessions")
            handle = secrets.token_hex(24)
            session = _Session(mission, project, device, task, vm, TerminalScreen(ROWS, COLS))
        try:
            reply = self._exchange(session, action, handle, raw)
            if not reply["ok"]:
                raise ValueError(reply["error"])
        except (OSError, ValueError):
            if action == "open":
                self._discard(handle, session)
            raise
        session.screen.feed(reply["output"])
        if reply["running"]:
            session.expires = time.monotonic() + IDLE_SECONDS
            self._sessions[handle] = session
        else:
            self._sessions.pop(handle, None)
        screen = "\n".join("".join(cell[0] for cell in row if cell is not None)
                           for row in session.screen.lines)
        grid = session.screen
        cursor = dict(x=min(grid.x, COLS - 1), y=grid.y) if grid.cursor_visible and reply["running"] else None
        return dict(handle=handle, screen=screen, running=reply["running"], cursor=cursor,
                    application=grid.application)
