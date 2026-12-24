"""Unified approval inbox for Kazeni Mission Control.

The window hands the panel ``Mission.tasks()`` once a second. The panel lists
every decision a running session in the open project is waiting for: offline
package requests (``pending_package`` with ``request_id``) and dynamic
delegation requests (``delegation = {"id": ..., "prompt": ...}``). The owner
approves or denies each one individually; there is deliberately no bulk action.

Safety rules:

* Every string from a task, agent or guest is shown as plain text. Labels use
  ``Qt.PlainText``, the delegation prompt sits in a read-only
  ``QPlainTextEdit`` and tooltips are escaped. Control and bidirectional
  override characters are replaced before display.
* Each card is bound to one exact request: kind, task, request id and package
  or prompt. A changed request replaces the card instead of updating it, so a
  click always reports the request the owner was looking at.
* Decision buttons arm after a short delay when a card appears or the page is
  shown, ignore a repeat click on the same request and are disabled while the
  window reports the session as busy.
* The panel only emits intent. The window validates, dispatches and reports
  errors. Approving a delegation opens the window's model and launch form.
"""
import time

from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from .agent_panel import PROVIDERS, clean, number, tip
from .fleet_panel import Line, clear_text, minutes_left, package_name, restyle, task_name, text_label

PEACH, MINT = "#ffb17a", "#92d8bd"
ARM_DELAY_MS = 700        # decision buttons stay inert this long after a card appears or the page opens
REPEAT_GUARD = 1.5        # seconds in which a second click on the same decision is ignored
NARROW = 470              # card width below which the actions stack vertically
PROMPT_CHARS = 6000
PROMPT_LINES = 120

APPROVALS_STYLE = """
QWidget#approvalsPanel, QWidget#approvalsContent {background:#131a1c}
QScrollArea#approvalsScroll {background:transparent; border:none}
QLabel#approvalsCaption {color:#94a5a7; letter-spacing:1.4px; font-size:11px; font-weight:700}
QLabel#approvalsHeading {font-size:23px; font-weight:750}
QLabel#approvalsMuted {color:#99aaab; font-size:13px}
QLabel#approvalsDim {color:#7d8e90; font-size:12px}
QLabel#approvalsSession {font-size:14px; font-weight:700}
QLabel#approvalsQuestion {font-size:16px; font-weight:750}
QLabel#approvalsCount {color:#7d8e90; font-size:11px; font-weight:700}
QLabel#approvalsNote {color:#ffb17a; font-size:12px; font-weight:650}
QLabel#approvalsPill {border-radius:9px; padding:2px 9px; font-size:11px; font-weight:750;
  letter-spacing:0.8px}
QLabel#approvalsPill[kind="package"] {background:#332821; color:#ffb17a}
QLabel#approvalsPill[kind="delegation"] {background:#1b2f2a; color:#92d8bd}
QFrame#approvalsCard {background:#1c2729; border:1px solid #2a3739; border-radius:12px}
QFrame#approvalsCard[kind="package"] {border-color:#5c4637}
QFrame#approvalsCard[kind="delegation"] {border-color:#2f4c44}
QFrame#approvalsCard[busy="true"] {border-color:#334043}
QFrame#approvalsEmpty {background:#141d1f; border:1px dashed #2f3d40; border-radius:14px}
QPlainTextEdit#approvalsPrompt {background:#111819; color:#e6e1d6; border:1px solid #2b3739;
  border-radius:8px; padding:6px 8px; font-size:13px; selection-background-color:#294242}
QPlainTextEdit#approvalsPrompt:focus {border-color:#9caca8}
QPushButton#approvalsApprove {background:#ffb17a; border:1px solid #ffb17a; color:#271d19;
  font-weight:750; border-radius:9px; padding:8px 16px; min-height:18px}
QPushButton#approvalsApprove:hover {background:#ffbf96; border-color:#ffbf96}
QPushButton#approvalsApprove:focus {border-color:#f7f2e7}
QPushButton#approvalsDeny {background:transparent; color:#f28e86; border:1px solid #5a3a37;
  border-radius:9px; padding:8px 16px; min-height:18px; font-weight:650}
QPushButton#approvalsDeny:hover {background:#2a1d1c; border-color:#f28e86}
QPushButton#approvalsDeny:focus {border-color:#f7f2e7}
QPushButton#approvalsInspect {background:#1c2729; border:1px solid #334043; border-radius:9px;
  padding:8px 14px; min-height:18px; font-weight:650}
QPushButton#approvalsInspect:hover {border-color:#627477}
QPushButton#approvalsInspect:focus {border-color:#ffb17a}
QPushButton#approvalsApprove:disabled, QPushButton#approvalsDeny:disabled {background:#1b2325;
  color:#657578; border-color:#293437}
"""


