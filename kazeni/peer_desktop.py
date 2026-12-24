"""View and explicitly control one coding desktop on a registered worker."""
import base64
from contextlib import ExitStack
import secrets
import time
from threading import Event, Lock

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from . import desktop_capture, desktop_stream, inputs, peers
from .controller import TASK_ID
from .workers import display_text

FRAME_LIMIT = desktop_capture.FRAME_LIMIT
FRAME_INTERVAL_MS = 1000
STREAM_INTERVAL_MS = 50
# The guest sends each character separately. Leave time for the worker and
# network round trips within the peer transport's ten-second deadline.
TEXT_LIMIT = 96
KEYS = (("Terminal", "super+ret"), ("Launcher", "super+spc"), ("Kitsu", "super+k"),
        ("Enter", "ret"), ("Escape", "esc"), ("Tab", "tab"), ("Backspace", "backspace"),
        ("Control+C", "ctrl+c"), ("Up", "up"), ("Down", "down"), ("Left", "left"), ("Right", "right"))


def decode_frame(encoded):
    if not isinstance(encoded, str) or len(encoded) > (FRAME_LIMIT + 2) // 3 * 4:
        raise ValueError("Invalid worker frame")
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise ValueError("Invalid worker frame") from None
    return decode_png(data)


def decode_png(data):
    desktop_capture.validate_png(data)
    frame = G.QImage.fromData(data, "PNG")
    if frame.isNull():
        raise ValueError("Invalid worker frame")
    return frame


