"""Command centre: the default landing page of Kazeni Mission Control.

One scrollable page with the project's live activity, the choices waiting for
the owner, shortcuts to every agent command and Kitsu, the conversational
assistant. The window hands the page ``Mission.tasks()`` once a second with
``set_tasks`` and listens to two signals:

* ``open_task(task_id)`` — show one session of the open project.
* ``command(command_id)`` — open a page or form. Ids come from commands.json
  plus ``schedules`` and ``setup``. Opening a form never submits it.

The page itself never approves, denies, launches or cancels anything and runs
no host command. Pending choices link to the trusted Approvals page. Host
resources and CI runs are read off the event thread every few seconds; a
result from a previous project is dropped. Every task string is plain text.
"""
import time

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .agent_panel import number, tip
from .approvals_panel import requests
from .fleet_panel import (Activatable, Dot, Line, Meter, agent_step, clear_text, is_live, needs_owner,
                          package_name, restyle, sync, task_detail, task_name, task_status)
from . import kitsu_actions
from .kitsu_chat import (COMMAND_IDS, COMMANDS, KitsuChat, _Request, counts, fox, plain,
                         summary_line)

MINT, PEACH, MUTED, RED = "#92d8bd", "#ffb17a", "#95a5a6", "#f28e86"
WIDE = 930              # two columns from this width: overview on the left, Kitsu on the right
NARROW = 680             # below this, the header stacks and stats use two columns
SHORTCUT_MIN = 210       # narrowest shortcut tile before the grid drops a column
ACTIVITY_LIMIT = 6
RECENT_LIMIT = 3
PROBE_INTERVAL = 5.0     # seconds between background reads of resources and CI runs
PRIMARY = ("command", "agent", "fleet", "workflows")
CHAT_MIN = 430           # shortest Kitsu panel in two columns
SELF = "centre"            # this page's own command id, not offered as a shortcut

STYLE = """
QWidget#commandCentre, QWidget#centreContent {background:#131a1c}
QScrollArea#centreScroll {background:transparent; border:none}
QLabel#centreCaption {color:#94a5a7; letter-spacing:1.4px; font-size:11px; font-weight:700}
QLabel#centreHeading {font-size:26px; font-weight:780}
QLabel#centreProject {color:#ffbf96; font-size:13px; font-weight:700; letter-spacing:0.6px}
QLabel#centreMuted {color:#99aaab; font-size:13px}
QLabel#centreDim {color:#7d8e90; font-size:12px}
QLabel#centreTitle {font-size:14px; font-weight:700}
QLabel#centreValue {font-size:24px; font-weight:780}
QLabel#centreValue[tone="peach"] {color:#ffb17a}
QLabel#centreValue[tone="mint"] {color:#92d8bd}
QLabel#centreSection {color:#94a5a7; letter-spacing:1.4px; font-size:11px; font-weight:700}
QLabel#centreCount {color:#7d8e90; font-size:11px; font-weight:700}
QLabel#centreState {font-size:12px; font-weight:700}
QLabel#centrePill {border-radius:9px; padding:2px 9px; font-size:11px; font-weight:750; letter-spacing:0.8px;
  background:#332821; color:#ffb17a}
QLabel#centrePill[kind="delegation"] {background:#1b2f2a; color:#92d8bd}
QFrame#centreHero {background:#162123; border:1px solid #263336; border-radius:16px}
QFrame#centreStat {background:#152022; border:1px solid #243133; border-radius:12px}
QFrame#centreStat[attention="true"] {border-color:#74543f; background:#1f1d1a}
QFrame#centreCard {background:#1c2729; border:1px solid #2a3739; border-radius:12px}
QFrame#centreCard:hover {background:#1f2d30; border-color:#3c4d50}
QFrame#centreCard:focus {border-color:#ffb17a}
QFrame#centreCard[attention="true"] {border-color:#74543f; background:#221f1c}
QFrame#centreRow {background:transparent; border:1px solid transparent; border-radius:9px}
QFrame#centreRow:hover {background:#1a2629}
QFrame#centreRow:focus {border-color:#ffb17a}
QFrame#centreTile {background:#172224; border:1px solid #263336; border-radius:12px}
QFrame#centreTile:hover {background:#1d2a2d; border-color:#46595b}
QFrame#centreTile:focus {border:2px solid #ffb17a}
QFrame#centreTile[primary="true"] {background:#221f1c; border-color:#5c4637}
QFrame#centreEmpty {background:#141d1f; border:1px dashed #2f3d40; border-radius:12px}
QPushButton#centreCta {background:#ffb17a; border:1px solid #ffb17a; color:#271d19; font-weight:750;
  border-radius:9px; padding:9px 16px; min-height:20px}
QPushButton#centreCta:hover {background:#ffbf96; border-color:#ffbf96}
QPushButton#centreCta:focus {border-color:#f7f2e7}
QPushButton#centreButton {background:#1c2729; border:1px solid #334043; border-radius:9px; padding:9px 14px;
  min-height:20px; font-weight:650}
QPushButton#centreButton:hover {border-color:#627477}
QPushButton#centreButton:focus {border-color:#ffb17a}
QPushButton#centreLink {background:transparent; border:1px solid transparent; border-radius:7px;
  color:#ffbf96; padding:4px 8px; font-size:12px; font-weight:700}
QPushButton#centreLink:hover {border-color:#5c4637}
QPushButton#centreLink:focus {border-color:#ffb17a}
QPushButton#centreReview {background:#ffb17a; border:1px solid #ffb17a; color:#271d19; font-weight:750;
  border-radius:8px; padding:6px 12px; min-height:16px; font-size:12px}
QPushButton#centreReview:hover {background:#ffbf96}
QPushButton#centreReview:focus {border-color:#f7f2e7}
"""


