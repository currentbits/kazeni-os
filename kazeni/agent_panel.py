"""Native agent progress timeline for Kazeni Mission Control.

Everything in a run description comes from a model or a guest and is treated
as untrusted plain text: it is never interpreted as markup, never linkified
and is stripped of control and bidirectional override characters before it is
shown, including in tooltips. The panel only reports the owner's intent to
stop the agent; the VM keeps running so the owner can inspect or finish it.
"""
from datetime import datetime
from html import escape
import time

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .review import safe_text

MINT, PEACH, MUTED, RED = "#93d6b7", "#ffae79", "#95a5a6", "#f28e86"
INK, CODE, DIM = "#f3efe6", "#cfe0da", "#6f8183"

ACTIVE = frozenset({"waiting", "thinking", "working", "approval", "paused", "retrying", "question"})
STATES = {
    "waiting": ("Waiting", PEACH),
    "thinking": ("Thinking", MINT),
    "question": ("Reply in Studio", PEACH),
    "working": ("Working", MINT),
    "approval": ("Approval needed", PEACH),
    "paused": ("Paused", PEACH),
    "suspended": ("Suspended", PEACH),
    "retrying": ("Retrying provider", PEACH),
    "stopped": ("Stopped", MUTED),
    "failed": ("Failed", RED),
    "finished": ("Finished", MINT),
}
PROVIDERS = {"device": "On device", "local": "Local API", "anthropic": "Anthropic", "openai": "OpenAI"}
# kind: (column tag, tag colour, text colour)
KINDS = {
    "status": ("STATUS", MUTED, "#b9c6c4"),
    "command": ("RUN", PEACH, PEACH),
    "output": ("OUTPUT", DIM, "#aebdb8"),
    "message": ("AGENT", MINT, INK),
    "question": ("ASK", PEACH, INK),
    "owner": ("YOU", MINT, INK),
    "package": ("PACKAGE", PEACH, INK),
    "team": ("TEAM", MINT, INK),
    "delegation": ("HANDOFF", PEACH, INK),
    "retry": ("RETRY", PEACH, INK),
    "error": ("ERROR", RED, RED),
    "finish": ("DONE", MINT, MINT),
}
TAG_WIDTH = 8
INDENT = " " * (len("00:00:00  ") + TAG_WIDTH + 1)
MAX_EVENT_CHARS = 16000
MAX_EVENT_LINES = 400
MAX_PROMPT_CHARS = 20000
MAX_BLOCKS = 20000
STOP_RETRY = 10.0         # seconds before a stop request that changed nothing can be repeated

PANEL_STYLE = """
QPlainTextEdit#agentPrompt {background:#162123; color:#f3efe6; border:1px solid #2b3739;
  border-radius:8px; padding:6px 8px}
QProgressBar#agentBudget {background:#1b272a; border:none; border-radius:2px}
QProgressBar#agentBudget::chunk {background:#ffae79; border-radius:2px}
QLabel#agentEmpty {color:#99aaab}
QPushButton#agentLatest {padding:3px 10px; min-height:14px; font-size:12px}
"""


def clean(value, limit=MAX_EVENT_CHARS, lines=MAX_EVENT_LINES):
    """Untrusted value -> bounded, display-safe plain text with newlines kept."""
    text = "" if value is None else str(value)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    extra = ""
    if len(text) > limit:
        extra = f"… ({len(text) - limit} more characters)"
        text = text[:limit]
    parts = text.split("\n")
    if len(parts) > lines:
        extra = f"… ({len(parts) - lines} more lines)"
        parts = parts[:lines]
    if extra:
        parts.append(extra)
    return "\n".join(safe_text(part) for part in parts)


def one_line(value, limit=300):
    return " ".join(clean(value, limit, 1).split())


def tip(value):
    """Tooltip that is always rendered as escaped text, never as markup."""
    text = clean(value, 2000, 20)
    return "<qt>" + escape(text).replace("\n", "<br>") + "</qt>" if text else ""


def number(value, default=0):
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return default


def clock(value):
    try:
        return datetime.fromtimestamp(float(value)).strftime("%H:%M:%S")
    except (TypeError, ValueError, OverflowError, OSError):
        return "--:--:--"


def event_key(event):
    if not isinstance(event, dict):
        return ("status", str(event), None)
    return (str(event.get("kind", "status")), str(event.get("text", "")), event.get("time"))


class ElidedLabel(W.QLabel):
    """Plain-text label that elides instead of forcing the panel wider."""

    def __init__(self, name=""):
        super().__init__(objectName=name)
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Preferred)
        self.full = ""

    def set_full(self, text):
        if text != self.full:
            self.full = text
            self.elide()

    def elide(self):
        super().setText(self.fontMetrics().elidedText(self.full, Qt.ElideRight, max(0, self.width())))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.elide()

    def minimumSizeHint(self):
        return C.QSize(0, super().minimumSizeHint().height())