class PeerDesktopConnection:
    def __init__(self, mission, peer_name, task_id, expected_fingerprint, expected_address):
        if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
            raise ValueError("Invalid session ID")
        self.entry = peers._worker(mission, peer_name)
        pin, address = self.entry["fingerprint"], peers._endpoint(self.entry)
        if ((expected_fingerprint is not None and pin != expected_fingerprint)
                or (expected_address is not None and address != expected_address)):
            raise PermissionError("Worker registration changed. Refresh its sessions to continue.")
        self.mission, self.name, self.task_id = mission, peer_name, task_id
        # A unique operator binds the lease to this viewer. Closing one
        # viewer must never release the lease of another peer or window.
        self.device = secrets.token_hex(12)
        self.closed = Event()
        self.input_lock = Lock()
        self.view_lock = Lock()
        self.may_hold_lease = False
        self.stream = ExitStack()
        self.socket = self.token = self.image = None
        self.streaming = None
        self.valid_until = 0

    def request(self, op, **params):
        reply = peers.call(self.mission, self.name,
                           dict(op=op, _device=self.device, _task=self.task_id, **params),
                           expected_entry=self.entry)
        if reply.get("ok") is False:
            raise ValueError(display_text(reply.get("error")) or "Worker rejected the request")
        return reply

    def legacy_view(self, reply):
        self.valid_until = 0
        started = time.monotonic()
        scopes = reply.get("scopes")
        if isinstance(scopes, list) and "view" not in scopes:
            return {"message": "The worker owner needs to grant this controller desktop viewing."}
        tasks = reply.get("tasks")
        task = next((row for row in tasks if isinstance(row, dict) and row.get("id") == self.task_id),
                    {}) if isinstance(tasks, list) else {}
        if task.get("standalone") is False or task.get("mode") != "coding":
            return {"message": "This session is unavailable as a standalone coding desktop."}
        if task.get("state") != "running":
            return {"message": "The coding desktop is no longer running."}
        if self.closed.is_set():
            return {}
        image = decode_frame(self.request("frame", task=self.task_id).get("png"))
        can_control = (task.get("standalone") is True and isinstance(scopes, list)
                       and "view" in scopes and "control" in scopes)
        self.valid_until = started + desktop_capture.FRESHNESS
        return {"image": image, "can_control": can_control, "control": task.get("control"),
                "valid_until": self.valid_until}

    def start_stream(self):
        deadline = time.monotonic() + peers.TIMEOUT
        secure = self.stream.enter_context(peers._connection(self.mission, self.name, self.entry, deadline))
        request = dict(op=desktop_stream.OP, task=self.task_id, _task=self.task_id, _device=self.device)
        peers._budget(secure, deadline)
        secure.sendall(peers._frame(request, peers.REQUEST_LIMIT))
        reply = peers._receive(secure, desktop_stream.METADATA_LIMIT, deadline)
        if reply.get("ok") is False:
            raise ValueError(display_text(reply.get("error")) or "Worker rejected the stream")
        token = reply.get("token")
        if (reply.get("ok") is not True or reply.get("version") != desktop_stream.VERSION
                or not isinstance(token, str) or len(token) != 32):
            raise ValueError("Invalid worker stream")
        self.socket, self.token = secure, token

    def stream_frame(self):
        peers._check_destination(self.mission, self.name, self.entry)
        started = time.monotonic()
        deadline = started + desktop_stream.IO_SECONDS
        peers._budget(self.socket, deadline)
        self.socket.sendall(b"\x01")
        reply = peers._receive(self.socket, desktop_stream.METADATA_LIMIT, deadline)
        if reply.get("ok") is False:
            raise ValueError(display_text(reply.get("error")) or "Worker ended the stream")
        size, age = reply.get("size"), reply.get("age_ms")
        if (type(size) is not int or not 0 <= size <= FRAME_LIMIT or type(age) is not int
                or not 0 <= age <= 60_000 or reply.get("control") not in ("free", "mine", "busy")
                or type(reply.get("can_control")) is not bool):
            raise ValueError("Invalid worker frame metadata")
        if size:
            self.image = decode_png(peers._read(self.socket, size, deadline))
        peers._check_destination(self.mission, self.name, self.entry)
        if self.closed.is_set():
            return {}
        # The request start conservatively includes time spent in transit and decoding.
        self.valid_until = started + desktop_capture.FRESHNESS - age / 1000 if self.image else 0
        return {"image": self.image, "streaming": True, "can_control": reply["can_control"],
                "control": reply["control"], "valid_until": self.valid_until}

    def stop_stream(self):
        self.socket = self.token = self.image = None
        self.valid_until = 0
        self.stream.close()

    def view(self):
        with self.view_lock:
            if self.closed.is_set():
                return {}
            try:
                if self.socket is None:
                    status = self.request("status")
                    supported = status.get("desktop_stream") == desktop_stream.VERSION
                    if not supported and (self.streaming or "desktop_stream" in status):
                        raise ValueError("The worker did not offer a compatible desktop stream")
                    self.streaming = supported
                    if not supported or "view" not in status.get("scopes", []):
                        return self.legacy_view(status)
                    if self.closed.is_set():
                        return {}
                    self.start_stream()
                return self.stream_frame() if not self.closed.is_set() else {}
            except Exception:
                self.stop_stream()
                raise

    def act(self, op, *, valid_until=None, **params):
        with self.input_lock:
            if self.closed.is_set():
                return
            if op != "release":
                expires = self.valid_until if valid_until is None else min(valid_until, self.valid_until)
                if expires <= time.monotonic() or (self.streaming and not self.token):
                    raise PermissionError("Wait for a fresh desktop frame")
                if self.streaming:
                    params["_live"] = self.token
            if op == "take":
                # Even a timed-out take may have reached the worker.
                self.may_hold_lease = True
            reply = self.request(op, task=self.task_id, **params)
            if reply.get("ok") is not True:
                raise ValueError("The worker did not confirm the action")
            if op == "release":
                self.may_hold_lease = False
            return reply

    def release_on_close(self):
        with self.view_lock:
            self.stop_stream()
        with self.input_lock:
            if self.may_hold_lease:
                try:
                    self.request("release", task=self.task_id)
                except (OSError, ValueError, LookupError):
                    # The worker's idle lease remains the disconnect fallback.
                    pass


