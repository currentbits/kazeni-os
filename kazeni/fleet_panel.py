"""Native fleet overview for Kazeni Mission Control.

The panel renders what the window hands it once a second: task records from
``Mission.tasks()``, host resource figures and the latest guest desktop captures.
It uses that snapshot for the overview, desktop comparison and graph. Every string that
comes from a task, agent or guest is shown as plain text (labels use
``Qt.PlainText`` and tooltips are escaped), and PNG frames are decoded only by
Qt's image reader. Widgets are updated in place so scroll position and
keyboard focus survive the periodic refresh.

The panel only reports owner intent through signals. The window decides what
opening a task, cancelling a fleet or creating one actually does.
"""
import time

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .agent_panel import PROVIDERS, STATES, number, one_line, tip
from .controller import ROOT
from .task_graph import task_graphs

MINT, PEACH, MUTED, RED = "#92d8bd", "#ffb17a", "#95a5a6", "#f28e86"
INK, DIM, TRACK = "#f7f2e7", "#6f8183", "#263336"
SCREEN = "#090f10"

TILE_MIN = 236            # narrowest live card before the grid drops a column
TILE_GAP = 14
PREVIEW_HEIGHT = 166
CLOSED_SESSIONS = 4       # closed standalone sessions kept in Recent
CLOSED_FLEETS = 1         # closed fleets kept in Recent
LIVE = frozenset({"suspending", "suspended", "resuming", "queued", "provisioning", "running", "exporting", "cleaning"})

FLEET_STYLE = """
QWidget#fleetPanel, QWidget#fleetContent {background:#131a1c}
QScrollArea#fleetScroll {background:transparent; border:none}
QLabel#fleetCaption {color:#94a5a7; letter-spacing:1.4px; font-size:11px; font-weight:700}
QLabel#fleetHeading {font-size:23px; font-weight:750}
QLabel#fleetMuted {color:#99aaab; font-size:13px}
QLabel#fleetDim {color:#7d8e90; font-size:12px}
QLabel#fleetValue {font-size:15px; font-weight:700}
QLabel#fleetTitle {font-size:14px; font-weight:700}
QLabel#fleetGroupTitle {font-size:17px; font-weight:750}
QLabel#fleetSection {color:#94a5a7; letter-spacing:1.4px; font-size:11px; font-weight:700}
QLabel#fleetCount {color:#7d8e90; font-size:11px; font-weight:700}
QFrame#fleetStat {background:#152022; border:1px solid #243133; border-radius:10px}
QFrame#fleetGroup {background:#141d1f; border:1px solid #263336; border-radius:14px}
QFrame#fleetGroup[closed="true"] {background:#121a1c; border-color:#212c2e}
QFrame#fleetTile {background:#1c2729; border:1px solid #2a3739; border-radius:12px}
QFrame#fleetTile:hover {background:#1c2a2d; border-color:#3c4d50}
QFrame#fleetTile:focus {border-color:#ffb17a}
QFrame#fleetTile[attention="true"] {border-color:#74543f}
QFrame#fleetRow {background:transparent; border:1px solid transparent; border-radius:9px}
QFrame#fleetRow:hover {background:#1a2629}
QFrame#fleetRow:focus {border-color:#ffb17a}
QFrame#fleetEmpty {background:#141d1f; border:1px dashed #2f3d40; border-radius:14px}
QPushButton#fleetCta {background:#ffb17a; border:1px solid #ffb17a; color:#271d19;
  font-weight:750; border-radius:9px; padding:9px 18px; min-height:20px}
QPushButton#fleetCta:hover {background:#ffbf96; border-color:#ffbf96}
QPushButton#fleetCta:focus {border-color:#f7f2e7}
QPushButton#fleetCancel {background:transparent; color:#f28e86; border:1px solid #5a3a37;
  border-radius:8px; padding:5px 12px; min-height:16px; font-size:12px; font-weight:650}
QPushButton#fleetCancel:hover {background:#2a1d1c; border-color:#f28e86}
QPushButton#fleetCancel:focus {border-color:#f7f2e7}
QPushButton#fleetCancel:disabled {color:#657578; border-color:#293437}
QLabel#fleetPill {border-radius:9px; padding:2px 9px; font-size:11px; font-weight:750}
QPushButton#fleetViewButton, QComboBox#fleetDesktopSelector {background:#1c2729;
  border:1px solid #334043; border-radius:9px; padding:8px 12px; min-height:20px;
  color:#f7f2e7; font-weight:650}
QPushButton#fleetViewButton:hover, QComboBox#fleetDesktopSelector:hover {border-color:#627477}
QPushButton#fleetViewButton:focus, QComboBox#fleetDesktopSelector:focus {border-color:#ffb17a}
QComboBox#fleetDesktopSelector:disabled {color:#95a5a6; border-color:#293437}
QFrame#fleetComparePane {background:#1c2729; border:1px solid #2a3739; border-radius:12px}
QPushButton#fleetCompareScreen {padding:0; min-height:228px; border:1px solid transparent;
  border-radius:10px; background:transparent}
QPushButton#fleetCompareScreen:hover {background:#243335; border-color:#3c4d50}
QPushButton#fleetCompareScreen:focus {border-color:#ffb17a}
QLabel#fleetOpenSession {color:#ffb17a; font-size:13px; font-weight:650}
QPushButton#fleetGraphNode {background:#1c2729; border:1px solid #39494c;
  border-radius:12px; padding:0}
QPushButton#fleetGraphNode[attention="true"] {background:#282320; border-color:#74543f}
QPushButton#fleetGraphNode:hover {background:#253234; border-color:#93a9a7}
QPushButton#fleetGraphNode:focus {border:2px solid #ffb17a}
QScrollArea#fleetGraphScroll {background:transparent; border:1px solid #2a3739; border-radius:13px}
"""


def text_label(text="", name="", wrap=False):
    item = W.QLabel(objectName=name)
    item.setTextFormat(Qt.PlainText)
    item.setText(text)
    item.setWordWrap(wrap)
    return item


def clear_text(value, limit=300):
    return one_line(value, limit) if value is not None else ""


def task_name(task):
    title = clear_text(task.get("title"), 120)
    if title:
        return title
    if task.get("agent"):
        return "Coding agent"
    return "Coding session" if task.get("mode") == "coding" else "Git report"


def is_live(task):
    return task.get("state") in LIVE


def package_name(value):
    if isinstance(value, dict):
        value = value.get("name") or value.get("package") or ""
    return clear_text(value, 80) if value not in (True, None) else ""


def delegation_request(task):
    request = task.get("delegation")
    return request if isinstance(request, dict) and request.get("id") else None


def task_status(task):
    """(label, colour) for a task, matching the window's sidebar wording."""
    state = task.get("state")
    if state == "closed":
        outcome = task.get("outcome")
        return {"success": ("Completed", MINT), "failed": ("Failed", RED)}.get(
            outcome, (clear_text(outcome or "closed", 40).capitalize(), MUTED))
    if state in ("exporting", "cleaning"):
        return "Finishing", MUTED
    if needs_owner(task):
        return "Approval needed", PEACH
    if task.get("paused"):
        return "Paused", PEACH
    if state == "queued":
        return "Queued", PEACH
    if state == "provisioning":
        return ("Retrying startup" if task.get("boot_attempt") == 2 else "Starting"), PEACH
    run = task.get("agent")
    if isinstance(run, dict) and state == "running":
        return STATES.get(run.get("state"), (clear_text(run.get("state") or "Running", 40).capitalize(), MINT))
    return clear_text(state or "unknown", 40).capitalize(), MINT if state == "running" else MUTED