def plain_label(text="", name="", wrap=False):
    item = W.QLabel(objectName=name)
    item.setTextFormat(Qt.PlainText)
    item.setText(text)
    item.setWordWrap(wrap)
    return item


class AgentPanel(W.QWidget):
    """Progress timeline for one agent run, updated by polling set_run()."""
    stop_requested = C.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet(PANEL_STYLE)
        self.run_id = None
        self.header = None
        self.keys = []
        self.stop_at = None          # (monotonic time, state) of the last stop request
        self.state = None

        self.pages = W.QStackedLayout(self)
        empty = W.QWidget()
        box = W.QVBoxLayout(empty)
        box.addStretch()
        self.empty = plain_label("No agent is running in this session.", "agentEmpty", True)
        self.empty.setAlignment(Qt.AlignCenter)
        box.addWidget(self.empty)
        box.addStretch()
        self.pages.addWidget(empty)

        page = W.QWidget()
        layout = W.QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.badge = plain_label()
        self.badge.setSizePolicy(W.QSizePolicy.Fixed, W.QSizePolicy.Preferred)
        self.model = ElidedLabel("muted")
        self.step = plain_label("", "muted")
        self.step.setToolTip("Each model attempt uses one step, including automatic retries.")
        self.step.setSizePolicy(W.QSizePolicy.Fixed, W.QSizePolicy.Preferred)
        self.stop = W.QPushButton("Stop agent  ·  VM stays")
        self.stop.setCursor(Qt.PointingHandCursor)
        self.stop.setToolTip("Stop the agent's next steps. The VM keeps running so you can "
                             "inspect it, use the guest shell, finish or cancel.")
        self.stop.clicked.connect(self.request_stop)
        top = W.QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(self.badge)
        top.addWidget(self.model, 1)
        top.addWidget(self.step)
        top.addWidget(self.stop)
        layout.addLayout(top)
        self.budget = W.QProgressBar(objectName="agentBudget", textVisible=False)
        self.budget.setFixedHeight(4)
        layout.addWidget(self.budget)

        layout.addWidget(plain_label("TASK", "caption"))
        self.prompt = W.QPlainTextEdit(objectName="agentPrompt", readOnly=True)
        self.prompt.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        self.prompt.setMinimumHeight(36)
        self.prompt.setMaximumHeight(78)
        self.prompt.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Maximum)
        layout.addWidget(self.prompt)

        self.count = plain_label("ACTIVITY", "caption")
        self.latest = W.QPushButton("↓  Latest", objectName="agentLatest")
        self.latest.setCursor(Qt.PointingHandCursor)
        self.latest.clicked.connect(self.scroll_to_end)
        policy = self.latest.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.latest.setSizePolicy(policy)
        self.latest.hide()
        caption = W.QHBoxLayout()
        caption.addWidget(self.count)
        caption.addStretch()
        caption.addWidget(self.latest)
        layout.addLayout(caption)
        self.activity = W.QPlainTextEdit(objectName="code", readOnly=True)
        self.activity.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        self.activity.setMaximumBlockCount(MAX_BLOCKS)
        self.activity.setLineWrapMode(W.QPlainTextEdit.WidgetWidth)
        self.activity.setWordWrapMode(G.QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.activity.setUndoRedoEnabled(False)
        self.activity.setMinimumHeight(60)
        self.activity.setPlaceholderText("Waiting for the agent's first step…")
        bar = self.activity.verticalScrollBar()
        bar.valueChanged.connect(self.update_latest)
        bar.rangeChanged.connect(self.update_latest)
        layout.addWidget(self.activity, 1)
        self.pages.addWidget(page)
        self.formats = {}
        for kind, (_, tag, ink) in KINDS.items():
            self.formats[kind] = (self.char_format(tag, True), self.char_format(ink))
        self.time_format = self.char_format(DIM)
        self.set_run(None)

    @staticmethod
    def char_format(color, bold=False):
        fmt = G.QTextCharFormat()
        fmt.setForeground(G.QColor(color))
        if bold:
            fmt.setFontWeight(G.QFont.Bold)
        return fmt

    def minimumSizeHint(self):
        return C.QSize(360, 240)

    # -- public ---------------------------------------------------------------

    def set_run(self, info):
        if not isinstance(info, dict):
            self.run_id = self.header = self.state = self.stop_at = None
            self.keys = []
            self.prompt.clear()
            self.activity.clear()
            self.latest.hide()
            self.pages.setCurrentIndex(0)
            return
        self.pages.setCurrentIndex(1)
        provider = str(info.get("provider") or "")
        model = str(info.get("model") or "")
        prompt = str(info.get("prompt") or "")
        run_id = (provider, model, prompt)
        if run_id != self.run_id:
            self.run_id = run_id
            self.stop_at = None
            self.header = None
            self.keys = []
            self.activity.clear()
            self.prompt.setPlainText(clean(prompt, MAX_PROMPT_CHARS, 200) or "No task description")
        self.update_header(info, provider, model)
        events = info.get("events")
        self.update_events(events if isinstance(events, list) else [])

    def is_active(self):
        return self.state in ACTIVE

    # -- header ---------------------------------------------------------------

    def update_header(self, info, provider, model):
        state = str(info.get("state") or "")
        step, limit = number(info.get("step")), number(info.get("limit"))
        if self.stop_at and (state != self.stop_at[1] or time.monotonic() - self.stop_at[0] > STOP_RETRY):
            self.stop_at = None
        header = (state, step, limit, self.stop_at is not None)
        if header == self.header:
            return
        self.header = header
        self.state = state
        text, color = STATES.get(state, (one_line(state, 40).capitalize() or "Unknown", MUTED))
        self.badge.setText("●  " + text)
        self.badge.setStyleSheet(f"color:{color}; font-size:13px; font-weight:650; padding:4px 0")
        source = PROVIDERS.get(provider, one_line(provider, 40).capitalize() or "Unknown provider")
        name = one_line(model, 200) or "default model"
        self.model.set_full(f"{source}  ·  {name}")
        self.model.setToolTip(tip(f"{source} · {name}"))
        if limit:
            self.step.setText(f"Step {min(step, limit)} of {limit}")
            self.budget.setRange(0, limit)
            self.budget.setValue(min(step, limit))
            self.budget.show()
        else:
            self.step.setText(f"Step {step}" if step else "")
            self.budget.hide()
        self.step.setVisible(bool(self.step.text()))
        active = state in ACTIVE
        stopping = self.stop_at is not None
        self.stop.setVisible(active)
        self.stop.setEnabled(active and not stopping)
        self.stop.setText("Stopping…" if stopping else "Stop agent  ·  VM stays")

    def request_stop(self):
        if not self.is_active() or self.stop_at is not None:
            return
        self.stop_at = (time.monotonic(), self.state)
        self.header = None
        self.stop.setEnabled(False)
        self.stop.setText("Stopping…")
        self.stop_requested.emit()

    # -- activity -------------------------------------------------------------

    def update_events(self, events):
        keys = [event_key(event) for event in events]
        old = self.keys
        if keys == old:
            return
        start = None
        if keys[:len(old)] == old:
            start = len(old)
        elif old:
            # The source may drop its oldest events; continue after the overlap.
            last = old[-1]
            for index in range(len(keys) - 1, -1, -1):
                if keys[index] == last:
                    if keys[:index + 1] == old[-(index + 1):]:
                        start = index + 1
                    break
        bar = self.activity.verticalScrollBar()
        follow = start is None or bar.value() >= bar.maximum() - 4
        if start is None:
            self.activity.clear()
            start = 0
            follow = True
        cursor = G.QTextCursor(self.activity.document())
        cursor.movePosition(G.QTextCursor.End)
        cursor.beginEditBlock()
        for kind, text, stamp in keys[start:]:
            self.write(cursor, kind, text, stamp)
        cursor.endEditBlock()
        self.keys = keys
        noun = "event" if len(keys) == 1 else "events"
        self.count.setText(f"ACTIVITY    {len(keys)} {noun}" if keys else "ACTIVITY")
        if follow:
            self.scroll_to_end()
        self.update_latest()

    def write(self, cursor, kind, text, stamp):
        tag, tag_format, text_format = (KINDS[kind][0], *self.formats[kind]) if kind in KINDS else (
            one_line(kind, TAG_WIDTH).upper() or "EVENT", *self.formats["status"])
        if not cursor.atStart():
            cursor.insertBlock()
        cursor.insertText(clock(stamp) + "  ", self.time_format)
        cursor.insertText(f"{tag[:TAG_WIDTH]:<{TAG_WIDTH}} ", tag_format)
        body = clean(text)
        if kind == "command":
            body = "$ " + body
        lines = body.split("\n") or [""]
        cursor.insertText(lines[0], text_format)
        for line in lines[1:]:
            cursor.insertBlock()
            cursor.insertText(INDENT + line, text_format)

    def scroll_to_end(self):
        bar = self.activity.verticalScrollBar()
        bar.setValue(bar.maximum())

    def update_latest(self, *_):
        bar = self.activity.verticalScrollBar()
        self.latest.setVisible(bool(self.keys) and bar.value() < bar.maximum() - 4)
