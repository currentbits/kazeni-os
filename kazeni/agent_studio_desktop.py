"""Agent Studio guest desktop: live opt-in frames and reviewed, short-lived exclusive input.

The panel talks only to the owner-local ``studio_api.Service`` it is given and
uses the existing Studio operations: ``preview`` for frames, ``desktop_status``
to review the desktop, ``desktop_take`` with the reviewed token, and
``desktop_click``, ``desktop_key``, ``desktop_type`` and ``desktop_release``
under the returned control value.

Safety rules:

* Frames are requested only after the owner presses Watch and only while the
  panel is on screen.
* Taking control is a two-step action: Take control reads a fresh status and
  shows what will happen, Confirm sends ``desktop_take`` with that token.
* Input is sent only while this panel holds control, the desktop is watched and
  visible, and the latest frame is fresh. Clicks are mapped through the drawn
  frame at its own aspect ratio and never fall outside the image.
* Control is released when the owner presses Release, stops watching, hides or
  minimises the panel, switches session, clears it or shuts it down. A take
  that completes after any of these is released immediately, from the worker
  thread if the panel has already gone away.
* Every background call is bounded to one in flight per kind, has a watchdog,
  and its result is ignored once the session, generation or request changed.
"""
import re
import threading
import time

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt
from shiboken6 import isValid

from . import inputs
from .agent_panel import one_line
from .command_session import FRAME_INTERVAL, FRAME_RETRY, FRAME_STALE, Screen, _allowed, _reason, decode_frame

PEACH, MINT, BG, PANEL = "#ffb17a", "#92d8bd", "#131a1c", "#192325"
INK, MUTED, EDGE, RED = "#f7f2e7", "#a9b8b8", "#2b393b", "#f28e86"
SESSION_ID = re.compile(r"[0-9a-f]{24}")
CONTROL_ID = re.compile(r"[0-9a-f]{32}")
TOKEN = re.compile(r"[0-9a-f]{64}")
STATUS_INTERVAL = 5000
STATUS_RETRY = 10000
TICK = 1000
# The desktop supervisor expires control after 60 s without input. Drop it locally a little earlier.
CONTROL_IDLE = 55
REVIEW_TTL = 30
MAX_QUEUE = 32
MAX_TYPE = 256
# Watchdogs for calls that never return. Desktop input can block for up to 65 s in the gateway.
LIMITS = {"frame": 15, "status": 15, "review": 15, "input": 70}
OPS = {"click": "desktop_click", "key": "desktop_key", "type": "desktop_type"}
NEEDED = ("desktop_status", "desktop_take", "desktop_release", "desktop_key", "desktop_type", "desktop_click")
QUICK = (("esc", "Esc"), ("ret", "Enter"), ("tab", "Tab"), ("backspace", "Backspace"))
NAMED = {
    Qt.Key_Escape: "esc", Qt.Key_Tab: "tab", Qt.Key_Return: "ret", Qt.Key_Enter: "ret",
    Qt.Key_Backspace: "backspace", Qt.Key_Up: "up", Qt.Key_Down: "down", Qt.Key_Left: "left",
    Qt.Key_Right: "right", Qt.Key_Home: "home", Qt.Key_End: "end", Qt.Key_Delete: "delete",
    Qt.Key_PageUp: "pgup", Qt.Key_PageDown: "pgdn", Qt.Key_Space: "spc",
}
NAMED.update({getattr(Qt, f"Key_F{i}"): f"f{i}" for i in range(1, 13)})
MODIFIER_KEYS = {Qt.Key_Shift, Qt.Key_Control, Qt.Key_Alt, Qt.Key_Meta, Qt.Key_Super_L, Qt.Key_Super_R,
                 Qt.Key_AltGr, Qt.Key_CapsLock, Qt.Key_NumLock}