def needs_owner(task):
    return is_live(task) and bool(task.get("pending_package") or delegation_request(task))


def minutes_left(task, now):
    try:
        remaining = float(task.get("expires_at")) - now
    except (TypeError, ValueError):
        return ""
    if remaining <= 0:
        return "Lease ending"
    if remaining < 90:
        return "Under 2 min left"
    return f"{int(remaining // 60)} min left"


def task_detail(task, resources, now):
    """One factual line: why it waits, what the agent is doing, or how it ended."""
    state = task.get("state")
    if state == "closed":
        error = clear_text(task.get("error"), 200)
        if error:
            return error
        closed = task.get("closed_at")
        return "Closed " + time.strftime("%d %b, %H:%M", time.localtime(closed)) if closed else "Closed"
    if task.get("pending_package"):
        name = package_name(task.get("pending_package"))
        return f"Package request · {name}" if name else "Waiting for your package approval"
    if delegation_request(task):
        return "Waiting for your delegation approval"
    for key in ("waiting", "reason", "queue_reason"):
        reason = clear_text(task.get(key), 200)
        if reason:
            return reason
    if state == "queued":
        active, limit = number(resources.get("active")), number(resources.get("limit"))
        if limit and active >= limit:
            return f"Waiting for a VM slot · {active} of {limit} in use"
        return "Waiting to start"
    if state == "provisioning":
        return "Booting the disposable desktop"
    if state in ("exporting", "cleaning"):
        return "Exporting results and shutting down"
    if task.get("paused"):
        return "Paused in the guest"
    run = task.get("agent")
    if isinstance(run, dict):
        model = clear_text(run.get("model"), 60)
        source = PROVIDERS.get(run.get("provider"), "")
        return " · ".join(p for p in (f"{source} {model}".strip(), minutes_left(task, now)) if p)
    return minutes_left(task, now)


def agent_step(task):
    run = task.get("agent")
    if not isinstance(run, dict):
        return 0, 0
    step, limit = number(run.get("step")), number(run.get("limit"))
    return min(step, limit) if limit else step, limit


def gib(mib):
    value = number(mib)
    return f"{value / 1024:.1f} GiB" if value >= 1024 else f"{value} MiB"


class Activatable(W.QFrame):
    """A focusable card or row: click, Return, Enter or Space activates it."""
    def __init__(self, name):
        super().__init__(objectName=name)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAttribute(Qt.WA_Hover)
        self.setAttribute(Qt.WA_StyledBackground)
        self._pressed = False

    def activate(self):
        raise NotImplementedError

    def mousePressEvent(self, event):
        self._pressed = event.button() == Qt.LeftButton
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if self._pressed and event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.activate()
        self._pressed = False
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.activate()
        else:
            super().keyPressEvent(event)


def restyle(widget, prop, value):
    if widget.property(prop) != value:
        widget.setProperty(prop, value)
        widget.style().unpolish(widget)
        widget.style().polish(widget)


class Line(W.QLabel):
    """Single plain-text line that elides to its width and keeps the full text."""
    def __init__(self, name=""):
        super().__init__(objectName=name)
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Preferred)
        self.setMinimumWidth(8)
        self.full = ""

    def show_text(self, text):
        if text != self.full:
            self.full = text
            self._elide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def _elide(self):
        shown = self.fontMetrics().elidedText(self.full, Qt.ElideRight, max(0, self.width()))
        if shown != self.text():
            self.setText(shown)


class Dot(W.QWidget):
    def __init__(self, size=8):
        super().__init__()
        self.setFixedSize(size, size)
        self.color = MUTED

    def set_color(self, color):
        if color != self.color:
            self.color = color
            self.update()

    def paintEvent(self, event):
        p = G.QPainter(self)
        p.setRenderHint(G.QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(G.QColor(self.color))
        p.drawEllipse(self.rect())
        p.end()


class Meter(W.QWidget):
    """Thin rounded bar split into coloured segments: [(count, colour), ...] of a total."""
    def __init__(self, height=4):
        super().__init__()
        self.setFixedHeight(height)
        self.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Fixed)
        self.parts, self.total = [], 0

    def set_parts(self, parts, total):
        parts = [(n, c) for n, c in parts if n > 0]
        if (parts, total) != (self.parts, self.total):
            self.parts, self.total = parts, total
            self.update()

    def paintEvent(self, event):
        p = G.QPainter(self)
        p.setRenderHint(G.QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        radius = self.height() / 2
        path = G.QPainterPath()
        path.addRoundedRect(C.QRectF(self.rect()), radius, radius)
        p.setClipPath(path)
        p.fillRect(self.rect(), G.QColor(TRACK))
        if self.total:
            x = 0.0
            for count, colour in self.parts:
                width = self.width() * count / self.total
                p.fillRect(C.QRectF(x, 0, width, self.height()), G.QColor(colour))
                x += width
        p.end()


class Slots(W.QWidget):
    """VM slot pips: reserved slots across projects, out of the host limit."""
    def __init__(self):
        super().__init__()
        self.active, self.limit = 0, 0
        self.setFixedHeight(8)

    def set_slots(self, active, limit):
        if (active, limit) != (self.active, self.limit):
            self.active, self.limit = active, limit
            self.setMinimumWidth(max(8, min(limit, 12) * 14))
            self.update()

    def paintEvent(self, event):
        p = G.QPainter(self)
        p.setRenderHint(G.QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        count = min(self.limit, 12)
        if count:
            width = min(22.0, (self.width() - 4 * (count - 1)) / count)
            for i in range(count):
                full = i < self.active
                p.setBrush(G.QColor(PEACH if full else TRACK))
                p.drawRoundedRect(C.QRectF(i * (width + 4), 1, width, 6), 3, 3)
        p.end()


class Preview(W.QWidget):
    """Show the whole guest desktop, including its bar and notification area."""
    def __init__(self, stretch=False):
        super().__init__()
        if stretch:
            self.setMinimumHeight(190)
            self.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Expanding)
        else:
            self.setFixedHeight(PREVIEW_HEIGHT)
            self.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Fixed)
        self.frame = G.QPixmap()
        self.data = None
        self.message = ""
        self.live = False
        self.badge = ""

    def set_frame(self, data):
        """Decode only when the bytes change; drop frames that fail to decode."""
        if data == self.data:
            return
        self.data = data
        image = G.QPixmap()
        if isinstance(data, G.QImage):
            image = G.QPixmap.fromImage(data)
        elif data and not image.loadFromData(bytes(data), "PNG"):
            image = G.QPixmap()
        self.frame = image
        self.update()

    def set_state(self, message, live, badge):
        if (message, live, badge) != (self.message, self.live, self.badge):
            self.message, self.live, self.badge = message, live, badge
            self.update()

    def paintEvent(self, event):
        p = G.QPainter(self)
        p.setRenderHint(G.QPainter.Antialiasing)
        p.setRenderHint(G.QPainter.SmoothPixmapTransform)
        rect = C.QRectF(self.rect())
        path = G.QPainterPath()
        path.addRoundedRect(rect, 9, 9)
        p.setClipPath(path)
        p.fillRect(self.rect(), G.QColor(SCREEN))
        if not self.frame.isNull():
            size = self.frame.size().scaled(self.size(), Qt.KeepAspectRatio)
            target = C.QRect((self.width() - size.width()) // 2, (self.height() - size.height()) // 2,
                             size.width(), size.height())
            p.drawPixmap(target, self.frame)
        else:
            glow = G.QRadialGradient(rect.center(), rect.width() * 0.6)
            glow.setColorAt(0, G.QColor("#16231f"))
            glow.setColorAt(1, G.QColor(SCREEN))
            p.fillRect(self.rect(), glow)
            p.setPen(G.QColor(DIM))
            font = p.font()
            font.setPixelSize(12)
            p.setFont(font)
            p.drawText(self.rect().adjusted(12, 0, -12, 0), Qt.AlignCenter | Qt.TextWordWrap, self.message)
        font = p.font()
        font.setPixelSize(10)
        font.setBold(True)
        font.setLetterSpacing(G.QFont.AbsoluteSpacing, 1.1)
        p.setFont(font)
        x = 10
        for text, ink, fill in (("LIVE" if self.live and not self.frame.isNull() else "", "#10241b", MINT),
                                (self.badge, INK, "#b30b1213")):
            if not text:
                continue
            width = p.fontMetrics().horizontalAdvance(text) + 14
            pill = C.QRectF(x, 10, width, 18)
            p.setPen(Qt.NoPen)
            p.setBrush(G.QColor(fill))
            p.drawRoundedRect(pill, 9, 9)
            p.setPen(G.QColor(ink))
            p.drawText(pill, Qt.AlignCenter, text)
            x += width + 6
        p.end()


