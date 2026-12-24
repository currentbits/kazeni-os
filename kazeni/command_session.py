"""Session detail for the Agent Command Centre: a live read-only desktop beside the conversation.

The panel talks only to the Studio service it is given. It reads with the
``conversation`` and ``preview`` operations and writes only through ``reply``,
and only when the owner presses Send. Every result can come from a guest model
or a remote worker, so text is validated, bounded and shown as plain text, and
frames must be a bounded PNG. Results that arrive after the source or selection
changed are discarded, and drafts and frames never cross sessions.
"""
import base64
import binascii
import re
import time

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from . import remote_chat
from .agent_panel import clean, one_line
from .conversation import LIMIT

PEACH, MINT, BG, PANEL = "#ffb17a", "#92d8bd", "#131a1c", "#192325"
INK, MUTED, EDGE, RED = "#f7f2e7", "#a9b8b8", "#2b393b", "#f28e86"
SESSION_ID = re.compile(r"[0-9a-f]{24}")
CHAT_INTERVAL = 2500
CHAT_RETRY = 8000
FRAME_INTERVAL = 1000
FRAME_RETRY = 5000
FRAME_STALE = 10
MAX_PNG = 5 * 1024 * 1024
MAX_SIDE = 8192
MAX_PIXELS = 40_000_000
WIDE = 760
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
TERMINAL = remote_chat.TERMINAL
STATES = {
    "starting": ("Starting", "mint"), "waiting": ("Waiting", "mint"), "thinking": ("Thinking", "mint"),
    "question": ("Needs your reply", "peach"), "working": ("Working", "mint"),
    "approval": ("Approval needed", "peach"), "paused": ("Paused", "peach"),
    "retrying": ("Retrying provider", "peach"), "suspended": ("Suspended", "peach"),
    "finished": ("Finished", "mint"), "failed": ("Failed", "red"), "stopped": ("Stopped", "muted"),
    "closed": ("Closed", "muted"),
}
KINDS = {"partial": "Agent · streaming", "prompt": "Task", "message": "Agent", "question": "Question", "owner": "You", "finish": "Finished"}

STYLE = f"""
QWidget#commandSession {{background:{BG}}}
#commandSession QLabel, #commandSession QWidget#sessionRow, #commandSession QWidget#sessionComposer {{
    background:transparent}}
#commandSession QScrollArea#sessionScroll, #commandSession QWidget#sessionBody {{background:{BG}; border:none}}
#commandSession QFrame#sessionCard {{background:{PANEL}; border:1px solid {EDGE}; border-radius:10px}}
#commandSession QLabel#sessionSection {{color:#94a5a7; letter-spacing:1.2px; font-size:11px; font-weight:750}}
#commandSession QLabel#sessionMuted {{color:{MUTED}; font-size:12px}}
#commandSession QLabel#sessionNotice {{color:{MUTED}; font-size:12px; background:#162022;
    border:1px solid {EDGE}; border-radius:7px; padding:6px 9px}}
#commandSession QLabel#sessionError {{color:#ffc3a0; font-size:12px; background:#2a201c;
    border:1px solid #5a3f31; border-radius:7px; padding:6px 9px}}
#commandSession QLabel#sessionState {{border-radius:9px; padding:2px 9px; font-size:12px; font-weight:750;
    color:{MINT}; background:#1b2b29; border:1px solid #304743}}
#commandSession QLabel#sessionState[tone="peach"] {{color:{PEACH}; background:#2e241e; border-color:#5a4132}}
#commandSession QLabel#sessionState[tone="red"] {{color:{RED}; background:#2d1f1e; border-color:#5b3634}}
#commandSession QLabel#sessionState[tone="muted"] {{color:{MUTED}; background:#1c2628; border-color:{EDGE}}}
#commandSession QScrollArea#sessionThread {{background:#121a1c; border:1px solid #243133; border-radius:8px}}
#commandSession QWidget#sessionThreadBody {{background:#121a1c}}
#commandSession QFrame#bubble {{background:#1d2a2c; border:1px solid #2a3a3c; border-radius:9px}}
#commandSession QFrame#bubble[kind="owner"] {{background:#2c241f; border-color:#4b3a2f}}
#commandSession QFrame#bubble[kind="question"] {{background:#2a2420; border-color:{PEACH}}}
#commandSession QFrame#bubble[kind="finish"] {{background:#18292a; border-color:#355a52}}
#commandSession QFrame#bubble[kind="prompt"] {{background:#172123; border-color:#2b393b; border-style:dashed}}
#commandSession QLabel#bubbleWho {{color:#94a5a7; font-size:10px; font-weight:800; letter-spacing:1.1px}}
#commandSession QLabel#bubbleWho[kind="owner"], #commandSession QLabel#bubbleWho[kind="question"] {{color:{PEACH}}}
#commandSession QLabel#bubbleWho[kind="finish"] {{color:{MINT}}}
#commandSession QLabel#bubbleText {{color:{INK}; font-size:13px}}
#commandSession QWidget#sessionScreen {{background:#0d1314; border:1px solid #243133; border-radius:8px}}
#commandSession QPlainTextEdit#sessionEntry {{background:#121b1d; color:{INK}; border:1px solid #38484a;
    border-radius:8px; padding:6px 8px; font-size:13px}}
#commandSession QPlainTextEdit#sessionEntry:focus {{border-color:{MINT}}}
#commandSession QPushButton {{background:#202b2d; border:1px solid #38484a; border-radius:6px;
    padding:4px 11px; min-height:16px; font-size:12px; font-weight:650}}
#commandSession QPushButton:hover {{background:#2a383a; border-color:#52676a}}
#commandSession QPushButton:focus {{border-color:{MINT}}}
#commandSession QPushButton:checked {{color:{PEACH}; border-color:{PEACH}; background:#322a24}}
#commandSession QPushButton:disabled {{background:#1b2426; color:#7d8c8d; border-color:{EDGE}}}
#commandSession QPushButton#sessionSend {{background:{PEACH}; border-color:{PEACH}; color:#271d19; font-weight:800}}
#commandSession QPushButton#sessionSend:hover {{background:#ffc398; border-color:#ffc398}}
#commandSession QPushButton#sessionSend:disabled {{background:#1b2426; color:#7d8c8d; border-color:{EDGE}}}
"""