STYLE = f"""
QWidget#studioDesktop {{background:{BG}}}
#studioDesktop QScrollArea#desktopScroll, #studioDesktop QWidget#desktopBody {{background:{BG}; border:none}}
#studioDesktop QLabel {{background:transparent}}
#studioDesktop QFrame#desktopCard {{background:{PANEL}; border:1px solid {EDGE}; border-radius:10px}}
#studioDesktop QFrame#desktopReview {{background:#2a221d; border:1px solid #5a4132; border-radius:8px}}
#studioDesktop QLabel#desktopSection {{color:#94a5a7; letter-spacing:1.2px; font-size:11px; font-weight:750}}
#studioDesktop QLabel#desktopMuted {{color:{MUTED}; font-size:12px}}
#studioDesktop QLabel#desktopReviewText {{color:{INK}; font-size:12px}}
#studioDesktop QLabel#desktopNote {{color:{MUTED}; font-size:12px; background:#162022;
    border:1px solid {EDGE}; border-radius:7px; padding:5px 8px}}
#studioDesktop QLabel#desktopNote[tone="error"] {{color:#ffc3a0; background:#2a201c; border-color:#5a3f31}}
#studioDesktop QLabel#desktopState, #studioDesktop QLabel#desktopControl {{border-radius:9px; padding:2px 9px;
    font-size:12px; font-weight:750; color:{MUTED}; background:#1c2628; border:1px solid {EDGE}}}
#studioDesktop QLabel#desktopState[tone="mint"], #studioDesktop QLabel#desktopControl[tone="mint"] {{
    color:{MINT}; background:#1b2b29; border-color:#304743}}
#studioDesktop QLabel#desktopState[tone="peach"], #studioDesktop QLabel#desktopControl[tone="peach"] {{
    color:{PEACH}; background:#2e241e; border-color:#5a4132}}
#studioDesktop QLabel#desktopState[tone="red"], #studioDesktop QLabel#desktopControl[tone="red"] {{
    color:{RED}; background:#2d1f1e; border-color:#5b3634}}
#studioDesktop QFrame#desktopRule {{background:{EDGE}; border:none; max-height:1px; min-height:1px}}
#studioDesktop QWidget#desktopScreen {{background:#0d1314; border:1px solid #243133; border-radius:8px}}
#studioDesktop QWidget#desktopScreen[capturing="true"] {{border:2px solid {PEACH}}}
#studioDesktop QLineEdit {{background:#121b1d; color:{INK}; border:1px solid #38484a; border-radius:6px;
    padding:4px 7px; font-size:12px; min-height:16px}}
#studioDesktop QLineEdit:focus {{border-color:{MINT}}}
#studioDesktop QLineEdit:disabled {{color:#6f7f80; border-color:{EDGE}; background:#151d1f}}
#studioDesktop QPushButton {{background:#202b2d; color:{INK}; border:1px solid #38484a; border-radius:6px;
    padding:4px 10px; min-height:16px; font-size:12px; font-weight:650}}
#studioDesktop QPushButton:hover {{background:#2a383a; border-color:#52676a}}
#studioDesktop QPushButton:focus {{border-color:{MINT}}}
#studioDesktop QPushButton:checked {{color:{MINT}; border-color:{MINT}; background:#1b2b29}}
#studioDesktop QPushButton:disabled {{background:#1b2426; color:#7d8c8d; border-color:{EDGE}}}
#studioDesktop QPushButton#desktopQuick {{padding:3px 8px; min-width:28px}}
#studioDesktop QPushButton#desktopTake, #studioDesktop QPushButton#desktopConfirmTake {{background:{PEACH};
    border-color:{PEACH}; color:#271d19; font-weight:800}}
#studioDesktop QPushButton#desktopTake:hover, #studioDesktop QPushButton#desktopConfirmTake:hover {{
    background:#ffc398; border-color:#ffc398}}
#studioDesktop QPushButton#desktopTake:disabled {{background:#1b2426; color:#7d8c8d; border-color:{EDGE}}}
#studioDesktop QPushButton#desktopRelease {{color:{PEACH}; border-color:#5a4132}}
"""


def key_action(key, modifiers, text):
    """Translate one Qt key press to ("key", chord), ("type", text) or None, using the guest vocabulary."""
    if key in MODIFIER_KEYS:
        return None
    mods = []
    if modifiers & Qt.ControlModifier:
        mods.append("ctrl")
    if modifiers & Qt.AltModifier:
        mods.append("alt")
    if modifiers & Qt.MetaModifier:
        mods.append("super")
    shift = bool(modifiers & Qt.ShiftModifier)
    if key == Qt.Key_Backtab:
        key, shift = Qt.Key_Tab, True
    name = NAMED.get(key)
    if name is None and Qt.Key_A <= key <= Qt.Key_Z:
        name = chr(ord("a") + key - Qt.Key_A)
    elif name is None and Qt.Key_0 <= key <= Qt.Key_9:
        name = chr(ord("0") + key - Qt.Key_0)
    if not mods and name not in NAMED.values() or (not mods and name == "spc"):
        if text and len(text) == 1:
            try:
                inputs.typing(text)
            except ValueError:
                return None
            return ("type", text)
        return None
    if name is None:
        return None
    chord = "+".join(mods + (["shift"] if shift else []) + [name])
    try:
        inputs.chord(chord)
    except ValueError:
        return None
    return ("key", chord)


def read_status(result):
    """Allowlist one ``desktop_status`` result."""
    if not isinstance(result, dict) or not isinstance(result.get("token"), str) \
            or not TOKEN.fullmatch(result["token"]) or not isinstance(result.get("state"), str) \
            or type(result.get("controlled")) is not bool:
        raise ValueError("The desktop returned an invalid status")
    view = dict(token=result["token"], state=one_line(result["state"], 40), controlled=result["controlled"],
                paused=result.get("paused") is True, pending_package=bool(result.get("pending_package")))
    for key in ("started_at", "expires_at", "suspended_at"):
        value = result.get(key)
        view[key] = float(value) if type(value) in (int, float) and value > 0 else None
    return view


def _clock(stamp):
    return time.strftime("%H:%M", time.localtime(stamp)) if stamp else ""


def _release_now(service, session, control):
    try:
        service.call("desktop_release", {"session": session, "control": control})
    except Exception:
        pass


class _Signals(C.QObject):
    done = C.Signal(object, object, object)