class ComparePane(W.QFrame):
    def __init__(self, side):
        super().__init__(objectName="fleetComparePane")
        self.setAttribute(Qt.WA_StyledBackground)
        self.side = side
        self.identity = None
        self.had_capture = False
        self.options = []

        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 10)
        layout.setSpacing(8)
        header = W.QHBoxLayout()
        header.addWidget(text_label(side.upper(), "fleetCaption"))
        header.addStretch()
        self.freshness = text_label("", "fleetPill")
        header.addWidget(self.freshness)
        layout.addLayout(header)

        self.selector = W.QComboBox(objectName="fleetDesktopSelector")
        self.selector.setAccessibleName(f"{side} desktop")
        self.selector.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.selector.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Fixed)
        self.selector.setPlaceholderText("Choose a desktop")
        layout.addWidget(self.selector)

        self.screen = W.QPushButton(objectName="fleetCompareScreen")
        self.screen.setCursor(Qt.PointingHandCursor)
        self.screen.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Expanding)
        action = W.QVBoxLayout(self.screen)
        action.setContentsMargins(1, 1, 1, 1)
        action.setSpacing(5)
        self.preview = Preview(stretch=True)
        self.preview.setAttribute(Qt.WA_TransparentForMouseEvents)
        action.addWidget(self.preview, 1)
        self.open_label = text_label("Open session  →", "fleetOpenSession")
        self.open_label.setContentsMargins(5, 2, 5, 4)
        self.open_label.setAttribute(Qt.WA_TransparentForMouseEvents)
        action.addWidget(self.open_label)
        layout.addWidget(self.screen, 1)

    def set_options(self, options, selected):
        with C.QSignalBlocker(self.selector):
            if options != self.options:
                self.options = options
                self.selector.clear()
                for task_id, name in options:
                    self.selector.addItem(name, task_id)
            self.selector.setCurrentIndex(self.selector.findData(selected) if selected else -1)
        self.selector.setEnabled(bool(options))
        self.selector.setToolTip(tip(self.selector.currentText()))

    def set_desktop(self, task, frame):
        identity = tuple(task.get(key) for key in ("id", "vm_pid", "started_at", "boot_attempt")) if task else None
        if identity != self.identity:
            self.identity = identity
            self.clear_capture()
        self.preview.set_frame(frame if task else None)
        self.screen.setEnabled(bool(task))
        self.open_label.setVisible(bool(task))
        if task:
            name, (status, _) = task_name(task), task_status(task)
            self.screen.setAccessibleName(f"Open session: {name}, {status}")
            self.screen.setToolTip(tip(f"{name}\n{status}\nOpen session"))
        else:
            self.screen.setAccessibleName(f"{self.side} desktop unavailable")
            self.screen.setToolTip("")
        if not task:
            self.set_state("", "No running desktop selected", MUTED, TRACK)
        elif not self.preview.frame.isNull():
            self.had_capture = True
            self.set_state("LIVE", "", "#10241b", MINT)
        elif self.had_capture:
            self.set_state("STALE", "Waiting for a new desktop capture", "#271d19", PEACH)
        else:
            self.set_state("WAITING", "Waiting for the first desktop capture", INK, TRACK)

    def set_state(self, label, message, ink, fill):
        if self.freshness.text() != label:
            self.freshness.setText(label)
            self.freshness.setStyleSheet(f"color:{ink}; background:{fill}")
        self.freshness.setVisible(bool(label))
        self.preview.set_state(message, False, "")

    def clear_capture(self):
        self.had_capture = False
        self.preview.set_frame(None)
        self.set_state("", "", MUTED, TRACK)


class DesktopComparison(W.QScrollArea):
    """Two independent task selectors and read-only views of recent captures."""
    selection_changed = C.Signal()
    open_task = C.Signal(str)

    def __init__(self):
        super().__init__(objectName="fleetScroll")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFrameShape(W.QFrame.NoFrame)
        content = W.QWidget(objectName="fleetContent")
        content.setAttribute(Qt.WA_StyledBackground)
        self.setWidget(content)
        layout = W.QVBoxLayout(content)
        layout.setContentsMargins(28, 24, 28, 28)
        layout.setSpacing(16)
        header = W.QHBoxLayout()
        title = text_label("Compare desktops", "fleetHeading", True)
        header.addWidget(title, 1)
        self.back = W.QPushButton("←  All desktops", objectName="fleetViewButton")
        self.back.setCursor(Qt.PointingHandCursor)
        header.addWidget(self.back, 0, Qt.AlignTop)
        layout.addLayout(header)
        self.note = text_label("", "fleetMuted", True)
        layout.addWidget(self.note)

        pair = W.QHBoxLayout()
        pair.setSpacing(TILE_GAP)
        self.panes = (ComparePane("Left"), ComparePane("Right"))
        self.selected = [None, None]
        for side, pane in enumerate(self.panes):
            pane.selector.currentIndexChanged.connect(lambda _, side=side: self.choose(side))
            pane.screen.clicked.connect(lambda _, side=side: self.inspect(side))
            pair.addWidget(pane, 1)
        layout.addLayout(pair, 1)

    def choose(self, side):
        selected = self.panes[side].selector.currentData()
        other = 1 - side
        if selected == self.selected[other]:
            self.selected[other] = self.selected[side]
        self.selected[side] = selected
        self.selection_changed.emit()

    def inspect(self, side):
        task_id = self.selected[side]
        if task_id:
            self.open_task.emit(task_id)

    def set_desktops(self, tasks, frames):
        running = {task["id"]: task for task in tasks if task.get("state") == "running"}
        names = {task_id: task_name(task) for task_id, task in running.items()}
        counts = {name: 0 for name in names.values()}
        for name in names.values():
            counts[name] += 1
        options = [(task_id, f"{name} · {clear_text(task_id[:8], 8)}" if counts[name] > 1 else name)
                   for task_id, name in names.items()]
        self.selected = [task_id if task_id in running else None for task_id in self.selected]
        unselected = [task_id for task_id in running if task_id not in self.selected]
        unselected.sort(key=lambda task_id: task_id not in frames)
        for side, pane in enumerate(self.panes):
            if self.selected[side] is None and unselected:
                self.selected[side] = unselected.pop(0)
            task_id = self.selected[side]
            pane.set_options(options, task_id)
            pane.set_desktop(running.get(task_id), frames.get(task_id))
        self.note.setText("Read-only previews. Open a session to control its desktop." if len(running) >= 2 else
                          "Two running sessions are needed to compare desktops. Previews are read-only.")

    def clear_frames(self):
        for pane in self.panes:
            pane.clear_capture()