def _text(value):
    return value if isinstance(value, str) and value.strip() else None


def session_context(task, by_id, now):
    """One factual context line for a session: role, lead, model, progress, lease, id."""
    if task.get("fleet_id"):
        role = "Lead agent" if task.get("children") else "Child agent"
    elif isinstance(task.get("agent"), dict):
        role = "Agent"
    else:
        role = "Coding session" if task.get("mode") == "coding" else "Session"
    parts = [role]
    parent = by_id.get(task.get("parent_id")) if isinstance(task.get("parent_id"), str) else None
    if parent is not None and parent is not task:
        parts.append("for " + task_name(parent))
    run = task.get("agent")
    if isinstance(run, dict):
        source = PROVIDERS.get(run.get("provider"), "")
        model = clear_text(run.get("model"), 60)
        if source or model:
            parts.append(f"{source} {model}".strip())
        step, limit = number(run.get("step")), number(run.get("limit"))
        if limit:
            parts.append(f"Step {min(step, limit)} of {limit}")
    left = minutes_left(task, now)
    if left:
        parts.append(left)
    parts.append(task["id"][:8])
    return "  ·  ".join(p for p in parts if p)


def requests(tasks):
    """Pending owner decisions in stable order: [(key, task)].

    key = (kind, task_id, request_id or None, subject) where subject is the
    exact package string or delegation prompt the decision refers to.
    """
    found = []
    for task in tasks or []:
        if not isinstance(task, dict) or not isinstance(task.get("id"), str) or task.get("state") != "running":
            continue
        package = task.get("pending_package")
        if package not in (None, False, ""):
            # A malformed package value still appears, bound to a non-string subject that cannot be decided.
            subject = package if isinstance(package, str) else ("unsupported", repr(package)[:200])
            found.append((("package", task["id"], _text(task.get("request_id")), subject), task))
        delegation = task.get("delegation")
        if isinstance(delegation, dict):
            prompt = delegation.get("prompt")
            found.append((("delegation", task["id"], _text(delegation.get("id")),
                           prompt if isinstance(prompt, str) else ""), task))

    def order(item):
        key, task = item
        created = task.get("created_at")
        created = created if isinstance(created, (int, float)) and not isinstance(created, bool) else float("inf")
        return created, key[1], key[0] != "package"

    return sorted(found, key=order)


class Button(W.QPushButton):
    """Card button: Enter activates it like Space, and focusing it scrolls it into view."""

    def __init__(self, text, name, scroll):
        super().__init__(text, objectName=name)
        self.scroll = scroll
        self.setCursor(Qt.PointingHandCursor)
        self.setAutoDefault(False)

    def keyPressEvent(self, event):
        # Outside a dialog Qt buttons ignore Enter; treat it like Space on this page.
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not event.isAutoRepeat():
            if self.isEnabled():
                self.click()
            event.accept()
            return
        super().keyPressEvent(event)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.scroll.ensureWidgetVisible(self, 16, 24)


class Scroll(W.QScrollArea):
    """Scroll area that reports viewport width changes so cards can reflow before Qt lays them out."""

    def __init__(self, on_width):
        super().__init__(objectName="approvalsScroll")
        self.on_width = on_width

    def resizeEvent(self, event):
        bar = self.verticalScrollBar()
        self.on_width(event.size().width() - 2 * self.frameWidth()
                      - (bar.sizeHint().width() if bar.isVisible() else 0))
        super().resizeEvent(event)