class PeerDesktopDialog(W.QDialog):
    """A session-scoped viewer with one frame job and one input job at a time."""

    def __init__(self, parent, mission, peer_name, task_id, *, expected_fingerprint=None, expected_address=None):
        from .mission_ui import Desktop, label

        super().__init__(parent)
        self.setWindowTitle("Remote coding desktop")
        self.setWindowFlag(Qt.WindowMaximizeButtonHint)
        self.resize(920, 660)
        self.connection = None
        self.closing = self.polling = self.held = False
        self.generation = 0
        self.action = None
        self.can_control = False
        self.valid_until = 0
        self.rendered_image = None
        self.control_owner = None
        self.view_note = "Connecting to worker…"

        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(12)
        layout.addWidget(label(str(peer_name), "heading"))
        session = label(f"Session {task_id}", "muted", True)
        session.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(session)
        self.screen = Desktop()
        self.screen.setMinimumSize(320, 220)
        self.screen.setAccessibleName("Remote coding desktop capture")
        self.screen.message = "Waiting for a desktop frame…"
        self.screen.clicked.connect(lambda x, y: self.send_input("click", x=x, y=y))
        layout.addWidget(self.screen, 1)

        actions = W.QHBoxLayout()
        self.status = label("", "muted", True)
        actions.addWidget(self.status, 1)
        self.control_button = W.QPushButton("Take control", autoDefault=False, clicked=self.toggle_control)
        self.control_button.setToolTip("Temporarily send pointer and keyboard input to this guest")
        close = W.QPushButton("Close", autoDefault=False, clicked=self.reject)
        actions.addWidget(self.control_button)
        actions.addWidget(close)
        layout.addLayout(actions)

        self.controls = W.QWidget()
        controls = W.QHBoxLayout(self.controls)
        controls.setContentsMargins(0, 0, 0, 0)
        self.shortcut = W.QComboBox()
        self.shortcut.setAccessibleName("Guest shortcut")
        for title, key in KEYS:
            self.shortcut.addItem(title, key)
        send_key = W.QPushButton("Send key", autoDefault=False,
                                 clicked=lambda: self.send_input("key", key=self.shortcut.currentData()))
        self.text = W.QLineEdit(placeholderText="Text to type in the guest", maxLength=TEXT_LIMIT)
        self.text.setAccessibleName("Guest text")
        self.text.setToolTip(f"Up to {TEXT_LIMIT} US keyboard characters")
        self.text.returnPressed.connect(self.type_text)
        send_text = W.QPushButton("Type text", autoDefault=False, clicked=self.type_text)
        for widget in (self.shortcut, send_key, self.text, send_text):
            controls.addWidget(widget, 1 if widget is self.text else 0)
        layout.addWidget(self.controls)
        self.notice = label("", "muted", True)
        self.notice.hide()
        layout.addWidget(self.notice)

        self.timer = C.QTimer(self, singleShot=True)
        self.timer.timeout.connect(self.poll)
        self.frame_timer = C.QTimer(self, singleShot=True)
        self.frame_timer.timeout.connect(self.update_controls)
        self.finished.connect(self.stop)
        try:
            self.connection = PeerDesktopConnection(mission, peer_name, task_id,
                                                    expected_fingerprint, expected_address)
        except (OSError, LookupError, ValueError) as exc:
            self.view_note = str(exc)
            self.screen.message = "Worker unavailable"
        else:
            self.timer.start(0)
        self.update_controls()
        close.setFocus()

    def start_job(self, op, work):
        from .mission_ui import Job

        job = Job((op, self.generation), work)
        job.signals.done.connect(self.finish_job, Qt.QueuedConnection)
        C.QThreadPool.globalInstance().start(job)

    def poll(self):
        if (self.connection and not (self.closing or self.polling)
                and (not self.action or self.connection.streaming)):
            self.polling = True
            self.start_job("view", self.connection.view)

    def update_controls(self):
        recent = self.frame_timer.remainingTime() > 0
        self.screen.interactive = self.held and recent and self.control_owner == "mine" and not self.action
        self.screen.setCursor(Qt.CrossCursor if self.screen.interactive else Qt.ArrowCursor)
        self.controls.setVisible(self.held)
        self.controls.setEnabled(self.screen.interactive)
        if not self.held:
            self.text.clear()
        control_busy = self.control_owner == "busy"
        self.control_button.setText("Release control" if self.held else
                                    "Control in use" if control_busy else "Take control")
        self.control_button.setVisible(self.held or self.can_control)
        self.control_button.setEnabled(not self.action and (self.held or
                                       (self.can_control and recent and self.control_owner == "free")))
        if self.action == "take":
            status = "Requesting the worker’s input lease…"
        elif self.action == "release":
            status = "Releasing control…"
        elif not recent and not self.screen.frame.isNull():
            status = "Waiting for a fresh desktop frame…"
        elif self.held:
            status = "Control active · Releases after 60 seconds idle"
        else:
            status = "Viewing live desktop" if recent else self.view_note
        self.status.setText(status)

    @C.Slot(object, object, object)
    def finish_job(self, key, result, error):
        if self.closing:
            return
        op, generation = key
        if op == "view":
            self.polling = False
            if generation == self.generation:
                self.show_frame(result or {}, error)
        else:
            self.action = None
            if error:
                self.show_notice(error)
                if op != "release":
                    self.held = False
                    self.send_action("release")
            elif op == "take":
                self.held = True
            elif op == "type":
                self.text.clear()
        self.update_controls()
        if not self.polling and (not self.action or self.connection.streaming):
            interval = STREAM_INTERVAL_MS if result and result.get("streaming") else FRAME_INTERVAL_MS
            self.timer.start(interval if op == "view" else 0)

    def show_frame(self, view, error):
        image = view.get("image")
        self.can_control = view.get("can_control", False)
        self.control_owner = view.get("control")
        self.view_note = error or view.get("message", "Waiting for a desktop frame…")
        if image is not self.rendered_image:
            self.screen.frame = G.QPixmap.fromImage(image) if image is not None else G.QPixmap()
            self.rendered_image = image
            self.screen.update()
        self.valid_until = view.get("valid_until", 0)
        remaining = int((self.valid_until - time.monotonic()) * 1000)
        if self.screen.frame.isNull() or remaining <= 0:
            self.frame_timer.stop()
        else:
            self.frame_timer.start(remaining)
        self.screen.message = "Desktop unavailable"
        self.screen.update()
        if self.held and not self.action and (not self.can_control or self.control_owner != "mine"):
            self.held = False
            if self.control_owner in (None, "mine"):
                self.send_action("release")

    def show_notice(self, message):
        self.notice.setText(message)
        self.notice.setVisible(bool(message))

    def toggle_control(self):
        if self.control_button.isEnabled() and self.control_button.isVisible():
            self.show_notice("")
            if self.held:
                self.held = False
                self.send_action("release")
            elif self.frame_timer.remainingTime() > 0:
                self.send_action("take")

    def send_input(self, op, **params):
        if self.screen.interactive and self.frame_timer.remainingTime() > 0:
            self.show_notice("")
            self.send_action(op, **params)

    def type_text(self):
        text = self.text.text()
        if not text or not self.screen.interactive:
            return
        if not text.isascii():
            self.show_notice("Use US keyboard characters")
            return
        try:
            inputs.typing(text)
        except ValueError as exc:
            self.show_notice(str(exc))
            return
        self.send_input("type", text=text)

    def send_action(self, op, **params):
        connection = self.connection
        if connection and not (self.closing or self.action):
            if not connection.streaming:
                self.timer.stop()
            self.generation += 1
            self.action = op
            self.update_controls()
            valid_until = self.valid_until
            self.start_job(op, lambda: connection.act(op, valid_until=valid_until, **params))

    @C.Slot()
    def stop(self):
        if self.closing:
            return
        self.closing = True
        self.timer.stop()
        self.frame_timer.stop()
        self.screen.interactive = False
        self.screen.frame = G.QPixmap()
        self.rendered_image = None
        self.text.clear()
        if self.connection:
            self.connection.closed.set()
            C.QThreadPool.globalInstance().start(self.connection.release_on_close)