class _Call(C.QRunnable):
    """One blocking service call off the event thread."""
    def __init__(self, key, service, name, arguments):
        super().__init__()
        self.key, self.service, self.name, self.arguments = key, service, name, arguments
        self.signals = _Signals()

    def run(self):
        try:
            result, error = self.service.call(self.name, self.arguments)[0], None
        except Exception as exc:
            result, error = None, exc
        try:
            self.signals.done.emit(self.key, result, error)
        except RuntimeError:
            pass


class _Take(_Call):
    """``desktop_take`` that releases its own result when the panel abandoned it first."""
    def __init__(self, key, service, session, reviewed):
        super().__init__(key, service, "desktop_take", {"session": session, "reviewed": reviewed})
        self.session = session
        self.lock = threading.Lock()
        self.abandoned = self.consumed = False
        self.control = None

    def run(self):
        try:
            result, error = self.service.call(self.name, self.arguments)[0], None
        except Exception as exc:
            result, error = None, exc
        control = result.get("control") if isinstance(result, dict) else None
        if not (isinstance(control, str) and CONTROL_ID.fullmatch(control)):
            control = None
            if error is None:
                error = ValueError("The desktop returned an invalid control value")
        with self.lock:
            self.control = control
            orphan = control is not None and self.abandoned and not self.consumed
            if orphan:
                self.consumed = True
        if orphan:
            _release_now(self.service, self.session, control)
        try:
            self.signals.done.emit(self.key, result, error)
        except RuntimeError:
            pass

    def abandon(self):
        """Mark abandoned. Returns a control value the caller must release, if one is unclaimed."""
        with self.lock:
            self.abandoned = True
            if self.control is not None and not self.consumed:
                self.consumed = True
                return self.control
        return None

    def claim(self):
        with self.lock:
            if self.consumed:
                return None
            self.consumed = True
            return self.control