# ---------------------------------------------------------------- glyphs

class Glyph(W.QWidget):
    """Small line icon for a command, drawn so it follows the palette at any scale."""

    def __init__(self, kind, color=PEACH, size=30):
        super().__init__()
        self.kind, self.color = kind, color
        self.setFixedSize(size, size)

    def paintEvent(self, event):
        p = G.QPainter(self)
        p.setRenderHint(G.QPainter.Antialiasing)
        r = C.QRectF(self.rect())
        p.setPen(Qt.NoPen)
        p.setBrush(G.QColor("#243032"))
        p.drawRoundedRect(r, 8, 8)
        pen = G.QPen(G.QColor(self.color), 1.7, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        s = r.width()
        u = s / 30
        cx, cy = r.center().x(), r.center().y()

        def pt(x, y):
            return C.QPointF(cx + x * u, cy + y * u)

        k = self.kind
        if k == "pulse":
            p.drawPolyline([pt(-8, 1), pt(-4, 1), pt(-2, -5), pt(2, 6), pt(4, 1), pt(8, 1)])
        elif k == "desktop":
            p.drawRoundedRect(C.QRectF(pt(-8, -6), pt(8, 4)), 2 * u, 2 * u)
            p.drawLine(pt(-3, 8), pt(3, 8))
            p.drawLine(pt(0, 4), pt(0, 8))
        elif k == "branch":
            for x, y in ((-5, -6), (-5, 7), (5, -2)):
                p.drawEllipse(pt(x, y), 2 * u, 2 * u)
            p.drawLine(pt(-5, -4), pt(-5, 5))
            path = G.QPainterPath(pt(5, 0))
            path.cubicTo(pt(5, 4), pt(-5, 2), pt(-5, 5))
            p.drawPath(path)
        elif k == "fleet":
            for x in (-6, 0, 6):
                p.drawEllipse(pt(x, -2), 2.2 * u, 2.2 * u)
            p.drawArc(C.QRectF(pt(-9, 3), pt(9, 13)), 30 * 16, 120 * 16)
        elif k == "terminal":
            p.drawRoundedRect(C.QRectF(pt(-8, -6), pt(8, 6)), 2 * u, 2 * u)
            p.drawPolyline([pt(-5, -2), pt(-2, 0), pt(-5, 2)])
            p.drawLine(pt(0, 3), pt(4, 3))
        elif k == "link":
            p.drawRoundedRect(C.QRectF(pt(-9, -3), pt(1, 3)), 3 * u, 3 * u)
            p.drawRoundedRect(C.QRectF(pt(-1, -3), pt(9, 3)), 3 * u, 3 * u)
        elif k == "settings":
            p.drawEllipse(pt(0, 0), 3 * u, 3 * u)
            for i in range(8):
                t = C.QLineF(pt(0, 0), pt(0, -8))
                t.setAngle(90 + i * 45)
                inner = C.QLineF(pt(0, 0), pt(0, -5.5))
                inner.setAngle(90 + i * 45)
                p.drawLine(inner.p2(), t.p2())
        elif k == "clock":
            p.drawEllipse(pt(0, 0), 8 * u, 8 * u)
            p.drawPolyline([pt(0, -5), pt(0, 0), pt(4, 2)])
        elif k == "spark":
            path = G.QPainterPath(pt(0, -8))
            for a, b in (((1, -1), (8, 0)), ((1, 1), (0, 8)), ((-1, 1), (-8, 0)), ((-1, -1), (0, -8))):
                path.quadTo(pt(*a), pt(*b))
            p.drawPath(path)
        else:
            p.drawEllipse(pt(0, 0), 5 * u, 5 * u)
        p.end()


# ---------------------------------------------------------------- pieces

def section(text, link=None, slot=None):
    head = W.QWidget()
    layout = W.QHBoxLayout(head)
    layout.setContentsMargins(2, 6, 0, 0)
    layout.setSpacing(8)
    layout.addWidget(plain(text, "centreSection"))
    head.count = plain("", "centreCount")
    layout.addWidget(head.count)
    layout.addStretch()
    head.link = None
    if link:
        head.link = W.QPushButton(link, objectName="centreLink")
        head.link.setCursor(Qt.PointingHandCursor)
        head.link.clicked.connect(slot)
        layout.addWidget(head.link)
    return head


class Stat(W.QFrame):
    def __init__(self, caption, hint):
        super().__init__(objectName="centreStat")
        self.setAttribute(Qt.WA_StyledBackground)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 11)
        layout.setSpacing(2)
        layout.addWidget(plain(caption, "centreCaption"))
        self.value = plain("–", "centreValue")
        layout.addWidget(self.value)
        self.hint = Line("centreDim")
        self.hint.show_text(hint)
        layout.addWidget(self.hint)
        self.caption = caption

    def set_value(self, value, hint=None, tone=None, attention=False):
        self.value.setText(str(value))
        restyle(self.value, "tone", tone or "")
        restyle(self, "attention", "true" if attention else "false")
        if hint is not None:
            self.hint.show_text(hint)
        self.setAccessibleName(f"{self.caption.title()}: {value}. {self.hint.full}")