class GraphNode(W.QPushButton):
    def __init__(self, task_id, canvas):
        super().__init__(canvas, objectName="fleetGraphNode")
        self.task_id = task_id
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Ignored)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(14, 11, 14, 11)
        layout.setSpacing(4)
        self.title = Line("fleetTitle")
        self.model = Line("fleetMuted")
        self.detail = Line("fleetDim")
        self.detail.setStyleSheet("color:#a7b6b7")
        status = W.QHBoxLayout()
        status.setSpacing(6)
        self.dot = Dot(7)
        self.state = Line("fleetPill")
        self.state.setStyleSheet("padding:0")
        status.addWidget(self.dot)
        status.addWidget(self.state, 1)
        layout.addLayout(status)
        for line in (self.title, self.model, self.detail):
            line.setAttribute(Qt.WA_TransparentForMouseEvents)
            layout.addWidget(line)
        self.dot.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.state.setAttribute(Qt.WA_TransparentForMouseEvents)
        layout.addStretch()

    def update_task(self, task, prerequisites, source_missing):
        label, colour = task_status(task)
        if needs_owner(task):
            label, colour = "Approval needed", PEACH
        title = task_name(task)
        agent = task.get("agent")
        agent = agent if isinstance(agent, dict) else {}
        provider = clear_text(agent.get("provider") or task.get("provider"), 60)
        provider = PROVIDERS.get(provider, provider)
        model = clear_text(agent.get("model") or task.get("model"), 200)
        model = " · ".join(filter(None, (provider, model)))
        package = ""
        if is_live(task) and task.get("pending_package"):
            package = " · ".join(filter(None, ("Package request", package_name(task["pending_package"]))))
        request = delegation_request(task) if is_live(task) else None
        delegation = ""
        if request:
            prompt = clear_text(request.get("prompt"), 1200)
            delegation = f"Delegation request · {prompt}" if prompt else "Delegation request"
        role = ("Fleet lead" if task.get("children") else "Fleet assignment" if task.get("parent_id")
                else "Delegated task" if task.get("delegated_from") else "Independent session")
        detail = "Package and delegation requests" if package and delegation else package or delegation
        if not detail:
            detail = (clear_text(task.get("waiting")) if is_live(task) else clear_text(task.get("error"))) or (
                "Delegation source unavailable" if source_missing else role)
        self.title.show_text(title)
        self.model.show_text(model)
        self.model.setVisible(bool(model))
        self.detail.show_text(detail)
        self.state.show_text(label)
        self.dot.set_color(colour)
        restyle(self, "attention", "true" if needs_owner(task) else "false")
        waits = ("Depends on " + ", ".join(prerequisites)) if prerequisites else ""
        self.setAccessibleName(", ".join(filter(None, (title, label, model))))
        self.setAccessibleDescription(". ".join(filter(None, (detail, waits, "Open session"))))
        self.setToolTip(tip("\n".join(filter(None, (
            title, label, model, role, package, delegation, detail if not (package or delegation) else "",
            waits, f"Task {self.task_id}", "Open session")))))

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.click()
        else:
            super().keyPressEvent(event)