class ApprovalCard(W.QFrame):
    """One pending decision, bound for its lifetime to the request in ``key``."""

    def __init__(self, panel, key):
        super().__init__(objectName="approvalsCard")
        self.panel, self.key = panel, key
        self.kind, self.task_id, self.request_id, self.subject = key
        self.armed, self.busy, self.paused, self.last_click = False, False, False, 0.0
        self.state = None
        self.setAttribute(Qt.WA_StyledBackground)
        self.setProperty("kind", self.kind)
        self.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Maximum)
        self.setFocusPolicy(Qt.NoFocus)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(7)

        top = W.QHBoxLayout()
        top.setSpacing(10)
        pill = text_label("PACKAGE" if self.kind == "package" else "DELEGATION", "approvalsPill")
        pill.setProperty("kind", self.kind)
        self.session = Line("approvalsSession")
        top.addWidget(pill, 0, Qt.AlignVCenter)
        top.addWidget(self.session, 1)
        layout.addLayout(top)

        self.question = text_label("", "approvalsQuestion", True)
        layout.addWidget(self.question)
        self.explain = text_label("", "approvalsMuted", True)
        layout.addWidget(self.explain)
        self.prompt = None
        if self.kind == "delegation":
            layout.addSpacing(2)
            layout.addWidget(text_label("REQUEST TEXT FROM THE AGENT  ·  UNTRUSTED", "approvalsCaption", True))
            self.prompt = W.QPlainTextEdit(objectName="approvalsPrompt")
            self.prompt.setReadOnly(True)
            self.prompt.setTabChangesFocus(True)
            self.prompt.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
            self.prompt.setLineWrapMode(W.QPlainTextEdit.WidgetWidth)
            self.prompt.setContextMenuPolicy(Qt.NoContextMenu)
            self.prompt.setAccessibleName("Delegation request text")
            text = clean(self.subject, PROMPT_CHARS, PROMPT_LINES).strip() or "(The agent sent no request text.)"
            self.prompt.setPlainText(text)
            self.prompt_lines = text.split("\n")
            self.prompt_width = None
            layout.addWidget(self.prompt)
        self.context = Line("approvalsDim")
        layout.addWidget(self.context)
        self.note = text_label("", "approvalsNote", True)
        self.note.hide()
        layout.addWidget(self.note)

        layout.addSpacing(3)
        self.actions = W.QBoxLayout(W.QBoxLayout.LeftToRight)
        self.actions.setSpacing(8)
        self.inspect = self._button("Inspect session", "approvalsInspect", self._inspect)
        self.deny = self._button("Deny", "approvalsDeny", lambda: self._decide(False))
        approve_text = "Approve" if self.kind == "package" else "Approve…"
        self.approve = self._button(approve_text, "approvalsApprove", lambda: self._decide(True))
        self.actions.addWidget(self.inspect)
        self.actions.addStretch(1)
        self.actions.addWidget(self.deny)
        self.actions.addWidget(self.approve)
        layout.addLayout(self.actions)

    def _button(self, text, name, slot):
        item = Button(text, name, self.panel.scroll)
        item.clicked.connect(slot)
        return item

    def decidable(self):
        return self.request_id is not None and isinstance(self.subject, str)

    def update_task(self, task, by_id, now, busy):
        name = task_name(task)
        if self.kind == "package":
            package = package_name(task.get("pending_package")) or "an unnamed package"
            question = f"Install {package} in this VM?"
            explain = "Offline package from the guest image cache. The host system is not changed."
            approve_tip = f"Install {package} in this session's guest"
        else:
            package = ""
            question = "Start a child agent?"
            explain = ("The agent asks to hand part of its task to a new disposable VM. "
                       "Approving opens a form where you choose the model and confirm the launch.")
            approve_tip = "Choose a model and review the launch before anything starts"
        paused = bool(task.get("paused"))
        context = session_context(task, by_id, now)
        state = (name, question, explain, context, busy, paused)
        if state == self.state:
            return
        self.state, self.paused = state, paused
        self.session.show_text(name)
        self.question.setText(question)
        self.explain.setText(explain)
        self.context.show_text(context)
        self.context.setToolTip(tip(context.replace("  ·  ", "\n") + f"\nTask {self.task_id}"))
        self.session.setToolTip(tip(name))
        what = f"package {package}" if self.kind == "package" else "delegation request"
        self.approve.setAccessibleName(f"Approve {what} from {name}")
        self.deny.setAccessibleName(f"Deny {what} from {name}")
        self.inspect.setAccessibleName(f"Inspect session {name}")
        self.approve.setToolTip(tip(approve_tip))
        self.deny.setToolTip(tip("Refuse this request. The session keeps running."))
        self.setAccessibleName(f"{question} {name}")
        self.set_busy(busy)

    def set_busy(self, busy):
        self.busy = busy
        if busy:
            note = "Working…"
        elif not self.decidable():
            note = "This request is incomplete. Inspect the session to decide."
        elif self.paused:
            note = "Paused in Kitsu. Resume the session before approving."
        else:
            note = ""
        self.note.setText(note)
        self.note.setVisible(bool(note))
        restyle(self, "busy", "true" if busy else "false")
        self.refresh_buttons()

    def arm(self):
        self.armed = True
        self.refresh_buttons()

    def refresh_buttons(self):
        focus = W.QApplication.focusWidget()
        ready = self.armed and not self.busy and self.decidable()
        self.deny.setEnabled(ready)
        self.approve.setEnabled(ready and not self.paused)
        # Keep keyboard focus inside this card instead of letting Qt jump to another request.
        if focus in (self.deny, self.approve) and not focus.isEnabled():
            self.inspect.setFocus(Qt.OtherFocusReason)

    def resize_for(self, width):
        """Lay the card out for ``width``: stacked actions when narrow, a prompt box sized to its text."""
        direction = W.QBoxLayout.LeftToRight if width >= NARROW else W.QBoxLayout.TopToBottom
        if self.actions.direction() != direction:
            self.actions.setDirection(direction)
        if self.prompt is not None and width != self.prompt_width:
            self.prompt_width = width
            metrics = self.prompt.fontMetrics()
            per_line = max(16, (width - 64) // max(1, metrics.averageCharWidth()))
            lines = sum(max(1, -(-len(line) // per_line)) for line in self.prompt_lines)
            self.prompt.setFixedHeight(metrics.lineSpacing() * min(6, max(2, lines)) + 30)

    def _inspect(self):
        self.panel.open_task.emit(self.task_id)

    def _decide(self, approve):
        if not (self.armed and not self.busy and self.decidable()) or (approve and self.paused):
            return
        now = time.monotonic()
        if now - self.last_click < REPEAT_GUARD:
            return
        if not self.panel.is_current(self.key):
            return
        self.last_click = now
        if self.kind == "package":
            self.panel.decide_package.emit(self.task_id, self.subject, self.request_id, approve)
        else:
            self.panel.decide_delegation.emit(self.task_id, self.request_id, approve)


class ApprovalsPanel(W.QWidget):
    """Every pending package and delegation decision across the project's running sessions."""
    open_task = C.Signal(str)
    decide_package = C.Signal(str, str, str, bool)
    decide_delegation = C.Signal(str, str, bool)
    count_changed = C.Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent, objectName="approvalsPanel")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setStyleSheet(APPROVALS_STYLE)
        self.setMinimumWidth(300)
        self.arm_delay_ms = ARM_DELAY_MS
        self.cards, self.busy, self.order, self._previous, self.count = {}, set(), [], [], None
        self.setFocusPolicy(Qt.ClickFocus)
        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        header = W.QWidget()
        top = self.header_layout = W.QVBoxLayout(header)
        top.setContentsMargins(28, 24, 28, 14)
        top.setSpacing(3)
        top.addWidget(text_label("APPROVALS", "approvalsCaption"))
        self.heading = text_label("Approval inbox", "approvalsHeading")
        top.addWidget(self.heading)
        self.subtitle = Line("approvalsMuted")
        top.addWidget(self.subtitle)
        outer.addWidget(header)

        self.scroll = Scroll(self._reflow)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setFrameShape(W.QFrame.NoFrame)
        self.scroll.setFocusPolicy(Qt.NoFocus)
        content = W.QWidget(objectName="approvalsContent")
        content.setAttribute(Qt.WA_StyledBackground)
        body = self.body_layout = W.QVBoxLayout(content)
        body.setContentsMargins(28, 4, 28, 28)
        body.setSpacing(12)
        self.empty = self._empty_state()
        body.addWidget(self.empty)
        self.list = W.QVBoxLayout()
        self.list.setSpacing(12)
        body.addLayout(self.list)
        body.addStretch(1)
        self.scroll.setWidget(content)
        outer.addWidget(self.scroll, 1)
        self.set_tasks([])

    def _empty_state(self):
        box = W.QFrame(objectName="approvalsEmpty")
        box.setAttribute(Qt.WA_StyledBackground)
        layout = W.QVBoxLayout(box)
        layout.setContentsMargins(24, 28, 24, 28)
        layout.setSpacing(8)
        heading = text_label("Nothing needs your decision", "approvalsSession")
        heading.setAlignment(Qt.AlignHCenter)
        layout.addWidget(heading)
        self.empty_note = text_label("", "approvalsMuted", True)
        self.empty_note.setAlignment(Qt.AlignHCenter)
        layout.addWidget(self.empty_note)
        return box

    # Public API -----------------------------------------------------------------

    def set_tasks(self, tasks):
        """Refresh from ``Mission.tasks()``. Cheap when nothing changed; widgets are reused."""
        tasks = [t for t in tasks or [] if isinstance(t, dict) and isinstance(t.get("id"), str)]
        by_id = {t["id"]: t for t in tasks}
        found = requests(tasks)
        now = time.time()
        running = sum(t.get("state") == "running" for t in tasks)
        keys = [key for key, _ in found]
        self.order = keys

        focus = W.QApplication.focusWidget()
        lost_focus = None
        wanted = set(keys)
        for key in [k for k in self.cards if k not in wanted]:
            card = self.cards.pop(key)
            if focus is not None and card.isAncestorOf(focus):
                lost_focus = self._old_position(key)
            card.hide()
            self.list.removeWidget(card)
            card.deleteLater()
        for key, task in found:
            card = self.cards.get(key)
            if card is None:
                card = self.cards[key] = ApprovalCard(self, key)
                card.resize_for(self._card_width())
                self._arm_later(card)
            card.update_task(task, by_id, now, key[1] in self.busy)
        self._place([self.cards[k] for k in keys])
        self._previous = keys
        if lost_focus is not None:
            self._restore_focus(lost_focus)

        sessions = len({k[1] for k in keys})
        if keys:
            noun = "decision" if len(keys) == 1 else "decisions"
            where = "1 session" if sessions == 1 else f"{sessions} sessions"
            subtitle = f"{len(keys)} {noun} waiting across {where}"
        else:
            subtitle = "All clear" + (f"  ·  {running} running session{'s' if running != 1 else ''}"
                                      if running else "")
        self.subtitle.show_text(subtitle)
        self.empty_note.setText(
            "Package and delegation requests from this project's running sessions appear here."
            if running else "Start a session or fleet. Requests from its agents appear here.")
        self.empty.setVisible(not keys)
        if len(keys) != self.count:
            self.count = len(keys)
            self.count_changed.emit(self.count)

    def set_busy(self, task_id, busy):
        """Mark a session's decision as in flight (True) or settled (False). Safe to call any time."""
        if busy:
            self.busy.add(task_id)
        else:
            self.busy.discard(task_id)
        for card in self.cards.values():
            if card.task_id == task_id:
                card.set_busy(bool(busy))

    def pending_count(self):
        return len(self.order)

    def is_current(self, key):
        return key in self.cards and key[1] not in self.busy and self.isEnabled()

    # Internals ------------------------------------------------------------------

    def _arm_later(self, card):
        card.armed = False
        card.refresh_buttons()
        if self.arm_delay_ms <= 0:
            card.arm()
            return
        key = card.key
        C.QTimer.singleShot(self.arm_delay_ms, self, lambda: self._arm(key, card))

    def _arm(self, key, card):
        if self.cards.get(key) is card:
            card.arm()

    def _place(self, widgets):
        current = [self.list.itemAt(i).widget() for i in range(self.list.count())]
        if current != widgets:
            while self.list.count():
                self.list.takeAt(0)
            for widget in widgets:
                self.list.addWidget(widget)
                widget.show()
            for first, second in zip(widgets, widgets[1:]):
                W.QWidget.setTabOrder(first.approve, second.prompt or second.inspect)

    def _old_position(self, key):
        return self._previous.index(key) if key in self._previous else 0

    def _restore_focus(self, position):
        """A request the owner was focused on went away: focus the next card's Inspect, never Approve."""
        if self.order:
            card = self.cards[self.order[min(position, len(self.order) - 1)]]
            card.inspect.setFocus(Qt.OtherFocusReason)
        else:
            self.setFocus(Qt.OtherFocusReason)

    def _card_width(self, viewport=None):
        viewport = self.scroll.viewport().width() if viewport is None else viewport
        margins = self.body_layout.contentsMargins()
        return viewport - margins.left() - margins.right()

    def _reflow(self, viewport):
        width = self._card_width(viewport)
        for card in self.cards.values():
            card.resize_for(width)

    def showEvent(self, event):
        # Re-arm so a click that switched to this page cannot land on a decision.
        for card in self.cards.values():
            self._arm_later(card)
        super().showEvent(event)

    def resizeEvent(self, event):
        side = 28 if event.size().width() >= 520 else 16
        if self.body_layout.contentsMargins().left() != side:
            self.header_layout.setContentsMargins(side, 24 if side == 28 else 16, side, 14)
            self.body_layout.setContentsMargins(side, 4, side, side)
        super().resizeEvent(event)