class Choice(Activatable):
    """One pending decision. The card opens the session; Review opens the trusted Approvals page."""

    def __init__(self, centre, key):
        super().__init__("centreCard")
        self.centre, self.key = centre, key
        restyle(self, "attention", "true")
        layout = W.QHBoxLayout(self)
        layout.setContentsMargins(14, 11, 12, 11)
        layout.setSpacing(12)
        self.pill = plain("PACKAGE" if key[0] == "package" else "FOLLOW-UP", "centrePill")
        restyle(self.pill, "kind", key[0])
        layout.addWidget(self.pill, 0, Qt.AlignTop)
        text = W.QVBoxLayout()
        text.setSpacing(2)
        self.question = Line("centreTitle")
        self.session = Line("centreDim")
        text.addWidget(self.question)
        text.addWidget(self.session)
        layout.addLayout(text, 1)
        self.review = W.QPushButton("Review", objectName="centreReview")
        self.review.setCursor(Qt.PointingHandCursor)
        self.review.setToolTip("Open Approvals to decide this request")
        self.review.clicked.connect(lambda: self.centre._command("approvals"))
        layout.addWidget(self.review, 0, Qt.AlignVCenter)

    def activate(self):
        self.centre._open(self.key[1])

    def update_task(self, task):
        kind, _, _, subject = self.key
        if kind == "package":
            name = package_name(subject) if isinstance(subject, str) else ""
            question = f"Install {name}?" if name else "Install a package?"
        else:
            question = "Start a follow-up agent?"
        session = task_name(task)
        self.question.show_text(question)
        self.session.show_text(f"{session}  ·  {task['id'][:8]}")
        self.setAccessibleName(f"{question} Requested by {session}")
        self.setToolTip(tip(f"{question}\n{session}\nTask {task['id']}"))