class GraphCanvas(W.QWidget):
    """Lay out focusable cards above an arrow diagram."""
    open_task = C.Signal(str)
    CARD_HEIGHT = 105
    MARGIN = 18
    ROW_GAP = 43
    COLUMN_GAP = 16
    MIN_CARD_WIDTH = 174
    MAX_CARD_WIDTH = 290
    RAILS = 5

    def __init__(self):
        super().__init__()
        self.graph = None
        self.nodes = {}
        self.edge_paths = []

    def set_graph(self, graph, tasks):
        order = [key for row in graph.layers for key in row] if graph else []
        wanted = set(order)
        for key in self.nodes.keys() - wanted:
            node = self.nodes.pop(key)
            node.hide()
            node.deleteLater()
        previous = None
        incoming = {key: [] for key in order}
        for source, target in graph.edges if graph else ():
            incoming[target].append(task_name(tasks[source]))
        for key in order:
            if key not in self.nodes:
                node = self.nodes[key] = GraphNode(key, self)
                node.clicked.connect(lambda _, node=node: self.inspect(node))
                node.show()
            node = self.nodes[key]
            task = tasks[key]
            source = task.get("delegated_from")
            node.update_task(task, incoming[key], isinstance(source, str) and source not in tasks)
            if previous is not None and graph != self.graph:
                W.QWidget.setTabOrder(previous, node)
            previous = node
        if graph != self.graph:
            self.graph = graph
            self.arrange()

    def inspect(self, node):
        if self.nodes.get(node.task_id) is node and self.isVisible():
            self.open_task.emit(node.task_id)

    def arrange(self):
        self.edge_paths.clear()
        rows = self.graph.layers if self.graph else ()
        widest = max(map(len, rows), default=0)
        gap, margin = self.COLUMN_GAP, self.MARGIN
        available = max(1, self.width() - 2 * margin)
        compact = widest * self.MIN_CARD_WIDTH + (widest - 1) * gap > available
        if compact:
            rows = tuple((key,) for row in rows for key in row)
            # Leave room for branches when parallel assignments have to stack.
            available = max(1, available - 42)
        column_width = (available + gap) // max(1, widest) - gap if not compact else available
        width = min(self.MAX_CARD_WIDTH, column_width)
        height = self.CARD_HEIGHT
        for i, row in enumerate(rows):
            span = len(row) * (width + gap) - gap
            x = margin + (available - span) // 2
            y = margin + i * (height + self.ROW_GAP)
            for key in row:
                self.nodes[key].setGeometry(x, y, width, height)
                x += width + gap
        for index, (source, target) in enumerate(self.graph.edges if self.graph else ()):
            self.route(self.nodes[source].geometry(), self.nodes[target].geometry(), compact, index)
        self.setMinimumHeight(2 * margin + len(rows) * (height + self.ROW_GAP) - (
            self.ROW_GAP if rows else 0))
        self.update()

    def route(self, source, target, compact, index):
        if compact:
            x = source.right() + 14 + (index % self.RAILS) * 6
            start = C.QPointF(source.right() + 1, source.center().y())
            end = C.QPointF(target.right() + 2, target.center().y())
            path = G.QPainterPath(start)
            path.lineTo(x, start.y())
            path.lineTo(x, end.y())
            arrow_base = C.QPointF(7, 0)
            arrow_side = C.QPointF(0, 4)
        else:
            start = C.QPointF(source.center().x(), source.bottom() + 1)
            end = C.QPointF(target.center().x(), target.top() - 2)
            y = (start.y() + end.y()) / 2
            path = G.QPainterPath(start)
            path.lineTo(start.x(), start.y() + 7)
            path.cubicTo(start.x(), y, end.x(), y, end.x(), end.y() - 10)
            arrow_base = C.QPointF(0, -7)
            arrow_side = C.QPointF(4, 0)
        path.lineTo(end)
        arrow = G.QPolygonF((end, end + arrow_base + arrow_side, end + arrow_base - arrow_side))
        self.edge_paths.append((path, arrow))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.oldSize().width() != event.size().width():
            self.arrange()

    def paintEvent(self, event):
        painter = G.QPainter(self)
        painter.setRenderHint(G.QPainter.Antialiasing)
        painter.fillRect(event.rect(), G.QColor("#101819"))
        area = event.rect()
        painter.setPen(G.QPen(G.QColor("#2b393b"), 2, Qt.SolidLine, Qt.RoundCap))
        for x in range(area.left() // 20 * 20 + 1, area.right() + 1, 20):
            for y in range(area.top() // 20 * 20 + 1, area.bottom() + 1, 20):
                painter.drawPoint(x, y)
        colour = G.QColor("#7fa8a0")
        pen = G.QPen(colour, 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        painter.setPen(Qt.NoPen)
        painter.setBrush(colour)
        for line, arrow in self.edge_paths:
            painter.strokePath(line, pen)
            painter.drawPolygon(arrow)
        painter.end()


class DependencyGraph(W.QWidget):
    open_task = C.Signal(str)

    def __init__(self):
        super().__init__()
        self.tasks, self.graphs, self.options = {}, {}, []
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(12)
        header = W.QHBoxLayout()
        header.addWidget(text_label("Task dependencies", "fleetHeading", True), 1)
        self.back = W.QPushButton("←  All desktops", objectName="fleetViewButton")
        self.back.setCursor(Qt.PointingHandCursor)
        header.addWidget(self.back, 0, Qt.AlignTop)
        layout.addLayout(header)
        self.selector = W.QComboBox(objectName="fleetDesktopSelector")
        self.selector.setAccessibleName("Task group")
        self.selector.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.selector.setMinimumContentsLength(12)
        self.selector.currentIndexChanged.connect(self.render)
        layout.addWidget(self.selector)
        self.note = text_label("Arrows point from each prerequisite to the task that depends on it.",
                               "fleetMuted", True)
        layout.addWidget(self.note)
        self.scroll = W.QScrollArea(objectName="fleetGraphScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setMinimumHeight(165)
        self.canvas = GraphCanvas()
        self.canvas.open_task.connect(self.open_task.emit)
        self.scroll.setWidget(self.canvas)
        layout.addWidget(self.scroll, 1)
        self.empty = text_label("No sessions in this project", "fleetMuted", True)
        self.empty.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.empty, 1)

    def set_tasks(self, tasks):
        self.tasks = {task["id"]: task for task in tasks}
        selected = self.selector.currentData()
        previous = self.graphs.get(selected)
        graphs = list(task_graphs(self.tasks))
        graphs.sort(key=lambda graph: (
            all(not is_live(self.tasks[key]) for row in graph.layers for key in row),
            not bool(graph.edges),
        ))
        self.graphs = {graph.anchor: graph for graph in graphs}
        names = {key: task_name(self.tasks[key]) for key in self.graphs}
        counts = {}
        for name in names.values():
            counts[name] = counts.get(name, 0) + 1
        options = [(key, f"{name} · {clear_text(key[:8])}" if counts[name] > 1 else name)
                   for key, name in names.items()]
        if selected not in self.graphs:
            previous_nodes = {key for row in previous.layers for key in row} if previous else set()
            selected = next((graph.anchor for graph in graphs
                             if any(key in previous_nodes for row in graph.layers for key in row)),
                            next(iter(self.graphs), None))
        with C.QSignalBlocker(self.selector):
            if options != self.options:
                self.options = options
                self.selector.clear()
                for key, name in options:
                    self.selector.addItem(name, key)
            self.selector.setCurrentIndex(self.selector.findData(selected) if selected else -1)
        self.render()

    def render(self):
        graph = self.graphs.get(self.selector.currentData())
        old_anchor = self.canvas.graph.anchor if self.canvas.graph else None
        self.canvas.set_graph(graph, self.tasks)
        if graph and graph.anchor != old_anchor:
            self.scroll.verticalScrollBar().setValue(0)
        self.selector.setToolTip(tip(self.selector.currentText()))
        self.selector.setVisible(bool(graph))
        self.note.setVisible(bool(graph and graph.edges))
        self.scroll.setVisible(bool(graph))
        self.empty.setVisible(graph is None)


class Tile(Activatable):
    """Live card for one task: preview, name, state, agent step and reason."""
    def __init__(self, panel, task_id):
        super().__init__("fleetTile")
        self.panel, self.task_id = panel, task_id
        self.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Fixed)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 12)
        layout.setSpacing(7)
        self.preview = Preview()
        layout.addWidget(self.preview)
        body = W.QVBoxLayout()
        body.setContentsMargins(6, 3, 6, 0)
        body.setSpacing(5)
        self.title = Line("fleetTitle")
        body.addWidget(self.title)
        state_row = W.QHBoxLayout()
        state_row.setSpacing(7)
        self.dot = Dot()
        self.state = text_label("", "fleetMuted")
        self.step = text_label("", "fleetDim")
        state_row.addWidget(self.dot)
        state_row.addWidget(self.state)
        state_row.addStretch()
        state_row.addWidget(self.step)
        body.addLayout(state_row)
        self.detail = Line("fleetDim")
        body.addWidget(self.detail)
        self.budget = Meter(3)
        policy = self.budget.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.budget.setSizePolicy(policy)
        body.addSpacing(2)
        body.addWidget(self.budget)
        layout.addLayout(body)

    def activate(self):
        self.panel.open_task.emit(self.task_id)

    def update_task(self, task, frame, resources, now, lead=False):
        label, colour = task_status(task)
        live = is_live(task)
        self.title.show_text(task_name(task))
        self.dot.set_color(colour)
        self.state.setText(label)
        self.state.setStyleSheet(f"color:{colour}; font-size:13px; font-weight:650")
        step, limit = agent_step(task)
        self.step.setText(f"Step {step} of {limit}" if limit else (f"Step {step}" if step else ""))
        detail = task_detail(task, resources, now)
        self.detail.show_text(detail)
        self.budget.set_parts([(step, PEACH if live else DIM)], limit)
        self.budget.setVisible(bool(limit))
        state = task.get("state")
        if live and state == "running":
            message = "Waiting for a recent desktop capture"
        elif state in ("queued", "provisioning"):
            message = label
        else:
            message = "Desktop closed" if not live else label
        previewable = state in ("running", "exporting")
        self.preview.set_frame(frame if previewable else None)
        self.preview.set_state(message, previewable, "LEAD" if lead else "")
        restyle(self, "attention", "true" if needs_owner(task) else "false")
        name = task_name(task)
        self.setAccessibleName(f"{name}, {label}")
        self.setToolTip(tip("\n".join(p for p in (name, label, detail, f"Task {self.task_id}") if p)))


class Row(Activatable):
    """Compact history row."""
    def __init__(self, panel, task_id):
        super().__init__("fleetRow")
        self.panel, self.task_id = panel, task_id
        layout = W.QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(10)
        self.dot = Dot()
        self.title = Line("fleetTitle")
        self.title.setStyleSheet("font-weight:650")
        self.state = text_label("", "fleetMuted")
        self.detail = Line("fleetDim")
        self.detail.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        layout.addWidget(self.dot)
        layout.addWidget(self.title, 3)
        layout.addWidget(self.state)
        layout.addWidget(self.detail, 2)

    def activate(self):
        self.panel.open_task.emit(self.task_id)

    def update_task(self, task, resources, now, prefix=""):
        label, colour = task_status(task)
        name = prefix + task_name(task)
        detail = task_detail(task, resources, now)
        self.dot.set_color(colour)
        self.title.show_text(name)
        self.state.setText(label)
        self.state.setStyleSheet(f"color:{colour}; font-size:13px; font-weight:650")
        self.detail.show_text(detail)
        self.setAccessibleName(f"{name}, {label}")
        self.setToolTip(tip("\n".join(p for p in (name, label, detail, f"Task {self.task_id}") if p)))


class Grid(W.QWidget):
    """Responsive card grid: as many TILE_MIN columns as fit, widgets reused in place."""
    def __init__(self):
        super().__init__()
        self.layout_ = W.QGridLayout(self)
        self.layout_.setContentsMargins(0, 0, 0, 0)
        self.layout_.setSpacing(TILE_GAP)
        self.items, self.columns = [], 0

    def columns_for(self, width):
        return max(1, (width + TILE_GAP) // (TILE_MIN + TILE_GAP))

    def set_items(self, items):
        if items != self.items:
            self.items = list(items)
            self.columns = 0
        self.arrange()

    def arrange(self):
        columns = self.columns_for(self.width() or TILE_MIN)
        if columns == self.columns and self.layout_.count() == len(self.items):
            return
        self.columns = columns
        while self.layout_.count():
            self.layout_.takeAt(0)
        for column in range(self.layout_.columnCount()):
            self.layout_.setColumnStretch(column, 0)
        for index, item in enumerate(self.items):
            self.layout_.addWidget(item, index // columns, index % columns)
            item.show()
        for column in range(columns):
            self.layout_.setColumnStretch(column, 1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.columns_for(self.width()) != self.columns:
            C.QTimer.singleShot(0, self, self.arrange)


def sync(store, keys, make):
    """Keep one widget per key: reuse, create or delete. Returns widgets in key order."""
    for key in list(store):
        if key not in keys:
            store.pop(key).deleteLater()
    for key in keys:
        if key not in store:
            store[key] = make(key)
    return [store[key] for key in keys]


class Group(W.QFrame):
    """A fleet: lead plus children, with segmented progress and a cancel action."""
    def __init__(self, panel, fleet_id, closed):
        super().__init__(objectName="fleetGroup")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setProperty("closed", "true" if closed else "false")
        self.panel, self.fleet_id, self.closed = panel, fleet_id, closed
        self.cards = {}
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 18)
        layout.setSpacing(12)
        head = W.QHBoxLayout()
        head.setSpacing(12)
        titles = W.QVBoxLayout()
        titles.setSpacing(3)
        self.caption = text_label("", "fleetCaption")
        self.title = Line("fleetGroupTitle")
        self.title.setCursor(Qt.PointingHandCursor)
        self.title.mouseReleaseEvent = lambda event: self.open_lead()
        titles.addWidget(self.caption)
        titles.addWidget(self.title)
        head.addLayout(titles, 1)
        self.pill = text_label("", "fleetPill")
        head.addWidget(self.pill, 0, Qt.AlignTop)
        self.cancel = W.QPushButton("Cancel fleet", objectName="fleetCancel")
        self.cancel.setCursor(Qt.PointingHandCursor)
        self.cancel.clicked.connect(lambda: self.panel.cancel_tree.emit(self.fleet_id))
        self.cancel.setVisible(not closed)
        head.addWidget(self.cancel, 0, Qt.AlignTop)
        layout.addLayout(head)
        progress = W.QHBoxLayout()
        progress.setSpacing(12)
        self.meter = Meter(6)
        self.meter.setMinimumWidth(72)
        self.summary = text_label("", "fleetDim")
        progress.addWidget(self.meter, 1)
        progress.addWidget(self.summary)
        layout.addLayout(progress)
        if closed:
            self.body = W.QWidget()
            self.rows = W.QVBoxLayout(self.body)
            self.rows.setContentsMargins(0, 0, 0, 0)
            self.rows.setSpacing(0)
        else:
            self.body = Grid()
        layout.addWidget(self.body)

    def open_lead(self):
        self.panel.open_task.emit(self.fleet_id)

    def update_group(self, lead, members, frames, resources, now):
        """lead may be None if the parent record is gone; members exclude the lead."""
        counted = members or ([lead] if lead else [])
        done = sum(1 for t in counted if t.get("state") == "closed" and t.get("outcome") == "success")
        failed = sum(1 for t in counted if t.get("state") == "closed" and t.get("outcome") != "success")
        running = sum(1 for t in counted if t.get("state") in ("running", "exporting", "cleaning"))
        starting = sum(1 for t in counted if t.get("state") in ("queued", "provisioning"))
        everyone = ([lead] if lead else []) + members
        approvals = sum(1 for t in everyone if needs_owner(t))
        total = len(counted)
        self.meter.set_parts([(done, MINT), (failed, RED), (running, PEACH), (starting, "#3f4f52")], total)
        parts = [f"{done + failed} of {total} finished"]
        if running:
            parts.append(f"{running} running")
        if starting:
            parts.append(f"{starting} queued")
        if failed:
            parts.append(f"{failed} failed")
        self.summary.setText("  ·  ".join(parts))
        name = task_name(lead) if lead else f"Fleet {self.fleet_id[:8]}"
        self.title.show_text(name)
        self.title.setToolTip(tip(f"{name}\nFleet {self.fleet_id}"))
        agents = len(everyone)
        kind = "FLEET" if not self.closed else "LAST FLEET"
        if lead and lead.get("strategy") == "sequence":
            kind += "  ·  IN SEQUENCE"
        elif lead and lead.get("strategy") == "workflow":
            kind += "  ·  WORKFLOW"
        self.caption.setText(kind + (f"  ·  {agents} AGENT{'S' if agents != 1 else ''}" if agents else ""))
        if members:
            self.summary.setText("Children  ·  " + self.summary.text())
        if approvals:
            pill, ink, fill = f"{approvals} approval{'s' if approvals != 1 else ''}", "#271d19", PEACH
        elif self.closed and lead:
            pill, ink, fill = task_status(lead)[0], INK, "#3a4749"
            if lead.get("outcome") == "success":
                ink, fill = "#10241b", MINT
            elif lead.get("outcome") == "failed":
                ink, fill = "#2a1412", RED
        elif self.closed:
            pill, ink, fill = "Closed", INK, "#3a4749"
        elif lead and lead["state"] in ("running", "provisioning") and done == total:
            pill, ink, fill = "Integrating", "#10241b", MINT
        elif running:
            pill, ink, fill = "Running", "#10241b", MINT
        elif starting:
            pill, ink, fill = "Queued", "#271d19", "#d9a27e"
        else:
            pill, ink, fill = "Finishing", INK, "#3a4749"
        self.pill.setText(pill)
        self.pill.setStyleSheet(f"background:{fill}; color:{ink}")
        live = any(is_live(t) for t in everyone)
        self.cancel.setEnabled(live)
        self.cancel.setToolTip("Ask to cancel the lead and every child task in this fleet")
        ordered = ([("lead", lead)] if lead else []) + [("child", t) for t in members]
        keys = [t["id"] for _, t in ordered]
        if self.closed:
            widgets = sync(self.cards, keys, lambda key: Row(self.panel, key))
            for (role, task), widget in zip(ordered, widgets):
                widget.update_task(task, resources, now, "Lead · " if role == "lead" else "")
            self._place_rows(widgets)
        else:
            widgets = sync(self.cards, keys, lambda key: Tile(self.panel, key))
            for (role, task), widget in zip(ordered, widgets):
                widget.update_task(task, frames.get(task["id"]), resources, now, role == "lead")
            self.body.set_items(widgets)

    def _place_rows(self, widgets):
        current = [self.rows.itemAt(i).widget() for i in range(self.rows.count())]
        if current != widgets:
            while self.rows.count():
                self.rows.takeAt(0)
            for widget in widgets:
                self.rows.addWidget(widget)


class Stat(W.QFrame):
    def __init__(self, caption, extra=None):
        super().__init__(objectName="fleetStat")
        self.setAttribute(Qt.WA_StyledBackground)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(14, 9, 14, 10)
        layout.setSpacing(4)
        layout.addWidget(text_label(caption, "fleetCaption"))
        self.value = text_label("", "fleetValue")
        line = W.QHBoxLayout()
        line.setSpacing(10)
        line.addWidget(self.value)
        if extra is not None:
            line.addWidget(extra, 1, Qt.AlignVCenter)
        else:
            line.addStretch()
        layout.addLayout(line)


def section(text):
    head = W.QWidget()
    layout = W.QHBoxLayout(head)
    layout.setContentsMargins(2, 4, 2, 0)
    layout.setSpacing(8)
    title = text_label(text, "fleetSection")
    count = text_label("", "fleetCount")
    layout.addWidget(title)
    layout.addWidget(count)
    layout.addStretch()
    head.count = count
    return head


class FleetPanel(W.QWidget):
    """Fleet overview: live fleets, standalone sessions, recent history and host capacity."""
    open_task = C.Signal(str)
    cancel_tree = C.Signal(str)
    new_fleet = C.Signal()

    def __init__(self, parent=None):
        super().__init__(parent, objectName="fleetPanel")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setStyleSheet(FLEET_STYLE)
        self.setMinimumWidth(380)
        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.views = W.QStackedWidget()
        outer.addWidget(self.views)
        self.overview = W.QWidget()
        all_desktops = W.QVBoxLayout(self.overview)
        all_desktops.setContentsMargins(0, 0, 0, 0)
        all_desktops.setSpacing(0)
        self.views.addWidget(self.overview)
        self.compare = DesktopComparison()
        self.compare.back.clicked.connect(self.show_all)
        self.compare.open_task.connect(self.open_task.emit)
        self.compare.selection_changed.connect(self._render_comparison)
        self.views.addWidget(self.compare)
        self.graph = DependencyGraph()
        self.graph.back.clicked.connect(self.show_all)
        self.graph.open_task.connect(self.open_task.emit)
        self.views.addWidget(self.graph)

        header = W.QWidget()
        top = W.QVBoxLayout(header)
        top.setContentsMargins(28, 24, 28, 16)
        top.setSpacing(16)
        self.title_row = W.QBoxLayout(W.QBoxLayout.TopToBottom)
        self.title_row.setSpacing(14)
        titles = W.QVBoxLayout()
        titles.setSpacing(3)
        titles.addWidget(text_label("Live desktops", "fleetHeading"))
        self.subtitle = Line("fleetMuted")
        titles.addWidget(self.subtitle)
        self.title_row.addLayout(titles, 1)
        actions = W.QHBoxLayout()
        actions.setSpacing(10)
        actions.setAlignment(Qt.AlignRight)
        self.compare_button = W.QPushButton("Compare desktops", objectName="fleetViewButton")
        self.compare_button.setCursor(Qt.PointingHandCursor)
        self.compare_button.clicked.connect(self.show_compare)
        self.graph_button = W.QPushButton("Task graph", objectName="fleetViewButton")
        self.graph_button.setCursor(Qt.PointingHandCursor)
        self.graph_button.clicked.connect(self.show_graph)
        actions.addWidget(self.graph_button)
        actions.addWidget(self.compare_button)
        self.create = W.QPushButton("+  New fleet", objectName="fleetCta")
        self.create.setCursor(Qt.PointingHandCursor)
        self.create.setToolTip("Plan a lead task and parallel child agents")
        self.create.clicked.connect(self.new_fleet.emit)
        actions.addWidget(self.create)
        self.title_row.addLayout(actions)
        top.addLayout(self.title_row)
        stats = W.QHBoxLayout()
        stats.setSpacing(10)
        self.slots = Slots()
        self.slot_stat = Stat("VM SLOTS", self.slots)
        self.memory_stat = Stat("AVAILABLE MEMORY")
        self.cpu_stat = Stat("HOST CPUS")
        stats.addWidget(self.slot_stat, 2)
        stats.addWidget(self.memory_stat, 1)
        stats.addWidget(self.cpu_stat, 1)
        top.addLayout(stats)
        all_desktops.addWidget(header)

        self.scroll = W.QScrollArea(objectName="fleetScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setFrameShape(W.QFrame.NoFrame)
        self.content = W.QWidget(objectName="fleetContent")
        self.content.setAttribute(Qt.WA_StyledBackground)
        body = W.QVBoxLayout(self.content)
        body.setContentsMargins(28, 4, 28, 28)
        body.setSpacing(14)

        self.empty = self._empty_state()
        body.addWidget(self.empty)
        self.fleet_head = section("ACTIVE FLEETS")
        body.addWidget(self.fleet_head)
        self.fleet_box = W.QVBoxLayout()
        self.fleet_box.setSpacing(16)
        body.addLayout(self.fleet_box)
        self.session_head = section("INDEPENDENT SESSIONS")
        body.addSpacing(4)
        body.addWidget(self.session_head)
        self.session_grid = Grid()
        body.addWidget(self.session_grid)
        self.recent_head = section("RECENT")
        body.addSpacing(4)
        body.addWidget(self.recent_head)
        self.recent_box = W.QVBoxLayout()
        self.recent_box.setSpacing(10)
        body.addLayout(self.recent_box)
        self.recent_rows = W.QWidget()
        rows = W.QVBoxLayout(self.recent_rows)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(0)
        self.recent_rows_layout = rows
        body.addStretch(1)
        self.scroll.setWidget(self.content)
        all_desktops.addWidget(self.scroll, 1)

        self.live_groups, self.closed_groups = {}, {}
        self.session_tiles, self.history_rows = {}, {}
        self.set_fleet([], {}, {})

    def _empty_state(self):
        box = W.QFrame(objectName="fleetEmpty")
        box.setAttribute(Qt.WA_StyledBackground)
        layout = W.QVBoxLayout(box)
        layout.setContentsMargins(28, 30, 28, 30)
        layout.setSpacing(10)
        image = G.QPixmap(str(ROOT / "design/assets/fox.webp"))
        if not image.isNull():
            mascot = W.QLabel()
            mascot.setPixmap(image.copy(0, 0, image.width() // 2, image.height() // 2).scaled(
                88, 88, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            layout.addWidget(mascot, 0, Qt.AlignHCenter)
        heading = text_label("No active sessions", "fleetGroupTitle")
        heading.setAlignment(Qt.AlignHCenter)
        layout.addWidget(heading)
        note = text_label("Start a session or fleet to see its desktop here.", "fleetMuted", True)
        note.setAlignment(Qt.AlignHCenter)
        layout.addWidget(note)
        start = W.QPushButton("Start a fleet", objectName="fleetCta")
        start.setCursor(Qt.PointingHandCursor)
        start.clicked.connect(self.new_fleet.emit)
        layout.addSpacing(6)
        layout.addWidget(start, 0, Qt.AlignHCenter)
        box.start = start
        return box

    def set_fleet(self, tasks, resources, frames):
        """Refresh from window data. Safe to call every second; widgets are reused."""
        self._tasks = [t for t in tasks or [] if isinstance(t, dict) and isinstance(t.get("id"), str)]
        self._resources = resources if isinstance(resources, dict) else {}
        self._frames = {}
        if self.isVisible() and self.isEnabled() and not self.window().isMinimized() and isinstance(frames, dict):
            self._frames = {task["id"]: frames[task["id"]] for task in self._tasks
                            if task.get("state") in ("running", "exporting") and task["id"] in frames}
        if not self._tasks:
            self.compare.set_desktops([], {})
            if self.views.currentWidget() is not self.graph:
                self.graph.set_tasks([])
        if self.views.currentWidget() is self.compare:
            self._render_comparison()
        elif self.views.currentWidget() is self.graph:
            self.graph.set_tasks(self._tasks)
        else:
            self._render_overview()

    def show_compare(self):
        if self.views.currentWidget() is not self.compare:
            self._clear_overview_frames()
            self._render_comparison()
            self.views.setCurrentWidget(self.compare)
            self.compare.back.setFocus()

    def show_graph(self):
        if self.views.currentWidget() is not self.graph:
            self._clear_overview_frames()
            self.compare.clear_frames()
            self.graph.set_tasks(self._tasks)
            self.views.setCurrentWidget(self.graph)
            self.graph.back.setFocus()

    def show_all(self):
        if self.views.currentWidget() is not self.overview:
            previous = self.views.currentWidget()
            self.compare.clear_frames()
            self._render_overview()
            self.views.setCurrentWidget(self.overview)
            (self.graph_button if previous is self.graph else self.compare_button).setFocus()

    def resizeEvent(self, event):
        direction = W.QBoxLayout.LeftToRight if event.size().width() >= 625 else W.QBoxLayout.TopToBottom
        self.title_row.setDirection(direction)
        super().resizeEvent(event)

    def hideEvent(self, event):
        self._clear_frames()
        super().hideEvent(event)

    def changeEvent(self, event):
        if event.type() == C.QEvent.EnabledChange and not self.isEnabled():
            self._clear_frames()
        super().changeEvent(event)

    def _clear_frames(self):
        self._frames.clear()
        self._clear_overview_frames()
        self.compare.clear_frames()

    def _clear_overview_frames(self):
        for tile in self.session_tiles.values():
            tile.preview.set_frame(None)
        for group in self.live_groups.values():
            for tile in group.cards.values():
                tile.preview.set_frame(None)

    def _render_comparison(self):
        self.compare.set_desktops(self._tasks, self._frames)

    def _render_overview(self):
        now = time.time()
        tasks, resources, frames = self._tasks, self._resources, self._frames
        by_id = {t["id"]: t for t in tasks}

        def fleet_of(task):
            fid = task.get("fleet_id") or task.get("parent_id")
            if isinstance(fid, str) and fid:
                return fid
            return task["id"] if task.get("children") else None

        groups, order, standalone = {}, [], []
        for task in tasks:
            fid = fleet_of(task)
            if fid is None:
                standalone.append(task)
                continue
            if fid not in groups:
                groups[fid] = []
                order.append(fid)
            if task["id"] != fid:
                groups[fid].append(task)

        live_fleets, closed_fleets = [], []
        for fid in order:
            lead = by_id.get(fid)
            listed = lead.get("children") if lead else None
            rank = {cid: i for i, cid in enumerate(listed)} if isinstance(listed, list) else {}
            # Lead's listed order first; unlisted members keep newest-first order (stable sort).
            members = sorted(groups[fid], key=lambda t: rank.get(t["id"], len(rank)))
            everyone = ([lead] if lead else []) + members
            entry = (fid, lead, members)
            (live_fleets if any(is_live(t) for t in everyone) else closed_fleets).append(entry)
        closed_fleets = closed_fleets[:CLOSED_FLEETS]
        live_sessions = [t for t in standalone if is_live(t)]
        closed_sessions = [t for t in standalone if not is_live(t)][:CLOSED_SESSIONS]

        # Live fleets
        cards = sync(self.live_groups, [f for f, _, _ in live_fleets],
                     lambda key: Group(self, key, closed=False))
        for (fid, lead, members), card in zip(live_fleets, cards):
            card.update_group(lead, members, frames, resources, now)
        self._place(self.fleet_box, cards)
        self.fleet_head.setVisible(bool(cards))
        self.fleet_head.count.setText(str(len(cards)) if cards else "")

        # Standalone live sessions
        tiles = sync(self.session_tiles, [t["id"] for t in live_sessions], lambda key: Tile(self, key))
        for task, tile in zip(live_sessions, tiles):
            tile.update_task(task, frames.get(task["id"]), resources, now)
        self.session_grid.set_items(tiles)
        self.session_head.setVisible(bool(tiles))
        self.session_grid.setVisible(bool(tiles))
        self.session_head.count.setText(str(len(tiles)) if tiles else "")

        # Recent history: newest closed fleet and last few closed sessions
        old = sync(self.closed_groups, [f for f, _, _ in closed_fleets],
                   lambda key: Group(self, key, closed=True))
        for (fid, lead, members), card in zip(closed_fleets, old):
            card.update_group(lead, members, frames, resources, now)
        rows = sync(self.history_rows, [t["id"] for t in closed_sessions], lambda key: Row(self, key))
        for task, row in zip(closed_sessions, rows):
            row.update_task(task, resources, now)
        current = [self.recent_rows_layout.itemAt(i).widget() for i in range(self.recent_rows_layout.count())]
        if current != rows:
            self._place(self.recent_rows_layout, rows)
        self.recent_rows.setVisible(bool(rows))
        self._place(self.recent_box, old + [self.recent_rows])
        self.recent_head.setVisible(bool(old or rows))

        live_count = sum(1 for t in tasks if is_live(t))
        self.empty.setVisible(not live_count)
        approvals = sum(1 for t in tasks if needs_owner(t))
        parts = []
        if live_count:
            parts.append(f"{live_count} live task{'s' if live_count != 1 else ''}")
            if live_fleets:
                parts.append(f"{len(live_fleets)} fleet{'s' if len(live_fleets) != 1 else ''}")
            if approvals:
                parts.append(f"{approvals} waiting for approval")
        else:
            parts.append("Nothing running right now")
        self.subtitle.show_text("  ·  ".join(parts))
        self._update_resources(resources)

    def _update_resources(self, resources):
        active, limit = number(resources.get("active")), number(resources.get("limit"))
        self.slots.set_slots(active, limit)
        self.slot_stat.value.setText(f"{active} / {limit}" if limit else (str(active) if active else "—"))
        full = bool(limit) and active >= limit
        self.slot_stat.value.setStyleSheet(f"color:{PEACH}" if full else "")
        self.slot_stat.setToolTip("Reserved VM slots across projects sharing this state directory" +
                                  (". Admitted tasks queue until a slot opens." if full else ""))
        self.memory_stat.value.setText(gib(resources.get("available_mib")) if "available_mib" in resources else "—")
        cpus = number(resources.get("cpus"))
        self.cpu_stat.value.setText(str(cpus) if cpus else "—")
        self.create.setToolTip("Plan a lead task and parallel child agents. "
                               "Assign up to six tasks. Guests queue according to available capacity.")

    @staticmethod
    def _place(layout, widgets):
        current = [layout.itemAt(i).widget() for i in range(layout.count())]
        if current == widgets:
            return
        while layout.count():
            layout.takeAt(0)
        for widget in widgets:
            layout.addWidget(widget)
            widget.show()
