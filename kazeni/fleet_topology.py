"""Responsive Qt topology for the fleet dashboard's existing snapshots."""
from collections import defaultdict
from dataclasses import dataclass

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .agent_dispatch import DONE
from .agent_panel import tip
from .fleet_panel import Dot, Line, text_label
from .studio_style import ACCENT
from .task_graph import task_graphs

LOCAL_HOST = ("local",)
RECENT_PER_HOST = 4
HANDOFF_LIMIT = 6

STYLE = """
QScrollArea#topologyScroll {background:#101819; border:1px solid #2b393b; border-radius:9px}
QScrollArea#topologyScroll:focus {border-color:#6e9a8b}
QFrame#topologyHost {background:#1b292b; border:1px solid #3c5552; border-radius:9px}
QFrame#topologyHost[local="true"] {background:#21332f; border-color:#54766d}
QPushButton#topologySession {background:#1b2628; border:1px solid #344649; border-radius:8px; padding:0}
QPushButton#topologySession:hover {background:#253638; border-color:#658880}
QPushButton#topologySession:focus {background:#253638; border:2px solid #ffb17a}
QLabel#topologyName {font-size:14px; font-weight:750}
QLabel#topologyType, QLabel#topologyDetail {color:#b4c4bf; font-size:12px}
QLabel#topologyStatus {font-size:12px; font-weight:700}
QLabel#topologyHeading {font-size:15px; font-weight:750}
"""


@dataclass(frozen=True)
class Host:
    key: tuple
    name: str
    kind: str
    status: str
    color: str
    metrics: tuple[str, ...] = ()
    detail: str = ""

    @property
    def registered(self):
        return self.kind == "Registered worker"


@dataclass(frozen=True)
class Session:
    key: tuple[str, str]
    host: tuple
    name: str
    status: str
    color: str
    detail: str
    finished: bool


@dataclass(frozen=True)
class Handoff:
    source: tuple[str, str]
    target: tuple[str, str]
    kind: str