class Activity(Activatable):
    """A live or recent session: state dot, title, factual detail and agent progress."""

    def __init__(self, centre, task_id):
        super().__init__("centreRow")
        self.centre, self.task_id = centre, task_id
        layout = W.QHBoxLayout(self)
        layout.setContentsMargins(12, 9, 12, 9)
        layout.setSpacing(12)
        self.dot = Dot(9)
        layout.addWidget(self.dot, 0, Qt.AlignVCenter)
        text = W.QVBoxLayout()
        text.setSpacing(3)
        top = W.QHBoxLayout()
        top.setSpacing(8)
        self.title = Line("centreTitle")
        self.state = plain("", "centreState")
        top.addWidget(self.title, 1)
        top.addWidget(self.state)
        text.addLayout(top)
        self.detail = Line("centreDim")
        text.addWidget(self.detail)
        self.meter = Meter(3)
        text.addWidget(self.meter)
        layout.addLayout(text, 1)

    def activate(self):
        self.centre._open(self.task_id)

    def update_task(self, task, resources, now):
        label, colour = task_status(task)
        name = task_name(task)
        detail = task_detail(task, resources, now)
        step, limit = agent_step(task)
        if limit:
            detail = f"Step {step} of {limit}" + (f"  ·  {detail}" if detail else "")
        self.dot.set_color(colour)
        self.title.show_text(name)
        self.state.setText(label)
        self.state.setStyleSheet(f"color:{colour}")
        self.detail.show_text(detail)
        self.meter.setVisible(bool(limit) and is_live(task))
        self.meter.set_parts([(step, PEACH if needs_owner(task) else MINT)], limit)
        self.setAccessibleName(f"{name}, {label}. {detail}")
        self.setToolTip(tip("\n".join(p for p in (name, label, detail, f"Task {self.task_id}") if p)))


class Shortcut(Activatable):
    def __init__(self, centre, entry, primary=False):
        super().__init__("centreTile")
        self.centre, self.target = centre, entry["id"]
        restyle(self, "primary", "true" if primary else "false")
        layout = W.QHBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(11)
        layout.addWidget(Glyph(entry.get("glyph", ""), PEACH if primary else MINT), 0, Qt.AlignTop)
        text = W.QVBoxLayout()
        text.setSpacing(1)
        title = Line("centreTitle")
        title.show_text(entry["title"])
        sub = Line("centreDim")
        sub.show_text(entry.get("sub", ""))
        text.addWidget(title)
        text.addWidget(sub)
        layout.addLayout(text, 1)
        self.setAccessibleName(entry["title"])
        self.setAccessibleDescription(entry.get("sub", ""))
        self.setToolTip(tip(f"{entry['title']}\n{entry.get('sub', '')}"))
        self.setMinimumHeight(58)

    def activate(self):
        self.centre._command(self.target)