def _allowed(service, name, session):
    """True when the pinned service exposes and permits ``name`` for exactly this session."""
    spec = (getattr(service, "specs", None) or {}).get(name)
    if not isinstance(spec, dict):
        return False
    permitted = getattr(service, "permitted", None)
    if callable(permitted):
        try:
            if not permitted(name):
                return False
        except Exception:
            return False
    field = (spec.get("required") or {}).get("session")
    if not isinstance(field, dict):
        return False
    if "const" in field and field["const"] != session:
        return False
    pattern = field.get("pattern")
    try:
        return not pattern or bool(re.search(pattern, session))
    except (re.error, TypeError):
        return False


def _reason(exc, subject):
    text = one_line(exc, 240) or exc.__class__.__name__
    if isinstance(exc, PermissionError):
        return f"This connection does not allow {subject}. {text}"
    if isinstance(exc, LookupError):
        return f"Session not found. {text}"
    if isinstance(exc, OSError):
        return f"Could not reach {subject}. {text}"
    return text


def _short(turn):
    return turn[:8] if turn else ""


def decode_frame(result):
    """Validate one ``preview`` result. Returns (captured_at, QImage) or None while pending."""
    if not isinstance(result, dict):
        raise ValueError("The desktop returned an invalid frame")
    if result.get("pending") is True:
        return None
    data, captured = result.get("data"), result.get("captured_at")
    if (result.get("pending") is not False or result.get("mime_type") != "image/png" or not isinstance(data, str)
            or type(captured) not in (int, float) or not captured > 0
            or len(data) > (MAX_PNG + 2) // 3 * 4):
        raise ValueError("The desktop returned an invalid frame")
    try:
        png = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("The desktop returned an invalid frame") from None
    if len(png) > MAX_PNG or not png.startswith(PNG_MAGIC):
        raise ValueError("The desktop returned an invalid frame")
    buffer = C.QBuffer()
    buffer.setData(C.QByteArray(png))
    buffer.open(C.QIODevice.ReadOnly)
    reader = G.QImageReader(buffer, b"png")
    reader.setDecideFormatFromContent(False)
    size = reader.size()
    if (not size.isValid() or not 0 < size.width() <= MAX_SIDE or not 0 < size.height() <= MAX_SIDE
            or size.width() * size.height() > MAX_PIXELS):
        raise ValueError("The desktop frame is too large")
    image = reader.read()
    if image.isNull():
        raise ValueError("The desktop returned an invalid frame")
    return float(captured), image


def read_conversation(result):
    """Allowlist a ``conversation`` result, whether it came from this host or a worker."""
    if not isinstance(result, dict):
        raise ValueError("The session returned an invalid conversation")
    try:
        view = remote_chat.view(result)
    except ValueError:
        raise ValueError("The session returned an invalid conversation") from None
    return dict(view, prompt=remote_chat._text(result.get("prompt")))


class _Signals(C.QObject):
    done = C.Signal(object, object, object)


class ServiceCall(C.QRunnable):
    """Run one blocking service call off the event thread."""
    def __init__(self, key, service, name, arguments):
        super().__init__()
        self.key, self.service, self.name, self.arguments = key, service, name, arguments
        self.signals = _Signals()

    def run(self):
        try:
            result = self.service.call(self.name, self.arguments)[0]
        except Exception as exc:
            self.signals.done.emit(self.key, None, exc)
        else:
            self.signals.done.emit(self.key, result, None)


class Screen(W.QWidget):
    """Paint the latest read-only frame at its own aspect ratio, or a short message."""
    def __init__(self):
        super().__init__(objectName="sessionScreen")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setMinimumSize(240, 150)
        self.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Expanding)
        self.image = G.QImage()
        self.message = ""
        self.dim = False

    def show_frame(self, image=None, message="", dim=False):
        self.image = image if image is not None else G.QImage()
        self.message, self.dim = message, dim
        self.setAccessibleName("Read-only guest desktop" if not self.image.isNull() else message)
        self.update()

    def heightForWidth(self, width):
        return max(150, min(260, width * 10 // 16))

    def hasHeightForWidth(self):
        return True

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = G.QPainter(self)
        if self.image.isNull():
            painter.setPen(G.QColor(MUTED))
            painter.drawText(self.rect().adjusted(18, 12, -18, -12), Qt.AlignCenter | Qt.TextWordWrap, self.message)
            return
        painter.setRenderHint(G.QPainter.SmoothPixmapTransform)
        area = self.rect().adjusted(5, 5, -5, -5)
        bounds = C.QRect(C.QPoint(), self.image.size().scaled(area.size(), Qt.KeepAspectRatio))
        bounds.moveCenter(area.center())
        painter.drawImage(bounds, self.image)
        if self.dim:
            painter.fillRect(bounds, G.QColor(13, 19, 20, 120))
        if self.message:
            painter.setPen(G.QColor(INK))
            painter.drawText(bounds.adjusted(10, 10, -10, -10), Qt.AlignRight | Qt.AlignBottom, self.message)


def _card():
    frame = W.QFrame(objectName="sessionCard")
    layout = W.QVBoxLayout(frame)
    layout.setContentsMargins(12, 11, 12, 12)
    layout.setSpacing(8)
    return frame, layout


def _label(text="", name="sessionMuted", wrap=True):
    label = W.QLabel(text, objectName=name, textFormat=Qt.PlainText, wordWrap=wrap)
    return label


class Bubble(W.QFrame):
    def __init__(self, kind, text):
        super().__init__(objectName="bubble")
        self.kind = kind
        self.setProperty("kind", kind)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(10, 7, 10, 8)
        layout.setSpacing(3)
        who = _label(KINDS.get(kind, "Agent").upper(), "bubbleWho", wrap=False)
        who.setProperty("kind", kind)
        self.body = _label(clean(text, 8192, 160) or "(empty)", "bubbleText")
        self.body.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        self.body.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Preferred)
        self.body.setMinimumWidth(120)
        self.setAccessibleName(f"{KINDS.get(kind, 'Agent')}: {one_line(text, 160)}")
        layout.addWidget(who)
        layout.addWidget(self.body)


class SessionPanel(W.QWidget):
    """Live desktop and conversation for one selected Studio session."""
    changed = C.Signal()
    reply_queued = C.Signal(str, str)
    state_changed = C.Signal(str)

    def __init__(self, parent=None, *, library=False):
        super().__init__(parent, objectName="commandSession")
        self.library = library
        self.setAttribute(Qt.WA_StyledBackground)
        self.setStyleSheet(STYLE)
        self.service = self.session = self.worker = self.key = None
        self.generation = 0
        self.closed = False
        self.can_chat = self.can_reply = self.can_preview = False
        self.chat = None
        self.chat_note = ""
        self.turn = self.sent_turn = None
        self.stamp = None
        self.drafts = {}
        self.watching = set()
        self.paused = False
        self.frame_at = 0.0
        self.frame_error = ""
        self.jobs = {}
        self.again = set()
        self.pool = C.QThreadPool.globalInstance()
        self._window = None
        self.compose_note = ""
        self.chat_timer = C.QTimer(self, interval=CHAT_INTERVAL, timeout=self.poll_conversation)
        self.frame_timer = C.QTimer(self, interval=FRAME_INTERVAL, timeout=self.poll_frame)
        self._build()
        self._render_empty("Select a session to see its desktop and conversation.")

    # Layout ---------------------------------------------------------------------------------
    def _build(self):
        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = W.QScrollArea(objectName="sessionScroll", widgetResizable=True)
        self.scroll.setFrameShape(W.QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        outer.addWidget(self.scroll)
        self.body = W.QWidget(objectName="sessionBody")
        self.split = W.QBoxLayout(W.QBoxLayout.TopToBottom, self.body)
        self.split.setContentsMargins(0, 0, 0, 0)
        self.split.setSpacing(10)
        self.scroll.setWidget(self.body)

        self.desk, desk = _card()
        head = W.QHBoxLayout()
        head.setSpacing(6)
        head.addWidget(_label("LIVE DESKTOP", "sessionSection", wrap=False))
        self.desk_state = _label("Off", wrap=False)
        head.addWidget(self.desk_state, 1)
        self.pause_button = W.QPushButton("Pause", clicked=self.toggle_pause)
        self.pause_button.setToolTip("Pause or resume the read-only capture")
        self.watch_button = W.QPushButton("Watch", checkable=True, toggled=self.set_watching)
        self.watch_button.setToolTip("Request read-only frames from this session while it is on screen")
        self.watch_button.setAccessibleName("Watch the live desktop")
        for button in (self.pause_button, self.watch_button):
            button.setAutoDefault(False)
            head.addWidget(button)
        desk.addLayout(head)
        self.desk_hint = _label()
        desk.addWidget(self.desk_hint)
        self.screen = Screen()
        desk.addWidget(self.screen, 1)

        self.talk, talk = _card()
        self.talk.setMinimumWidth(330)
        head = W.QHBoxLayout()
        head.setSpacing(7)
        self.state = _label("", "sessionState", wrap=False)
        self.state.setAccessibleName("Conversation state")
        head.addWidget(self.state)
        self.progress = _label("", wrap=False)
        head.addWidget(self.progress, 1)
        self.refresh_button = W.QPushButton("Refresh", clicked=self.refresh)
        self.refresh_button.setToolTip("Read the conversation and desktop again")
        self.refresh_button.setAutoDefault(False)
        head.addWidget(self.refresh_button)
        talk.addLayout(head)
        self.error = _label("", "sessionError")
        self.error.hide()
        talk.addWidget(self.error)

        self.thread = W.QScrollArea(objectName="sessionThread", widgetResizable=True)
        self.thread.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.thread.setMinimumHeight(150)
        self.thread.setAccessibleName("Conversation history")
        holder = W.QWidget(objectName="sessionThreadBody")
        self.lines = W.QVBoxLayout(holder)
        self.lines.setContentsMargins(9, 9, 9, 9)
        self.lines.setSpacing(7)
        self.lines.addStretch(1)
        self.empty = _label("", "sessionMuted")
        self.empty.setAlignment(Qt.AlignCenter)
        self.lines.addWidget(self.empty)
        self.thread.setWidget(holder)
        self.follow = True
        bar = self.thread.verticalScrollBar()
        bar.rangeChanged.connect(lambda _low, high: self.follow and bar.setValue(high))
        bar.valueChanged.connect(lambda value: setattr(self, "follow", value >= bar.maximum() - 24))
        talk.addWidget(self.thread, 1)

        self.notice = _label("", "sessionNotice")
        self.notice.hide()
        talk.addWidget(self.notice)
        self.composer = W.QWidget(objectName="sessionComposer")
        compose = W.QVBoxLayout(self.composer)
        compose.setContentsMargins(0, 0, 0, 0)
        compose.setSpacing(5)
        self.target = _label("", wrap=True)
        compose.addWidget(self.target)
        self.entry = W.QPlainTextEdit(objectName="sessionEntry", placeholderText="Reply to this turn…")
        self.entry.setAccessibleName("Reply to the agent")
        self.entry.setTabChangesFocus(True)
        self.entry.setFixedHeight(66)
        self.entry.textChanged.connect(self.validate)
        compose.addWidget(self.entry)
        row = W.QHBoxLayout()
        self.hint = _label("")
        row.addWidget(self.hint, 1)
        self.count = _label("", wrap=False)
        row.addWidget(self.count)
        self.send = W.QPushButton("Send", objectName="sessionSend", clicked=self.submit)
        self.send.setToolTip("Queue this message for the selected turn  ·  Ctrl+Enter")
        self.send.setAutoDefault(False)
        row.addWidget(self.send)
        compose.addLayout(row)
        talk.addWidget(self.composer)
        G.QShortcut(G.QKeySequence("Ctrl+Return"), self.entry, self.submit, context=Qt.WidgetShortcut)
        G.QShortcut(G.QKeySequence("Ctrl+Enter"), self.entry, self.submit, context=Qt.WidgetShortcut)

        self.split.addWidget(self.desk)
        self.desk.setHidden(self.library)
        self.split.addWidget(self.talk)
        self.relayout()

    def relayout(self):
        watching = self.key in self.watching and self.can_preview
        wide = watching and self.width() >= WIDE
        self.split.setDirection(W.QBoxLayout.LeftToRight if wide else W.QBoxLayout.TopToBottom)
        self.screen.setVisible(watching)
        self.desk.setSizePolicy(W.QSizePolicy.Preferred,
                                W.QSizePolicy.Expanding if wide else W.QSizePolicy.Maximum)
        self.split.setStretchFactor(self.desk, 11 if wide else 0)
        self.split.setStretchFactor(self.talk, 9 if wide else 1)
        self.talk.setMinimumHeight(400 if wide else 330)
        self.desk.setMinimumWidth(300 if wide else 0)
        if watching and not wide:
            self.screen.setFixedHeight(self.screen.heightForWidth(max(self.width() - 40, 240)))
        else:
            self.screen.setMinimumHeight(150)
            self.screen.setMaximumHeight(16777215)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.relayout()

    def showEvent(self, event):
        super().showEvent(event)
        window = self.window()
        if window is not self._window:
            if self._window is not None:
                self._window.removeEventFilter(self)
            self._window = window
            window.installEventFilter(self)
        self.sync_timers()
        if self.key and not self.chat:
            self.poll_conversation()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.sync_timers()

    def eventFilter(self, watched, event):
        # Minimizing or hiding the top-level window pauses frames and conversation polling.
        if watched is self._window and event.type() in (C.QEvent.WindowStateChange, C.QEvent.Hide,
                                                         C.QEvent.Show):
            C.QTimer.singleShot(0, self, self.sync_timers)
        return False

    # Public API -----------------------------------------------------------------------------
    def set_session(self, service, session_id, *, worker=None):
        if not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id):
            raise ValueError("Choose a 24-character session ID")
        if service is None or not callable(getattr(service, "call", None)):
            raise ValueError("Choose an initialized Studio service")
        if (not self.closed and service is self.service and session_id == self.session
                and worker == self.worker):
            self.refresh()
            return
        self._stash()
        # A newly opened connection may point to a replacement registration.
        # Never restore a remote draft or a Watch choice across connections.
        key = (worker, session_id, getattr(service, "connection_id", None) if worker else None)
        same = self.key == key
        self.closed = False
        self.generation += 1
        self.jobs.clear()
        self.again.clear()
        self.service, self.session, self.worker = service, session_id, worker
        self.key = key
        self.can_chat = _allowed(service, "conversation", session_id)
        self.can_reply = self.can_chat and _allowed(service, "reply", session_id)
        self.can_preview = not self.library and _allowed(service, "preview", session_id)
        self.chat, self.stamp, self.chat_note = None, None, ""
        self.turn, self.compose_note = None, ""
        if not same:
            self.sent_turn = None
            self.paused = False
        self.frame_at, self.frame_error = 0.0, ""
        self.screen.show_frame(message="")
        self.chat_timer.setInterval(CHAT_INTERVAL)
        self.frame_timer.setInterval(FRAME_INTERVAL)
        self.entry.blockSignals(True)
        self.entry.setPlainText(self.drafts.pop(self.key, ""))
        self.entry.blockSignals(False)
        self._clear_lines()
        self.watch_button.blockSignals(True)
        self.watch_button.setChecked(self.key in self.watching and self.can_preview)
        self.watch_button.blockSignals(False)
        self.render()
        self.sync_timers()
        self.refresh()

    def clear(self):
        self._stash()
        self.generation += 1
        self.jobs.clear()
        self.again.clear()
        self.service = self.session = self.worker = self.key = None
        self.can_chat = self.can_reply = self.can_preview = False
        self.chat = self.turn = self.sent_turn = self.stamp = None
        self.frame_at = 0.0
        self.screen.show_frame(message="")
        self.entry.blockSignals(True)
        self.entry.clear()
        self.entry.blockSignals(False)
        self._clear_lines()
        self._render_empty("Select a session to see its desktop and conversation.")
        self.sync_timers()

    def refresh(self):
        if self.closed or self.key is None:
            return
        self.poll_conversation()
        if self._frames_active():
            self.poll_frame()

    def shutdown(self):
        self._stash()
        self.closed = True
        self.generation += 1
        self.jobs.clear()
        self.again.clear()
        self.chat_timer.stop()
        self.frame_timer.stop()
        self.screen.show_frame(message="")
        self.service = None

    # Background calls -----------------------------------------------------------------------
    def _start(self, kind, name, arguments, extra=None):
        job = ServiceCall((self.generation, kind, extra), self.service, name, arguments)
        job.signals.done.connect(self._finished, Qt.QueuedConnection)
        self.jobs[kind] = job
        self.pool.start(job)

    @C.Slot(object, object, object)
    def _finished(self, key, result, error):
        generation, kind, extra = key
        if kind == "reply" and error is None and not self.closed:
            self.reply_queued.emit(extra[0][1], extra[2])
        if generation != self.generation or self.closed:
            if kind == "reply" and error is None and extra and self.drafts.get(extra[0]) == extra[2]:
                self.drafts.pop(extra[0], None)
            return
        self.jobs.pop(kind, None)
        if kind == "chat":
            self._chat_done(result, error)
        elif kind == "frame":
            self._frame_done(result, error)
        elif kind == "reply":
            self._reply_done(extra, error)
        if kind in self.again:
            self.again.discard(kind)
            (self.poll_conversation if kind == "chat" else self.poll_frame)()

    # Conversation ---------------------------------------------------------------------------
    def poll_conversation(self):
        if self.closed or self.key is None or not self.can_chat:
            return
        if "chat" in self.jobs:
            self.again.add("chat")
            return
        name = "live_conversation" if self.library and not self.worker else "conversation"
        self._start("chat", name, {"session": self.session})

    def _chat_done(self, result, error):
        if error is None:
            try:
                view = read_conversation(result)
                if self.library and not self.worker and view["state"] == "thinking":
                    view["partial"] = remote_chat._text(result.get("partial"))
            except ValueError as exc:
                error = exc
        if error is not None:
            if isinstance(error, (PermissionError, ValueError, LookupError)) and self.chat is None:
                # A non-chat session, an unknown ID or a narrower grant: show it and stop polling.
                self.chat_note = ("No conversation is available for this session. It may be a manual desktop "
                                  "or an agent started without chat. " + one_line(error, 200)
                                  if type(error) is ValueError else _reason(error, "conversations"))
                self.chat_timer.stop()
                self.render()
                return
            self.chat_timer.setInterval(CHAT_RETRY)
            self._show_error(_reason(error, "this session"))
            self.sync_timers()
            return
        interval = 250 if self.library and view["state"] == "thinking" else CHAT_INTERVAL
        if self.chat_timer.interval() != interval:
            self.chat_timer.setInterval(interval)
        self._show_error("")
        previous = self.chat["state"] if self.chat else None
        self.chat, self.chat_note = view, ""
        self.render()
        if view["state"] != previous:
            self.state_changed.emit(view["state"])
        self.sync_timers()

    def validate(self):
        text = self.entry.toPlainText()
        size = len(text.encode("utf-8"))
        self.count.setText(f"{size:,} / {LIMIT:,}" if size > LIMIT * 3 // 4 else "")
        busy = "reply" in self.jobs
        ok = (self.can_reply and self.turn is not None and self.turn != self.sent_turn and not busy
              and bool(text.strip()) and size <= LIMIT)
        self.send.setEnabled(ok)
        self.send.setText("Sending…" if busy else "Send")
        if size > LIMIT:
            self.hint.setText("Shorten the message to 4 KiB.")
        else:
            self.hint.setText(self.compose_note)

    def submit(self):
        self.validate()
        if not self.send.isEnabled():
            return
        text, turn = self.entry.toPlainText(), self.turn
        try:
            message = remote_chat.validate(turn, text)
        except ValueError as exc:
            self.compose_note = one_line(exc)
            self.validate()
            return
        self._start("reply", "reply", {"session": self.session, "turn": turn, "text": message},
                    (self.key, turn, text))
        self.validate()

    def _reply_done(self, extra, error):
        key, turn, text = extra
        if error is not None:
            self.compose_note = "Not sent. " + _reason(error, "replies")
            self.validate()
            return
        self.sent_turn = turn
        if self.entry.toPlainText() == text:
            self.entry.clear()
        self.compose_note = f"Queued for turn {_short(turn)}."
        self.validate()
        self.changed.emit()
        self.poll_conversation()

    # Desktop --------------------------------------------------------------------------------
    def set_watching(self, on):
        if self.key is None or not self.can_preview:
            on = False
        if on:
            self.watching.add(self.key)
        else:
            self.watching.discard(self.key)
            # Never keep an old frame on screen once the owner stops watching.
            self.frame_at = 0.0
            self.screen.show_frame(message="")
            self.paused = False
        self.render_desktop()
        self.relayout()
        self.sync_timers()
        if on and self._frames_active():
            self.poll_frame()

    def toggle_pause(self):
        self.paused = not self.paused
        self.render_desktop()
        self.sync_timers()
        if self._frames_active():
            self.poll_frame()

    def _visible(self):
        window = self.window()
        return self.isVisible() and not (window and window.isMinimized())

    def _frames_active(self):
        return (not self.closed and self.key in self.watching and self.can_preview and not self.paused
                and self._visible())

    def _chat_active(self):
        return (not self.closed and self.key is not None and self.can_chat and self._visible()
                and not self.chat_note and not (self.chat and self.chat["state"] in TERMINAL))

    def sync_timers(self):
        for timer, active in ((self.frame_timer, self._frames_active()), (self.chat_timer, self._chat_active())):
            if active and not timer.isActive():
                timer.start()
            elif not active and timer.isActive():
                timer.stop()

    def poll_frame(self):
        if not self._frames_active():
            return
        if "frame" in self.jobs:
            return
        self._start("frame", "preview", {"session": self.session})

    def _frame_done(self, result, error):
        if self.key not in self.watching or self.paused:
            return
        frame = None
        if error is None:
            try:
                frame = decode_frame(result)
            except ValueError as exc:
                error = exc
        if error is not None:
            if isinstance(error, PermissionError):
                self.can_preview = False
                self.watching.discard(self.key)
            message = str(error)
            if isinstance(error, ValueError) and "running coding desktop" in message:
                message = "The desktop appears while the coding VM is running."
            else:
                message = _reason(error, "the desktop")
            self.frame_error = message
            self.frame_at = 0.0
            self.screen.show_frame(message=message)
            self.frame_timer.setInterval(FRAME_RETRY)
        else:
            self.frame_error = ""
            self.frame_timer.setInterval(FRAME_INTERVAL)
            if frame is not None and frame[0] > self.frame_at:
                self.frame_at = frame[0]
                self.screen.show_frame(frame[1])
            elif frame is None and not self.frame_at:
                self.screen.show_frame(message="Waiting for a desktop frame…")
        self.render_desktop()
        self.relayout()
        self.sync_timers()

    # Rendering ------------------------------------------------------------------------------
    def _stash(self):
        if self.key is not None:
            text = self.entry.toPlainText()
            if text.strip():
                self.drafts[self.key] = text
            else:
                self.drafts.pop(self.key, None)

    def _show_error(self, message):
        self.error.setText(message)
        self.error.setVisible(bool(message))

    def _clear_lines(self):
        while self.lines.count() > 2:
            item = self.lines.takeAt(1)
            if item.widget():
                item.widget().deleteLater()
        self.stamp = None

    def _render_empty(self, message):
        self.state.hide()
        self.progress.setText("")
        self.refresh_button.setEnabled(False)
        self.composer.hide()
        self.notice.hide()
        self._show_error("")
        self.empty.setText(message)
        self.empty.show()
        self.render_desktop()
        self.relayout()

    def render(self):
        if self.key is None:
            self._render_empty("Select a session to see its desktop and conversation.")
            return
        self.refresh_button.setEnabled(self.can_chat or self.can_preview)
        self.render_desktop()
        self.relayout()
        if not self.can_chat:
            self.state.hide()
            self.progress.setText("")
            self.composer.hide()
            self._show_notice("")
            self._set_lines([], "This connection does not include the conversation for this session.")
            return
        if self.chat is None:
            self.state.hide()
            self.composer.hide()
            self._show_notice("")
            self.progress.setText("")
            self._set_lines([], self.chat_note or "Loading the conversation…")
            return
        chat = self.chat
        label, tone = STATES.get(chat["state"], (chat["state"].title(), "muted"))
        self.state.setText(label)
        self.state.setProperty("tone", tone)
        self.state.style().unpolish(self.state)
        self.state.style().polish(self.state)
        self.state.show()
        self.progress.setText(f"Turn {chat['step']} of {chat['limit']}")
        events = [("prompt", chat["prompt"])] if chat["prompt"] else []
        events += [(e["kind"], e["text"]) for e in chat["events"]]
        if chat.get("partial"):
            events.append(("partial", chat["partial"]))
        self._set_lines(events, "No messages yet.")
        self._update_turn(chat)

    def _update_turn(self, chat):
        old, turn = self.turn, chat["turn"] if self.can_reply else None
        self.turn = turn
        ended = chat["state"] in TERMINAL
        if self.library and not ended:
            self.entry.setPlaceholderText("Reply to this turn…")
        if not self.can_reply:
            self.composer.hide()
            self._show_notice("" if ended else "Read-only: this connection cannot reply to the agent.")
        elif ended:
            self.composer.setVisible(self.library)
            self._show_notice("This conversation has ended. Drafts stay on this computer.")
        else:
            self._show_notice("")
            self.composer.show()
        if ended and self.library:
            self.entry.setPlaceholderText("Write a private note…")
            self.target.setText("Local notes")
            self.compose_note = "Save a draft to keep notes with this conversation."
        elif turn is None:
            self.target.setText("No turn is open for replies.")
            if chat["queued"] or (old and old == self.sent_turn):
                self.compose_note = "Your message is queued. The agent reads it on its next turn."
            elif not self.compose_note.startswith("Not sent"):
                self.compose_note = "You can reply while the agent is thinking or asks you a question."
        else:
            what = "Answer the agent's question" if chat["state"] == "question" else "Redirect this turn"
            self.target.setText(f"{what} · turn {_short(turn)}")
            self.target.setToolTip(turn)
            if turn == self.sent_turn:
                self.compose_note = f"Queued for turn {_short(turn)}."
            elif old and old != turn and self.entry.toPlainText().strip():
                self.compose_note = "The agent moved to a new turn. Review your draft before sending."
            elif old != turn or not self.compose_note:
                self.compose_note = ("Your answer goes to the model." if chat["state"] == "question" else
                                     "Sending skips the turn's pending action.")
        self.validate()

    def _show_notice(self, message):
        self.notice.setText(message)
        self.notice.setVisible(bool(message))

    def _set_lines(self, events, empty):
        stamp = (tuple(events), empty)
        if stamp == self.stamp:
            return
        # Extend only the provisional bubble. Preserve selections and scrollback in older turns.
        if (self.stamp and events and events[-1][0] == "partial" and self.stamp[0]
                and self.stamp[0][-1][0] == "partial" and self.stamp[0][:-1] == stamp[0][:-1]):
            self.partial.body.setText(clean(events[-1][1], 8192, 160))
            self.partial.setAccessibleName("Agent streaming " + one_line(events[-1][1], 160))
            self.stamp = stamp
            return
        if self.stamp is None:
            self.follow = True
        self._clear_lines()
        self.stamp = stamp
        for index, (kind, text) in enumerate(events):
            bubble = Bubble(kind, text)
            if kind == "partial":
                self.partial = bubble
            row = W.QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            holder = W.QWidget(objectName="sessionRow")
            holder.setLayout(row)
            if kind == "owner":
                row.addSpacing(36)
            row.addWidget(bubble, 1)
            if kind in ("message", "question", "finish"):
                row.addSpacing(36)
            self.lines.insertWidget(1 + index, holder)
        self.empty.setText(empty)
        self.empty.setVisible(not events)

    def render_desktop(self):
        watching = self.key in self.watching and self.can_preview
        self.watch_button.setEnabled(self.key is not None and self.can_preview)
        self.watch_button.blockSignals(True)
        self.watch_button.setChecked(watching)
        self.watch_button.blockSignals(False)
        self.watch_button.setText("Stop" if watching else "Watch")
        self.watch_button.setToolTip("Stop requesting frames and clear the desktop" if watching else
                                     "Request read-only frames from this session while it is on screen")
        self.pause_button.setVisible(watching)
        self.pause_button.setText("Resume" if self.paused else "Pause")
        if self.key is None:
            self.desk_state.setText("Off")
            self.desk_hint.setText("")
            self.desk_hint.hide()
            return
        if not self.can_preview:
            self.desk_state.setText("Unavailable")
            self.desk_hint.setText("This connection does not include desktop previews for this session.")
        elif not watching:
            self.desk_state.setText("Off")
            self.desk_hint.setText("Watch to stream read-only frames while this panel is visible. "
                                   "Frames stop when it is hidden.")
        else:
            age = time.time() - self.frame_at if self.frame_at else None
            if self.paused:
                self.desk_state.setText("Paused · Read-only")
            elif self.frame_error:
                self.desk_state.setText("Unavailable")
            elif age is None:
                self.desk_state.setText("Waiting · Read-only")
            elif age > FRAME_STALE:
                self.desk_state.setText("Stale · Read-only")
            else:
                self.desk_state.setText("Live · Read-only")
            self.desk_hint.setText("")
            if self.frame_at:
                self.screen.dim = self.paused or (age is not None and age > FRAME_STALE)
                self.screen.message = "Paused" if self.paused else ""
                self.screen.update()
            elif not self.frame_error:
                self.screen.show_frame(message="Capture paused." if self.paused else "Waiting for a desktop frame…")
        self.desk_hint.setVisible(bool(self.desk_hint.text()))