def recent_handoffs(tasks, records):
    """Derive links from saved local tasks and outbound dispatch records."""
    by_id = {task["id"]: task for task in tasks}
    links = []
    for graph in task_graphs(by_id):
        for source, target in graph.edges:
            kind = "Delegation" if by_id[target].get("delegated_from") == source else "Fleet dependency"
            task = by_id[target]
            links.append((Handoff(("local", source), ("local", target), kind),
                          task["state"] == "closed", task.get("closed_at") or task.get("created_at") or 0))
    for target, task in by_id.items():
        source = task.get("restored_from")
        if isinstance(source, str) and source in by_id and source != target:
            links.append((Handoff(("local", source), ("local", target), "Patch restore"),
                          task["state"] == "closed", task.get("closed_at") or task.get("created_at") or 0))
    dispatches = {record["id"] for record in records}
    for record in records:
        target = record["id"]
        source = record.get("handoff_source")
        if isinstance(source, str) and source in dispatches and source != target:
            if record["state"] in ("not-started", "refused"):
                continue
            closed = record["state"] in DONE
            checked = record.get("checked_at") if closed else None
            links.append((Handoff(("remote", source), ("remote", target), "Remote patch handoff"),
                          closed, checked or record.get("created_at") or 0))

    links.sort(key=lambda row: row[2], reverse=True)
    closed = [link for link, finished, _ in links if finished]
    live = [link for link, finished, _ in links if not finished]
    live = live[:max(HANDOFF_LIMIT // 2, HANDOFF_LIMIT - len(closed))]
    return tuple(live + closed[:HANDOFF_LIMIT - len(live)])


def card_layout(widget):
    layout = W.QVBoxLayout(widget)
    layout.setContentsMargins(11, 8, 11, 8)
    layout.setSpacing(2)
    return layout


def card_line(layout, name):
    text = Line(name)
    text.setAttribute(Qt.WA_TransparentForMouseEvents)
    layout.addWidget(text)
    return text


def card_status(layout):
    line = W.QHBoxLayout()
    line.setSpacing(6)
    dot = Dot(7)
    dot.setAttribute(Qt.WA_TransparentForMouseEvents)
    line.addWidget(dot)
    status = card_line(line, "topologyStatus")
    line.setStretch(1, 1)
    layout.addLayout(line)
    return dot, status


def show_status(dot, label, status, color):
    dot.set_color(color)
    label.show_text(status)
    label.setStyleSheet(f"color:{color}")


class HostCard(W.QFrame):
    def __init__(self, parent, host):
        super().__init__(parent, objectName="topologyHost")
        self.setProperty("local", "true" if host.key == LOCAL_HOST else "false")
        layout = card_layout(self)
        self.name = card_line(layout, "topologyName")
        self.kind = card_line(layout, "topologyType")
        self.dot, self.status = card_status(layout)
        self.metrics = [card_line(layout, "topologyDetail") for _ in range(3)]
        layout.addStretch()
        self.host = None
        self.set_host(host)

    def set_host(self, host):
        if host == self.host:
            return
        self.host = host
        self.name.show_text(host.name)
        self.kind.show_text(host.kind)
        show_status(self.dot, self.status, host.status, host.color)
        for label, value in zip(self.metrics, (*host.metrics, "", "", "")):
            label.show_text(value)
            label.setVisible(bool(value))
        details = (host.name, host.kind, host.status, *host.metrics, host.detail)
        self.setAccessibleName(", ".join(filter(None, details)))
        self.setToolTip(tip("\n".join(filter(None, details))))


class SessionCard(W.QPushButton):
    def __init__(self, parent, session, activate):
        super().__init__(parent, objectName="topologySession")
        self.setAutoDefault(False)
        self.setCursor(Qt.PointingHandCursor)
        layout = card_layout(self)
        self.name = card_line(layout, "topologyName")
        self.dot, self.status = card_status(layout)
        self.detail = card_line(layout, "topologyDetail")
        layout.addStretch()
        self.session = None
        self.set_session(session)
        self.clicked.connect(lambda: activate(self.session.key))

    def set_session(self, session, relationship="", host_name=""):
        if (session, relationship, host_name) == (self.session, getattr(self, "relationship", ""),
                                                  getattr(self, "host_name", "")):
            return
        self.session, self.relationship, self.host_name = session, relationship, host_name
        self.name.show_text(session.name)
        show_status(self.dot, self.status, session.status, session.color)
        self.detail.show_text(host_name or session.detail)
        action = "Open dispatch" if session.key[0] == "remote" else "Open session"
        self.setAccessibleName(f"{action} · {session.name} · {session.status}")
        self.setAccessibleDescription(". ".join(filter(None, (host_name, relationship, session.detail))))
        self.setToolTip(tip("\n".join(filter(None, (session.name, session.status, host_name, session.detail,
                                                   relationship, action)))))

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.click()
        else:
            super().keyPressEvent(event)


class TopologyCanvas(W.QWidget):
    open_session = C.Signal(tuple)

    MARGIN = 18
    HOST_X = 38
    HOST_WIDTH = 174
    HOST_HEIGHT = 129
    CARD_MIN = 162
    CARD_MAX = 262
    CARD_HEIGHT = 76
    GAP = 12
    BRANCH = 22

    def __init__(self):
        super().__init__()
        self.host_cards, self.session_cards, self.handoff_cards = {}, {}, {}
        self.groups, self.handoffs = (), ()
        self.lanes, self.lines, self.arrows = [], [], []
        self.empty_labels = []
        self.handoff_heading = text_label("Handoffs", "topologyHeading")
        self.handoff_heading.setParent(self)
        self.handoff_heading.hide()

    def set_snapshot(self, hosts, sessions, handoffs):
        by_host = defaultdict(list)
        by_session = {session.key: session for session in sessions}
        for session in sessions:
            by_host[session.host].append(session)
        groups = []
        for host in hosts:
            work = by_host[host.key]
            active = [session.key for session in work if not session.finished]
            closed = [session.key for session in work if session.finished]
            groups.append((host.key, tuple(active + closed[:RECENT_PER_HOST]), max(0, len(closed) - RECENT_PER_HOST)))

        self.remove_cards(self.host_cards, {host.key for host in hosts})
        for host in hosts:
            node = self.host_cards.get(host.key)
            if node is None:
                node = self.host_cards[host.key] = HostCard(self, host)
                node.show()
            node.set_host(host)

        visible = {key for _, group, _ in groups for key in group}
        self.remove_cards(self.session_cards, visible)
        for key in visible:
            self.card(self.session_cards, key, by_session[key])

        self.remove_cards(self.handoff_cards, set(handoffs))
        for link in handoffs:
            source, target = by_session[link.source], by_session[link.target]
            if link not in self.handoff_cards:
                heading = text_label(link.kind, "topologyType")
                heading.setParent(self)
                self.handoff_cards[link] = heading, SessionCard(self, source, self.open_session.emit), SessionCard(
                    self, target, self.open_session.emit)
                for widget in self.handoff_cards[link]:
                    widget.show()
            _, source_card, target_card = self.handoff_cards[link]
            source_card.set_session(source, f"{link.kind} to {target.name}", self.host_cards[source.host].host.name)
            target_card.set_session(target, f"{link.kind} from {source.name}", self.host_cards[target.host].host.name)

        structure = tuple(groups), handoffs
        if structure != (self.groups, self.handoffs):
            self.groups, self.handoffs = structure
            self.handoff_heading.setVisible(bool(handoffs))
            order = [self.session_cards[key] for _, group, _ in groups for key in group]
            order.extend(card for link in handoffs for card in self.handoff_cards[link][1:])
            for first, second in zip(order, order[1:]):
                W.QWidget.setTabOrder(first, second)
            self.arrange()

    @staticmethod
    def remove_cards(cards, keys):
        for key in cards.keys() - keys:
            removed = cards.pop(key)
            for widget in removed if isinstance(removed, tuple) else (removed,):
                widget.hide()
                widget.deleteLater()

    def card(self, cards, key, session):
        node = cards.get(key)
        if node is None:
            node = cards[key] = SessionCard(self, session, self.open_session.emit)
            node.show()
        node.set_session(session)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.oldSize().width() != event.size().width():
            self.arrange()

    def arrange(self):
        for label in self.empty_labels:
            label.hide()
        self.lanes, self.lines, self.arrows = [], [], []
        x = self.HOST_X + self.HOST_WIDTH + 35
        span = max(self.CARD_MIN, self.width() - x - self.MARGIN)
        columns = max(1, (span + self.GAP) // (self.CARD_MIN + self.GAP))
        y = self.MARGIN
        root_y = None
        last_worker_y = None
        rail = self.HOST_X - 14
        labels = 0

        for host, keys, hidden in self.groups:
            top = y
            node = self.host_cards[host]
            node.setGeometry(self.HOST_X, top, self.HOST_WIDTH, self.HOST_HEIGHT)
            center = top + self.HOST_HEIGHT / 2
            if host == LOCAL_HOST:
                root_y = center
            elif node.host.registered:
                last_worker_y = center
                self.add_line(((rail, center), (self.HOST_X, center)), "#53716c")

            trunk = x - 15
            if keys:
                last_row = (len(keys) - 1) // columns
                branch_end = top + 8 + last_row * (self.BRANCH + self.CARD_HEIGHT)
                self.add_line(((self.HOST_X + self.HOST_WIDTH, center), (trunk, center)), "#577b73")
                self.add_line(((trunk, top + 8), (trunk, max(center, branch_end))), "#577b73")
            for offset in range(0, len(keys), columns):
                row = keys[offset:offset + columns]
                card_width = min(self.CARD_MAX, (span + self.GAP) // len(row) - self.GAP)
                centers = [x + index * (card_width + self.GAP) + card_width / 2
                           for index in range(len(row))]
                line_y = y + 8
                self.add_line(((trunk, line_y), (centers[-1], line_y)), "#577b73")
                for index, key in enumerate(row):
                    card = self.session_cards[key]
                    card.setGeometry(x + index * (card_width + self.GAP), y + self.BRANCH,
                                     card_width, self.CARD_HEIGHT)
                    self.add_line(((centers[index], line_y), (centers[index], y + self.BRANCH)), "#577b73")
                y += self.BRANCH + self.CARD_HEIGHT
            if not keys or hidden:
                if labels == len(self.empty_labels):
                    label = text_label("", "topologyDetail")
                    label.setParent(self)
                    self.empty_labels.append(label)
                label = self.empty_labels[labels]
                labels += 1
                label.setText(f"{hidden} more in Sessions" if keys else "No project sessions")
                label_y = y + 5 if keys else int(center - 10)
                label.setGeometry(x, label_y, span, 20)
                label.show()
                if keys:
                    y = label_y + 20
            y = max(y + 5, top + self.HOST_HEIGHT)
            self.lanes.append(C.QRectF(self.MARGIN - 6, top - 8, self.width() - 2 * self.MARGIN + 12, y - top + 16))
            y += 24

        if root_y is not None and last_worker_y is not None:
            self.add_line(((self.HOST_X, root_y), (rail, root_y), (rail, last_worker_y)), "#53716c")

        if self.handoffs:
            self.handoff_heading.setGeometry(self.MARGIN, y, 250, 22)
            y += 31
            # Keep each edge legible without horizontal scrolling on a laptop.
            width = min(self.CARD_MAX, (self.width() - self.MARGIN * 2 - 60) // 2)
            for link in self.handoffs:
                heading, source, target = self.handoff_cards[link]
                heading.setGeometry(self.MARGIN, y, width, 18)
                y += 21
                left, right = self.MARGIN, self.MARGIN + width + 60
                source.setGeometry(left, y, width, self.CARD_HEIGHT)
                target.setGeometry(right, y, width, self.CARD_HEIGHT)
                middle = y + self.CARD_HEIGHT / 2
                end = right - 4
                self.add_line(((left + width, middle), (end, middle)), ACCENT)
                self.arrows.append(G.QPolygonF((C.QPointF(end, middle), C.QPointF(end - 7, middle - 4),
                                                C.QPointF(end - 7, middle + 4))))
                y += self.CARD_HEIGHT + 14

        self.setMinimumHeight(y + 4)
        self.update()

    def add_line(self, points, color):
        self.lines.append((G.QPolygonF([C.QPointF(x, y) for x, y in points]), color))

    def paintEvent(self, event):
        painter = G.QPainter(self)
        painter.setRenderHint(G.QPainter.Antialiasing)
        area = event.rect()
        painter.fillRect(area, G.QColor("#101819"))
        painter.setPen(G.QPen(G.QColor("#2b393b"), 2, Qt.SolidLine, Qt.RoundCap))
        pitch = 20
        points = [C.QPoint(x, y) for x in range(area.left() // pitch * pitch + 1, area.right() + 1, pitch)
                  for y in range(area.top() // pitch * pitch + 1, area.bottom() + 1, pitch)]
        if points:
            painter.drawPoints(G.QPolygon(points))
        painter.setPen(G.QPen(G.QColor("#26383a")))
        painter.setBrush(G.QColor("#121d1f"))
        for lane in self.lanes:
            if lane.intersects(C.QRectF(area)):
                painter.drawRoundedRect(lane, 10, 10)
        for line, color in self.lines:
            if line.boundingRect().adjusted(-2, -2, 2, 2).intersects(C.QRectF(area)):
                painter.setPen(G.QPen(G.QColor(color), 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                painter.drawPolyline(line)
        painter.setPen(Qt.NoPen)
        painter.setBrush(G.QColor(ACCENT))
        for arrow in self.arrows:
            painter.drawPolygon(arrow)
        painter.end()


class FleetTopology(W.QWidget):
    open_session = C.Signal(tuple)

    def __init__(self):
        super().__init__()
        self.setStyleSheet(STYLE)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        header = W.QHBoxLayout()
        self.summary = text_label("", "muted")
        header.addWidget(self.summary, 1)
        self.jump = W.QPushButton("Handoffs ↓")
        self.jump.setAccessibleName("Jump to handoffs")
        self.jump.setAutoDefault(False)
        self.jump.setCursor(Qt.PointingHandCursor)
        self.jump.hide()
        header.addWidget(self.jump)
        layout.addLayout(header)

        self.scroll = W.QScrollArea(objectName="topologyScroll", widgetResizable=True)
        self.scroll.setAccessibleName("Fleet topology")
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.canvas = TopologyCanvas()
        self.canvas.open_session.connect(self.open_session.emit)
        self.scroll.setWidget(self.canvas)
        self.jump.clicked.connect(self.show_handoffs)
        layout.addWidget(self.scroll, 1)

    def show_handoffs(self):
        if self.canvas.handoffs:
            _, source, _ = self.canvas.handoff_cards[self.canvas.handoffs[0]]
            source.setFocus()
            self.scroll.verticalScrollBar().setValue(self.canvas.handoff_heading.y() - 10)

    def set_snapshot(self, hosts, sessions, handoffs):
        workers = sum(host.registered for host in hosts)
        active = sum(not session.finished for session in sessions)
        self.summary.setText(f"{workers} registered {'worker' if workers == 1 else 'workers'} · "
                             f"{active} {'open session' if active == 1 else 'open sessions'}")
        self.jump.setVisible(bool(handoffs))
        self.canvas.set_snapshot(hosts, sessions, handoffs)