class TileGrid(W.QWidget):
    """Responsive grid: as many SHORTCUT_MIN columns as fit."""

    def __init__(self, items, gap=10):
        super().__init__()
        self.grid = W.QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(gap)
        self.gap, self.items, self.columns = gap, items, 0
        self.arrange()

    def columns_for(self, width):
        return max(1, min(4, (width + self.gap) // (SHORTCUT_MIN + self.gap)))

    def arrange(self):
        columns = self.columns_for(self.width() or SHORTCUT_MIN)
        if columns == self.columns:
            return
        self.columns = columns
        while self.grid.count():
            self.grid.takeAt(0)
        for column in range(self.grid.columnCount()):
            self.grid.setColumnStretch(column, 0)
        for index, item in enumerate(self.items):
            self.grid.addWidget(item, index // columns, index % columns)
        for column in range(columns):
            self.grid.setColumnStretch(column, 1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.columns_for(self.width()) != self.columns:
            C.QTimer.singleShot(0, self, self.arrange)


def empty_box(text, sub):
    box = W.QFrame(objectName="centreEmpty")
    box.setAttribute(Qt.WA_StyledBackground)
    layout = W.QVBoxLayout(box)
    layout.setContentsMargins(16, 14, 16, 14)
    layout.setSpacing(3)
    box.title = plain(text, "centreTitle", True)
    box.sub = plain(sub, "centreMuted", True)
    layout.addWidget(box.title)
    layout.addWidget(box.sub)
    return box


def greeting(hour):
    return "Good morning" if 5 <= hour < 12 else "Good afternoon" if 12 <= hour < 18 else "Good evening"


# ---------------------------------------------------------------- page

class CommandCentre(W.QWidget):
    """Mission Control landing page: activity, pending choices, shortcuts and Kitsu."""

    open_task = C.Signal(str)
    command = C.Signal(str)

    def __init__(self, parent=None, *, settings=None, complete=None, list_models=None):
        super().__init__(parent, objectName="commandCentre")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setStyleSheet(STYLE)
        self.setMinimumWidth(320)
        self.mission = None
        self.project_key = None
        self.tasks = []
        self.resources, self.runs = None, None
        self.epoch = 0
        self.probe_async = True
        self.probing = None
        self.next_probe = 0.0
        self.probe_jobs = set()
        self.wide = None

        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = W.QScrollArea(objectName="centreScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setFrameShape(W.QFrame.NoFrame)
        outer.addWidget(self.scroll)
        self.content = W.QWidget(objectName="centreContent")
        self.content.setAttribute(Qt.WA_StyledBackground)
        self.body = W.QVBoxLayout(self.content)
        self.body.setContentsMargins(28, 24, 28, 28)
        self.body.setSpacing(18)
        self.scroll.setWidget(self.content)

        self.hero = self._hero()
        self.body.addWidget(self.hero)
        self.columns = W.QGridLayout()
        self.columns.setHorizontalSpacing(22)
        self.columns.setVerticalSpacing(18)
        self.body.addLayout(self.columns)
        self.overview = self._overview()
        self.chat = KitsuChat(settings=settings, complete=complete, list_models=list_models)
        self.chat.command.connect(self._command)
        self.chat.open_task.connect(self._open)
        self.chat.pose_changed.connect(self._pose)
        self.chat.executor = self._action_work
        self.shortcuts = self._shortcuts()
        self.body.addStretch(1)

        self.choices, self.rows, self.recent_rows = {}, {}, {}
        self.render_key = None
        self._layout_for(self.width() or 900)
        self.set_mission(None)

    # -------------------------------------------------------------- building

    def _hero(self):
        hero = W.QFrame(objectName="centreHero")
        hero.setAttribute(Qt.WA_StyledBackground)
        layout = W.QHBoxLayout(hero)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(18)
        self.portrait = W.QLabel()
        self.portrait.setFixedSize(84, 84)
        self.portrait.setAlignment(Qt.AlignCenter)
        self.portrait.setAccessibleName("Kitsu")
        layout.addWidget(self.portrait, 0, Qt.AlignVCenter)
        self.hero_box = W.QBoxLayout(W.QBoxLayout.LeftToRight)
        self.hero_box.setSpacing(14)
        titles = W.QVBoxLayout()
        titles.setSpacing(3)
        self.project = Line("centreProject")
        self.heading = Line("centreHeading")
        self.summary = plain("", "centreMuted", True)
        self.summary.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Preferred)
        titles.addWidget(self.project)
        titles.addWidget(self.heading)
        titles.addWidget(self.summary)
        self.hero_box.addLayout(titles, 1)
        actions = W.QHBoxLayout()
        actions.setSpacing(8)
        self.new_agent = W.QPushButton("New coding agent", objectName="centreCta")
        self.new_agent.setCursor(Qt.PointingHandCursor)
        self.new_agent.setToolTip("Open the launch form. Nothing starts until you confirm it.")
        self.new_agent.clicked.connect(lambda: self._command("agent"))
        self.new_fleet = W.QPushButton("New fleet", objectName="centreButton")
        self.new_fleet.setCursor(Qt.PointingHandCursor)
        self.new_fleet.clicked.connect(lambda: self._command("fleet"))
        actions.addWidget(self.new_fleet)
        actions.addWidget(self.new_agent)
        self.hero_actions = actions
        self.hero_box.addLayout(actions)
        layout.addLayout(self.hero_box, 1)
        return hero

    def _overview(self):
        box = W.QWidget()
        layout = W.QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        self.stat_grid = W.QGridLayout()
        self.stat_grid.setSpacing(10)
        self.stat_running = Stat("RUNNING", "Live sessions")
        self.stat_pending = Stat("NEEDS YOU", "Approvals")
        self.stat_queued = Stat("QUEUED", "Waiting")
        self.stat_slots = Stat("VM SLOTS", "Reading…")
        self.stats = [self.stat_running, self.stat_pending, self.stat_queued, self.stat_slots]
        layout.addLayout(self.stat_grid)

        self.choice_head = section("NEEDS YOU", "Open approvals", lambda: self._command("approvals"))
        layout.addWidget(self.choice_head)
        self.choice_box = W.QVBoxLayout()
        self.choice_box.setSpacing(8)
        layout.addLayout(self.choice_box)

        self.activity_head = section("LIVE ACTIVITY", "Live desktops", lambda: self._command("desktops"))
        layout.addWidget(self.activity_head)
        self.activity_empty = empty_box("No sessions running",
                                        "Start a coding agent or a fleet. Each one works in its own disposable VM.")
        layout.addWidget(self.activity_empty)
        self.activity_box = W.QVBoxLayout()
        self.activity_box.setSpacing(2)
        layout.addLayout(self.activity_box)
        self.more = W.QPushButton("", objectName="centreLink")
        self.more.setCursor(Qt.PointingHandCursor)
        self.more.clicked.connect(lambda: self._command("desktops"))
        layout.addWidget(self.more, 0, Qt.AlignLeft)

        self.recent_head = section("RECENTLY FINISHED")
        layout.addWidget(self.recent_head)
        self.recent_box = W.QVBoxLayout()
        self.recent_box.setSpacing(2)
        layout.addLayout(self.recent_box)
        return box

    def _shortcuts(self):
        box = W.QWidget()
        layout = W.QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        head = section("SHORTCUTS")
        head.count.setText("Ctrl+K finds any command")
        layout.addWidget(head)
        entries = [e for e in COMMANDS if e["id"] != SELF]
        order = [e for e in entries if e["id"] in PRIMARY] + [e for e in entries if e["id"] not in PRIMARY]
        self.tiles = {e["id"]: Shortcut(self, e, e["id"] in PRIMARY) for e in order}
        self.tile_grid = TileGrid(list(self.tiles.values()))
        layout.addWidget(self.tile_grid)
        return box

    # -------------------------------------------------------------- layout

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._layout_for(self.width())
        self._fit_chat()

    def _fit_chat(self):
        """In two columns keep Kitsu's input on screen: no taller than the visible page."""
        if self.wide and self.wide[0]:
            top = self.body.contentsMargins().top() + self.body.contentsMargins().bottom()
            visible = self.height() - top - self.hero.sizeHint().height() - self.body.spacing()
            height = max(CHAT_MIN, visible)
            self.chat.setMinimumHeight(height)
            self.chat.setMaximumHeight(height)

    def _layout_for(self, width):
        wide = width >= WIDE
        narrow = width < NARROW
        state = (wide, narrow)
        if state == self.wide:
            return
        self.wide = state
        margin = 16 if narrow else 28
        self.body.setContentsMargins(margin, 20 if narrow else 24, margin, 28)
        for widget in (self.overview, self.chat, self.shortcuts):
            self.columns.removeWidget(widget)
        for column in range(2):
            self.columns.setColumnStretch(column, 0)
        if wide:
            self.columns.addWidget(self.overview, 0, 0)
            self.columns.addWidget(self.shortcuts, 1, 0)
            self.columns.addWidget(self.chat, 0, 1, 2, 1, Qt.AlignTop)
            self.columns.setColumnStretch(0, 3)
            self.columns.setColumnStretch(1, 2)
            self.chat.setMinimumWidth(380)
        else:
            self.columns.addWidget(self.overview, 0, 0)
            self.columns.addWidget(self.chat, 1, 0)
            self.columns.addWidget(self.shortcuts, 2, 0)
            self.columns.setColumnStretch(0, 1)
            self.chat.setMinimumWidth(0)
            self.chat.setMinimumHeight(500)
            self.chat.setMaximumHeight(560)
        while self.stat_grid.count():
            self.stat_grid.takeAt(0)
        per_row = 2 if narrow else 4
        for index, stat in enumerate(self.stats):
            self.stat_grid.addWidget(stat, index // per_row, index % per_row)
        for column in range(4):
            self.stat_grid.setColumnStretch(column, 1 if column < per_row else 0)
        self.hero_box.setDirection(W.QBoxLayout.TopToBottom if narrow else W.QBoxLayout.LeftToRight)
        self.hero_actions.setAlignment(Qt.AlignLeft if narrow else Qt.AlignRight | Qt.AlignVCenter)
        self.portrait.setFixedSize(*((60, 60) if narrow else (84, 84)))
        self._pose(self.chat.pose)
        self._fit_chat()

    # -------------------------------------------------------------- data

    def set_mission(self, mission):
        """Show a project, or reset to the no-project state with None."""
        key = str(getattr(mission, "repo", "")) if mission is not None else None
        self.mission = mission
        self.epoch += 1
        self.probing = None
        self.next_probe = 0.0
        self.resources, self.runs = None, None
        self.tasks = []
        self.render_key = None
        if key != self.project_key or mission is None:
            self.project_key = key
            name = getattr(getattr(mission, "repo", None), "name", None) if mission is not None else None
            self.chat.set_project(clear_text(name, 80) or ("this project" if mission is not None else None))
        self.set_tasks([])

    def set_tasks(self, tasks):
        """Receive the open project's tasks; called once a second."""
        self.tasks = [t for t in (tasks or []) if isinstance(t, dict) and isinstance(t.get("id"), str)]
        if self.mission is None:
            self.tasks = []
        self._probe()
        self.chat.set_data(self.tasks, self.resources, self.runs)
        self.render()

    def _probe(self):
        if self.mission is None or self.probing is not None or time.monotonic() < self.next_probe:
            return
        self.next_probe = time.monotonic() + PROBE_INTERVAL
        mission, key = self.mission, self.epoch

        def work():
            result = {}
            for name, read in (("resources", "resources"), ("runs", "ci_runs")):
                method = getattr(mission, read, None)
                if method is None:
                    continue
                try:
                    result[name] = method()
                except Exception:
                    result[name] = None
            return result

        if not self.probe_async:
            self._probed(key, work(), None)
            return
        self.probing = key
        job = _Request(key, work)
        self.probe_jobs.add(job.signals)
        job.signals.done.connect(lambda k, r, e, s=job.signals: self._probe_done(s, k, r, e), Qt.QueuedConnection)
        C.QThreadPool.globalInstance().start(job)

    def _probe_done(self, signals, key, result, error):
        self.probe_jobs.discard(signals)
        if key == self.probing:
            self.probing = None
        self._probed(key, result, error)

    def _probed(self, key, result, error):
        if key != self.epoch or not isinstance(result, dict):
            return  # a previous project, or a failed read
        resources = result.get("resources")
        runs = result.get("runs")
        self.resources = resources if isinstance(resources, dict) else None
        self.runs = [r for r in runs if isinstance(r, dict)] if isinstance(runs, list) else None
        self.chat.set_data(self.tasks, self.resources, self.runs)
        self.render_key = None
        self.render()

    # -------------------------------------------------------------- render

    def render(self):
        now = time.time()
        hour = time.localtime().tm_hour
        if self.mission is None:
            self.project.show_text("NO PROJECT OPEN")
            self.heading.show_text(greeting(hour))
            self.summary.setText("Open a Git repository to see its agents, approvals and CI runs here.")
        else:
            self.project.show_text(clear_text(getattr(self.mission.repo, "name", ""), 80).upper()
                                   if getattr(self.mission, "repo", None) is not None else "")
            self.heading.show_text(greeting(hour))
            self.summary.setText(summary_line(self.tasks))

        c = counts(self.tasks)
        self.stat_running.set_value(c["running"], None, "mint" if c["running"] else None)
        self.stat_pending.set_value(c["pending"], None, "peach" if c["pending"] else None, bool(c["pending"]))
        self.stat_queued.set_value(c["queued"])
        res = self.resources
        if isinstance(res, dict) and number(res.get("limit")):
            active, limit = number(res.get("active")), number(res.get("limit"))
            hint = (f"{number(res['available'])} ready" if "available" in res
                    else f"{max(0, limit - active)} free")
            self.stat_slots.set_value(f"{active}/{limit}", hint)
        else:
            self.stat_slots.set_value("–", "Reading…" if self.mission is not None else "No project")

        found = requests(self.tasks)
        keys = [key for key, _ in found]
        cards = sync(self.choices, keys, lambda key: Choice(self, key))
        for (key, task), card in zip(found, cards):
            card.update_task(task)
        self._place(self.choice_box, cards)
        self.choice_head.setVisible(bool(found))
        self.choice_head.count.setText(str(len(found)))

        live = sorted((t for t in self.tasks if is_live(t)),
                      key=lambda t: (not needs_owner(t), t.get("state") != "running",
                                     -(t.get("created_at") if isinstance(t.get("created_at"), (int, float)) else 0)))
        shown = live[:ACTIVITY_LIMIT]
        rows = sync(self.rows, [t["id"] for t in shown], lambda key: Activity(self, key))
        for task, row in zip(shown, rows):
            row.update_task(task, self.resources or {}, now)
        self._place(self.activity_box, rows)
        self.activity_head.count.setText(str(len(live)) if live else "")
        self.activity_empty.setVisible(not live)
        if self.mission is None:
            self.activity_empty.title.setText("No project open")
            self.activity_empty.sub.setText("Choose a Git repository with the project button in the sidebar.")
        else:
            self.activity_empty.title.setText("No sessions running")
            self.activity_empty.sub.setText(
                "Start a coding agent or a fleet. Each one works in its own disposable VM.")
        self.more.setVisible(len(live) > ACTIVITY_LIMIT)
        self.more.setText(f"Show all {len(live)} in Live desktops  →")

        day = now - 86400
        closed = sorted((t for t in self.tasks if t.get("state") == "closed"
                         and isinstance(t.get("closed_at"), (int, float)) and t["closed_at"] >= day),
                        key=lambda t: -t["closed_at"])[:RECENT_LIMIT]
        recent = sync(self.recent_rows, [t["id"] for t in closed], lambda key: Activity(self, key))
        for task, row in zip(closed, recent):
            row.update_task(task, self.resources or {}, now)
        self._place(self.recent_box, recent)
        self.recent_head.setVisible(bool(closed))

    def _place(self, layout, widgets):
        current = [layout.itemAt(i).widget() for i in range(layout.count())]
        if current == widgets:
            return
        while layout.count():
            layout.takeAt(0)
        for widget in widgets:
            layout.addWidget(widget)
            widget.show()

    def _pose(self, pose):
        size = self.portrait.width()
        self.portrait.setPixmap(fox(pose, size))

    # -------------------------------------------------------------- intent

    def _action_work(self, proposal):
        """Bind a confirmed Kitsu action to the project open now; runs off the event thread."""
        mission = self.mission
        if mission is None:
            raise ValueError("No project is open.")
        return lambda: kitsu_actions.execute(mission, proposal)

    def _command(self, target):
        if target in COMMAND_IDS:
            self.command.emit(target)

    def _open(self, task_id):
        if any(t["id"] == task_id for t in self.tasks):
            self.open_task.emit(task_id)