class DesktopScreen(Screen):
    """The frame at its own aspect ratio. Maps clicks to desktop pixels and captures keys under control."""
    clicked = C.Signal(int, int)
    keyed = C.Signal(object)

    def __init__(self):
        super().__init__()
        self.setObjectName("desktopScreen")
        self.setMinimumSize(240, 140)
        self.capturing = False
        self.setProperty("capturing", False)
        self.setFocusPolicy(Qt.NoFocus)

    def heightForWidth(self, width):
        return max(140, min(320, width * 10 // 16))

    def set_capturing(self, on):
        on = bool(on)
        if on == self.capturing:
            return
        self.capturing = on
        self.setProperty("capturing", on)
        self.setFocusPolicy(Qt.StrongFocus if on else Qt.NoFocus)
        self.setCursor(Qt.CrossCursor if on else Qt.ArrowCursor)
        self.setAccessibleDescription("Clicks and keys go to the guest" if on else "")
        self.style().unpolish(self)
        self.style().polish(self)
        if not on and self.hasFocus():
            self.clearFocus()
        self.update()

    def image_rect(self):
        if self.image.isNull():
            return C.QRect()
        area = self.rect().adjusted(5, 5, -5, -5)
        bounds = C.QRect(C.QPoint(), self.image.size().scaled(area.size(), Qt.KeepAspectRatio))
        bounds.moveCenter(area.center())
        return bounds

    def map_point(self, point):
        """Widget point -> desktop pixel, or None outside the drawn frame."""
        bounds = self.image_rect()
        if bounds.isEmpty():
            return None
        x, y = point.x() - bounds.x(), point.y() - bounds.y()
        if not (0 <= x < bounds.width() and 0 <= y < bounds.height()):
            return None
        width, height = self.image.width(), self.image.height()
        return (min(width - 1, int(x * width / bounds.width())), min(height - 1, int(y * height / bounds.height())))

    def mousePressEvent(self, event):
        if self.capturing and event.button() == Qt.LeftButton:
            self.setFocus(Qt.MouseFocusReason)
            mapped = self.map_point(event.position())
            if mapped is not None:
                self.clicked.emit(*mapped)
            event.accept()
            return
        super().mousePressEvent(event)

    def event(self, event):
        if self.capturing and self.hasFocus():
            if event.type() == C.QEvent.ShortcutOverride:
                event.accept()
                return True
            if event.type() == C.QEvent.KeyPress and event.key() in (Qt.Key_Tab, Qt.Key_Backtab):
                self.keyPressEvent(event)
                return True
        return super().event(event)

    def keyPressEvent(self, event):
        if not self.capturing:
            super().keyPressEvent(event)
            return
        action = key_action(event.key(), event.modifiers(), event.text())
        if action is not None:
            self.keyed.emit(action)
        event.accept()

    def fit(self, width):
        """Height that shows the frame at ``width`` without tall letterboxing."""
        if self.image.isNull() or not self.image.width():
            return self.heightForWidth(width)
        return max(140, min(280, (width - 10) * self.image.height() // self.image.width() + 10))


def _card():
    frame = W.QFrame(objectName="desktopCard")
    layout = W.QVBoxLayout(frame)
    layout.setContentsMargins(11, 10, 11, 11)
    layout.setSpacing(7)
    return frame, layout


def _label(text="", name="desktopMuted", wrap=True):
    return W.QLabel(text, objectName=name, textFormat=Qt.PlainText, wordWrap=wrap)


def _button(text, name, tip, slot, parent_layout=None):
    button = W.QPushButton(text, objectName=name, clicked=slot)
    button.setAutoDefault(False)
    button.setToolTip(tip)
    button.setAccessibleName(tip.split("  ·")[0])
    if parent_layout is not None:
        parent_layout.addWidget(button)
    return button


def _tone(label, tone):
    if label.property("tone") != tone:
        label.setProperty("tone", tone)
        label.style().unpolish(label)
        label.style().polish(label)


class DesktopPanel(W.QWidget):
    """Interactive guest desktop for the selected local Agent Studio session."""
    control_changed = C.Signal(bool)

    def __init__(self, parent=None, service=None):
        super().__init__(parent, objectName="studioDesktop")
        if service is None or not callable(getattr(service, "call", None)):
            raise ValueError("Choose an initialized Studio service")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setStyleSheet(STYLE)
        self.service = service
        self.session = None
        self.generation = 0
        self.serial = 0
        self.closed = False
        self.can_preview = self.can_take = False
        self.watching = False
        self.frame_at = 0.0
        self.frame_error = ""
        self.status = None
        self.status_error = ""
        self.review = None
        self.review_at = 0.0
        self.take_job = None
        self.control = None
        self.control_until = 0.0
        self.queue = []
        self.jobs = {}
        self.pending = set()
        self.note_text, self.note_error = "", False
        self.pool = C.QThreadPool.globalInstance()
        self._window = None
        self.frame_timer = C.QTimer(self, interval=FRAME_INTERVAL, timeout=self.poll_frame)
        self.status_timer = C.QTimer(self, interval=STATUS_INTERVAL, timeout=self.poll_status)
        self.tick_timer = C.QTimer(self, interval=TICK, timeout=self._tick)
        self._build()
        self.render()

    # Layout ---------------------------------------------------------------------------------
    def _build(self):
        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = W.QScrollArea(objectName="desktopScroll", widgetResizable=True)
        self.scroll.setFrameShape(W.QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        outer.addWidget(self.scroll)
        self.body = W.QWidget(objectName="desktopBody")
        column = W.QVBoxLayout(self.body)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(8)
        self.scroll.setWidget(self.body)

        self.desk, desk = _card()
        head = W.QHBoxLayout()
        head.setSpacing(6)
        head.addWidget(_label("GUEST DESKTOP", "desktopSection", wrap=False))
        self.state_label = _label("", "desktopState", wrap=False)
        self.state_label.setAccessibleName("Desktop state")
        head.addWidget(self.state_label)
        head.addStretch(1)
        self.watch_button = W.QPushButton("Watch", objectName="desktopWatch", checkable=True)
        self.watch_button.setAutoDefault(False)
        self.watch_button.setAccessibleName("Watch the guest desktop")
        self.watch_button.toggled.connect(self.set_watching)
        head.addWidget(self.watch_button)
        desk.addLayout(head)
        self.hint = _label()
        desk.addWidget(self.hint)
        self.screen = DesktopScreen()
        self.screen.clicked.connect(self.send_click)
        self.screen.keyed.connect(self._keyed)
        desk.addWidget(self.screen)

        row = W.QHBoxLayout()
        row.setSpacing(6)
        self.control_label = _label("Read-only", "desktopControl", wrap=False)
        self.control_label.setAccessibleName("Input control")
        row.addWidget(self.control_label)
        row.addStretch(1)
        self.take_button = _button("Take control", "desktopTake",
                                   "Review the desktop, then take short-lived exclusive input", self.request_take, row)
        self.release_button = _button("Release", "desktopRelease", "Give input back to the guest now",
                                      lambda: self.release("Control released."), row)
        desk.addLayout(row)

        self.review_box = W.QFrame(objectName="desktopReview")
        review = W.QVBoxLayout(self.review_box)
        review.setContentsMargins(10, 8, 10, 9)
        review.setSpacing(6)
        self.review_text = _label("", "desktopReviewText")
        review.addWidget(self.review_text)
        buttons = W.QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_button = _button("Cancel", "desktopCancelTake", "Keep the desktop read-only",
                                     self.cancel_review, buttons)
        self.confirm_button = _button("Confirm takeover", "desktopConfirmTake",
                                      "Take exclusive input with the reviewed status", self.confirm_take, buttons)
        review.addLayout(buttons)
        self.review_box.hide()
        desk.addWidget(self.review_box)
        rule = W.QFrame(objectName="desktopRule")
        desk.addWidget(rule)
        box = desk
        row = W.QHBoxLayout()
        row.setSpacing(6)
        self.type_entry = W.QLineEdit(objectName="desktopTypeEntry", placeholderText="Text to type (US keyboard)")
        self.type_entry.setMaxLength(MAX_TYPE)
        self.type_entry.setAccessibleName("Text to type into the guest")
        self.type_entry.returnPressed.connect(self.type_text)
        row.addWidget(self.type_entry, 1)
        self.type_button = _button("Type", "desktopTypeSend", "Type this text into the guest  ·  Enter",
                                   self.type_text, row)
        box.addLayout(row)
        row = W.QHBoxLayout()
        row.setSpacing(6)
        self.key_entry = W.QLineEdit(objectName="desktopKeyEntry", placeholderText="Key chord, e.g. ctrl+alt+t")
        self.key_entry.setMaxLength(64)
        self.key_entry.setAccessibleName("Key chord to send to the guest")
        self.key_entry.returnPressed.connect(self.send_chord)
        row.addWidget(self.key_entry, 1)
        self.key_button = _button("Send key", "desktopKeySend", "Send this key chord to the guest  ·  Enter",
                                  self.send_chord, row)
        box.addLayout(row)
        row = W.QHBoxLayout()
        row.setSpacing(5)
        self.quick_buttons = {}
        for chord, text in QUICK:
            button = _button(text, "desktopQuick", f"Send {chord} to the guest",
                             lambda _=False, chord=chord: self.send_key(chord), row)
            button.setProperty("chord", chord)
            self.quick_buttons[chord] = button
        row.addStretch(1)
        box.addLayout(row)
        self.note = _label("", "desktopNote")
        self.note.hide()
        box.addWidget(self.note)
        column.addWidget(self.desk)
        column.addStretch(1)

    # Public API -----------------------------------------------------------------------------
    def set_session(self, session_id):
        if session_id is not None and (not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id)):
            raise ValueError("Choose a 24-character local session ID")
        if session_id == self.session and not self.closed:
            return
        self._reset("Control released because the session changed.")
        self.closed = False
        self.session = session_id
        self.can_preview = session_id is not None and _allowed(self.service, "preview", session_id)
        self.can_take = session_id is not None and all(_allowed(self.service, name, session_id) for name in NEEDED)
        self.render()
        self.sync_timers()
        self.refresh()

    def refresh(self):
        if self.closed or self.session is None:
            return
        self.poll_status()
        self.poll_frame()

    def shutdown(self):
        if not isValid(self):
            # Qt already destroyed the widget. A take still in flight releases itself.
            job, self.take_job = self.take_job, None
            control = job.abandon() if job is not None else None
            if control:
                threading.Thread(target=_release_now, args=(job.service, job.session, control), daemon=True).start()
            return
        self._reset("")
        self.closed = True
        self.session = None
        self.can_preview = self.can_take = False
        self.sync_timers()
        self.render()

    def _reset(self, reason):
        """Release, abandon any take and forget every per-session result."""
        had = bool(self.control)
        self.release(reason if had else "")
        self._abandon_take()
        self.generation += 1
        self.jobs.clear()
        self.queue.clear()
        self.watching = False
        self.frame_at, self.frame_error = 0.0, ""
        self.status, self.status_error = None, ""
        self.review = None
        self.screen.show_frame(message="")
        self.frame_timer.setInterval(FRAME_INTERVAL)
        self.status_timer.setInterval(STATUS_INTERVAL)
        if not (reason and had):
            self._note("")

    def _fit(self):
        width = self.scroll.viewport().width() - 24
        height = self.screen.fit(max(width, 240))
        if self.screen.height() != height or self.screen.minimumHeight() != height:
            self.screen.setFixedHeight(height)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    # Visibility -----------------------------------------------------------------------------
    def _visible(self):
        window = self.window()
        return self.isVisible() and not (window and window.isMinimized())

    def showEvent(self, event):
        super().showEvent(event)
        window = self.window()
        if window is not self._window:
            if self._window is not None:
                self._window.removeEventFilter(self)
            self._window = window
            window.installEventFilter(self)
        self.sync_timers()
        self.refresh()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._hidden()

    def eventFilter(self, watched, event):
        if watched is self._window and event.type() in (C.QEvent.WindowStateChange, C.QEvent.Hide, C.QEvent.Show):
            C.QTimer.singleShot(0, self, self._hidden)
        return False

    def _hidden(self):
        if not self._visible():
            if self.control:
                self.release("Control released because the desktop was hidden.")
            if self.take_job is not None:
                self._abandon_take()
                self._note("Takeover cancelled because the desktop was hidden.")
            self.review = None
        self.sync_timers()
        self.render()

    def sync_timers(self):
        visible = not self.closed and self.session is not None and self._visible()
        for timer, active in ((self.frame_timer, visible and self.watching and self.can_preview),
                              (self.status_timer, visible),
                              (self.tick_timer, bool(self.control or self.review or self.jobs))):
            if active and not timer.isActive():
                timer.start()
            elif not active and timer.isActive():
                timer.stop()

    # Background calls -----------------------------------------------------------------------
    def _start(self, kind, name, arguments, extra=None, job=None):
        self.serial += 1
        key = (self.generation, kind, self.serial, extra)
        job = job or _Call(key, self.service, name, arguments)
        job.key = key
        job.signals.done.connect(self._finished, Qt.QueuedConnection)
        job.started = time.monotonic()
        if kind != "release":
            self.jobs[kind] = job
        self.pending.add(job)
        self.pool.start(job)
        self.sync_timers()
        return job

    @C.Slot(object, object, object)
    def _finished(self, key, result, error):
        generation, kind, serial, extra = key
        job = next((j for j in self.pending if j.key == key), None)
        self.pending.discard(job)
        if kind == "take":
            self._take_done(job, generation, result, error)
            return
        if kind == "release":
            if error is not None and generation == self.generation and not self.closed:
                self._note("Release was not confirmed. The desktop ends control after 60 s without input.", True)
                self.render()
            return
        current = self.jobs.get(kind)
        if current is None or current.key != key or generation != self.generation or self.closed:
            return
        del self.jobs[kind]
        if kind == "frame":
            self._frame_done(result, error)
        elif kind == "status":
            self._status_done(result, error)
        elif kind == "review":
            self._review_done(result, error)
        elif kind == "input":
            self._input_done(extra, error)
        self.sync_timers()

    def _tick(self):
        now = time.monotonic()
        for kind, job in list(self.jobs.items()):
            if now - job.started > LIMITS.get(kind, 30):
                # Forget a stuck call. Its late result fails the key check.
                del self.jobs[kind]
                if kind == "input":
                    self._drop_control("The desktop stopped answering, so input was given up.")
                elif kind == "review":
                    self._note("The desktop status did not arrive. Try again.", True)
        if self.review and time.monotonic() - self.review_at > REVIEW_TTL:
            self.review = None
            self._note("The review expired. Take control again to see the current status.")
        if self.control and time.monotonic() >= self.control_until:
            self.release("Control ended after a minute without input.")
        self.render()
        self.sync_timers()

    # Frames ---------------------------------------------------------------------------------
    def set_watching(self, on):
        on = bool(on) and self.session is not None and self.can_preview and not self.closed
        if on == self.watching:
            self.render()
            return
        self.watching = on
        if not on:
            if self.control:
                self.release("Control released because you stopped watching.")
            self._abandon_take()
            self.review = None
            self.frame_at, self.frame_error = 0.0, ""
            self.screen.show_frame(message="")
            self.jobs.pop("frame", None)
        self.render()
        self.sync_timers()
        if on:
            self.poll_frame()

    def poll_frame(self):
        if (self.closed or self.session is None or not self.watching or not self.can_preview
                or not self._visible() or "frame" in self.jobs):
            return
        self._start("frame", "preview", {"session": self.session})

    def _frame_done(self, result, error):
        if not self.watching:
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
                self.watching = False
            message = str(error)
            self.frame_error = ("The desktop appears while the coding VM is running."
                                if isinstance(error, ValueError) and "running coding desktop" in message
                                else _reason(error, "the desktop"))
            self.frame_at = 0.0
            self.screen.show_frame(message=self.frame_error)
            self.frame_timer.setInterval(FRAME_RETRY)
            self.queue.clear()
        else:
            self.frame_error = ""
            self.frame_timer.setInterval(FRAME_INTERVAL)
            if frame is not None and frame[0] > self.frame_at:
                self.frame_at = frame[0]
                self.screen.show_frame(frame[1])
            elif frame is None and not self.frame_at:
                self.screen.show_frame(message="Waiting for a desktop frame…")
        self.render()
        self._pump()

    def seen(self):
        """True while a fresh frame of this session is on screen."""
        return (not self.closed and self.session is not None and self.watching and self.can_preview
                and self._visible() and not self.frame_error and self.frame_at > 0
                and not self.screen.image.isNull() and time.time() - self.frame_at <= FRAME_STALE)

    # Status and takeover --------------------------------------------------------------------
    def poll_status(self):
        if self.closed or self.session is None or not self._visible() or "status" in self.jobs \
                or not _allowed(self.service, "desktop_status", self.session):
            return
        self._start("status", "desktop_status", {"session": self.session})

    def _status_done(self, result, error):
        if error is None:
            try:
                self.status, self.status_error = read_status(result), ""
                self.status_timer.setInterval(STATUS_INTERVAL)
            except ValueError as exc:
                error = exc
        if error is not None:
            self.status = None
            self.status_error = (one_line(error, 200) if type(error) is ValueError
                                 else _reason(error, "the desktop status"))
            self.status_timer.setInterval(STATUS_RETRY)
        self.render()

    def request_take(self):
        if not self.can_take or self.control or self.take_job is not None or "review" in self.jobs:
            return
        if not self.seen():
            self._note("Watch the live desktop before taking control.", True)
            return
        self.review = None
        self._note("Reading the current desktop status…")
        self._start("review", "desktop_status", {"session": self.session})
        self.render()

    def _review_done(self, result, error):
        status = None
        if error is None:
            try:
                status = read_status(result)
            except ValueError as exc:
                error = exc
        if error is not None:
            self._note("Cannot review the desktop. " + _reason(error, "the desktop status"), True)
            self.render()
            return
        self.status, self.status_error = status, ""
        if status["controlled"]:
            self._note("Another operator controls this desktop. Try again after they release it.", True)
        elif status["state"] != "running" or status["paused"]:
            self._note("Input is available while the desktop is running and not paused.", True)
        elif not self.seen():
            self._note("Watch the live desktop before taking control.", True)
        else:
            self.review, self.review_at = status, time.monotonic()
            self._note("")
        self.render()

    def review_summary(self):
        status = self.review or {}
        parts = [f"Take exclusive input for session {self.session[:8]}…" if self.session else ""]
        times = []
        if status.get("started_at"):
            times.append(f"running since {_clock(status['started_at'])}")
        if status.get("expires_at"):
            times.append(f"lease ends {_clock(status['expires_at'])}")
        if times:
            parts.append(", ".join(times).capitalize() + ".")
        if status.get("pending_package"):
            parts.append("A package request is waiting for review.")
        parts.append("Clicks and keys go straight to the guest. Control ends after 60 s without input, "
                     "and when you release, hide this panel or switch sessions.")
        return " ".join(p for p in parts if p)

    def cancel_review(self):
        self.review = None
        self._note("")
        self.render()

    def confirm_take(self):
        review = self.review
        if not review or not self.can_take or self.control or self.take_job is not None:
            return
        self.review = None
        if not self.seen():
            self._note("The desktop is no longer live. Watch it, then take control again.", True)
            self.render()
            return
        job = _Take(None, self.service, self.session, review["token"])
        self.take_job = self._start("take", "desktop_take", None, extra=self.session, job=job)
        self.jobs.pop("take", None)
        self._note("Taking control…")
        self.render()

    def _abandon_take(self):
        job, self.take_job = self.take_job, None
        if job is not None:
            control = job.abandon()
            if control:
                self._send_release(job.session, control)

    def _take_done(self, job, generation, result, error):
        control = job.claim() if job is not None else None
        current = job is not None and job is self.take_job
        if current:
            self.take_job = None
        live = current and generation == self.generation and not self.closed and job.session == self.session
        if control and not (live and self.seen() and not self.control):
            self._send_release(job.session if job else self.session, control)
            if live:
                self._note("The desktop was not live when control arrived, so it was released.", True)
                self.render()
            return
        if not live:
            return
        if error is not None or not control:
            message = _reason(error, "desktop input") if error else "The desktop did not grant control."
            if "token" in message.lower() or "review" in message.lower() or "changed" in message.lower():
                message = "The desktop changed since your review. Take control again. " + message
            self._note("Not taken. " + message, True)
            self.poll_status()
        else:
            self.control = control
            self.control_until = time.monotonic() + CONTROL_IDLE
            self._note("You control this desktop. Click the frame or type to send input.")
            self.screen.setFocus(Qt.OtherFocusReason)
            self.control_changed.emit(True)
        self.render()
        self.sync_timers()

    def release(self, reason="Control released."):
        control, self.control = self.control, None
        self.queue.clear()
        if control and self.session:
            self._send_release(self.session, control)
            self.control_changed.emit(False)
        if reason and control:
            self._note(reason)
        self.render()
        self.sync_timers()

    def _drop_control(self, reason):
        """Forget control the desktop no longer honours, and still ask it to release."""
        self.release("")
        self._note(reason, True)

    def _send_release(self, session, control):
        if session and control:
            self._start("release", "desktop_release", {"session": session, "control": control})

    # Input ----------------------------------------------------------------------------------
    def input_ready(self):
        return bool(self.control) and self.seen()

    def _enqueue(self, op, params):
        if not self.input_ready():
            self._note("Input is sent only while you control a live, visible desktop.", True)
            self.render()
            return False
        if op == "type" and self.queue and self.queue[-1][0] == "type" \
                and len(self.queue[-1][1]["text"]) + len(params["text"]) <= MAX_TYPE:
            self.queue[-1][1]["text"] += params["text"]
        elif len(self.queue) >= MAX_QUEUE:
            self._note("Input is arriving faster than the desktop accepts it. Wait a moment.", True)
            return False
        else:
            self.queue.append((op, dict(params)))
        self._pump()
        return True

    def _pump(self):
        if not self.queue or "input" in self.jobs:
            return
        if not self.input_ready():
            self.queue.clear()
            if self.control:
                self._note("Input paused until the frame is live again.", True)
            self.render()
            return
        op, params = self.queue.pop(0)
        self._start("input", OPS[op], dict(params, session=self.session, control=self.control), extra=op)

    def _input_done(self, op, error):
        if error is None:
            self.control_until = time.monotonic() + CONTROL_IDLE
            if self.note_error:
                self._note("")
            self._pump()
            self.render()
            return
        message = str(error)
        if isinstance(error, PermissionError) or "Take control" in message or "running local" in message:
            self._drop_control("Control ended. " + _reason(error, "desktop input"))
        else:
            self.queue.clear()
            self._note("Not sent. " + _reason(error, "desktop input"), True)
        self.render()

    def send_click(self, x, y):
        if type(x) is not int or type(y) is not int or self.screen.image.isNull() \
                or not (0 <= x < self.screen.image.width() and 0 <= y < self.screen.image.height()):
            return False
        return self._enqueue("click", {"x": x, "y": y})

    def send_key(self, chord):
        try:
            inputs.chord(chord)
        except (ValueError, AttributeError):
            self._note("Use a chord such as ctrl+alt+t, super+ret or f5.", True)
            return False
        return self._enqueue("key", {"key": chord.lower()})

    def send_text(self, text):
        if not isinstance(text, str) or not text:
            return False
        try:
            inputs.typing(text)
        except ValueError as exc:
            self._note(str(exc), True)
            return False
        return self._enqueue("type", {"text": text})

    def _keyed(self, action):
        kind, value = action
        (self.send_key if kind == "key" else self.send_text)(value)

    def type_text(self):
        text = self.type_entry.text()
        if text and self.send_text(text):
            self.type_entry.clear()

    def send_chord(self):
        chord = self.key_entry.text().strip().lower()
        if chord and self.send_key(chord):
            self.key_entry.clear()

    # Rendering ------------------------------------------------------------------------------
    def _note(self, text, error=False):
        self.note_text, self.note_error = text, bool(error and text)

    def render(self):
        session = self.session
        status = self.status
        if session is None:
            state, tone = ("Closed" if self.closed else "No session"), "muted"
        elif self.control:
            state, tone = "You control", "peach"
        elif self.status_error:
            state, tone = "Unavailable", "red"
        elif status is None:
            state, tone = "Checking…", "muted"
        elif status["controlled"]:
            state, tone = "In use", "peach"
        elif status["paused"] or status["state"] == "suspended":
            state, tone = ("Paused" if status["paused"] else "Suspended"), "peach"
        elif status["state"] == "running":
            state, tone = "Running", "mint"
        else:
            state, tone = status["state"].replace("_", " ").title() or "Unknown", "muted"
        self.state_label.setText(state)
        _tone(self.state_label, tone)

        self.watch_button.blockSignals(True)
        self.watch_button.setChecked(self.watching)
        self.watch_button.blockSignals(False)
        self.watch_button.setEnabled(session is not None and self.can_preview and not self.closed)
        self.watch_button.setText("Stop" if self.watching else "Watch")
        self.watch_button.setToolTip("Stop frames and give up input" if self.watching else
                                     "Request frames from this desktop while it is on screen")

        if session is None:
            hint = "Select a local coding session to see its desktop."
        elif not self.can_preview:
            hint = "This connection does not include desktop previews for this session."
        elif not self.watching:
            hint = "Watch to stream frames while this panel is visible. Frames stop when it is hidden."
        elif self.status_error and not self.control:
            hint = self.status_error
        else:
            hint = ""
        self.hint.setText(hint)
        self.hint.setVisible(bool(hint))
        self.screen.setVisible(self.watching)
        self._fit()

        seen = self.seen()
        if self.watching and self.frame_at:
            stale = not seen
            self.screen.dim = stale
            self.screen.message = "Stale · input paused" if stale and self.control else ("Stale" if stale else "")
            self.screen.update()
        elif self.watching and not self.frame_error and self.screen.image.isNull():
            if self.screen.message != "Waiting for a desktop frame…":
                self.screen.show_frame(message="Waiting for a desktop frame…")
        self.screen.set_capturing(self.input_ready())

        busy = self.take_job is not None or "review" in self.jobs
        if self.control:
            left = max(0, int(self.control_until - time.monotonic()))
            control, ctone = (f"Your input · {left}s" if seen else "Your input · paused"), "peach"
        elif busy:
            control, ctone = "Taking…" if self.take_job is not None else "Reviewing…", "muted"
        elif self.review:
            control, ctone = "Review takeover", "peach"
        else:
            control, ctone = "Read-only", "mint" if seen else "muted"
        self.control_label.setText(control)
        _tone(self.control_label, ctone)
        self.take_button.setVisible(not self.control)
        self.take_button.setEnabled(self.can_take and seen and not busy and not self.review)
        if not self.can_take and session is not None:
            self.take_button.setToolTip("This connection cannot take desktop input. It needs private and "
                                        "write access to the desktop operations.")
        elif not seen:
            self.take_button.setToolTip("Watch the live desktop before taking control")
        else:
            self.take_button.setToolTip("Review the desktop, then take short-lived exclusive input")
        self.release_button.setVisible(bool(self.control))
        self.review_box.setVisible(bool(self.review))
        if self.review:
            self.review_text.setText(self.review_summary())
        self.confirm_button.setEnabled(bool(self.review) and seen and self.take_job is None)

        ready = self.input_ready()
        for widget in (self.type_entry, self.type_button, self.key_entry, self.key_button,
                       *self.quick_buttons.values()):
            widget.setEnabled(ready)
        note = self.note_text
        if not note and session is not None and not self.can_take:
            note = "Read-only connection: desktop input needs private and write Studio access."
        elif not note and not self.control and session is not None:
            note = "Input is off. Watch the desktop, then Take control."
        self.note.setText(note)
        self.note.setVisible(bool(note))
        _tone(self.note, "error" if self.note_error else "")
        self.setProperty("controlled", bool(self.control))
        self.setProperty("live", seen)
        self.setProperty("reviewing", bool(self.review))
