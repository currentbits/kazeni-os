"""Editable graph of an agent workflow: assignments, patch hand-offs and the lead.

The canvas draws two to six assignments in dependency order with the lead
review on the right. The owner edits the dependencies directly on the graph:

* drag from one assignment to another, or select one, press **Space**, select
  the other and press **Space** again, to toggle a hand-off between them;
* press **1** to **6** to toggle whether the selected assignment waits
  for that assignment;
* click an arrow and press **Delete** to remove it, or press **Delete** on an
  assignment to clear everything it waits for;
* press **Return** (or double-click) to edit the selected node's text.

The widget never changes a template itself. It emits ``linkRequested(child,
need)`` and the editor applies the toggle through ``agent_workflows``, so the
same validation runs as for the **After** buttons and the launch path. A link
is always oriented from the earlier assignment to the later one.
"""
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from . import agent_workflows as model

NONE, LEAD = -1, -2
TEXT, SURFACE, LINE = "#f7f2e7", "#1c2729", "#334043"
MINT, PEACH, MUTED, RED = "#92d8bd", "#ffb17a", "#95a5a6", "#f28e86"
BACKGROUND, GRID, LEAD_FILL, SUBTLE = "#0e1517", "#293638", "#2a2420", "#99aaab"
NODE_W, NODE_H, HINT_H = 220, 56, 22
MIN_COLUMN_WIDTH, ROUTE_SPACING = 164, 10
HINT = "Drag or Space to link  ·  1–6 waits for  ·  Del removes  ·  Return edits"


def orient(a, b):
    """Return ``(child, need)`` for a link between two assignments, earlier first."""
    return max(a, b), min(a, b)


def link_state(needs, a, b):
    """Describe toggling a link between assignments ``a`` and ``b``.

    Returns ``(child, need, allowed, message)``. Removing an existing link is
    always allowed; adding one follows ``agent_workflows.can_need``.
    """
    if a == b or min(a, b) < 0 or max(a, b) >= len(needs):
        return None, None, False, "Choose two different assignments."
    child, need = orient(a, b)
    if need in needs[child]:
        remaining = [n + 1 for n in needs[child] if n != need]
        if remaining:
            sources = " + ".join(map(str, remaining))
            return child, need, True, f"Assignment {child + 1} will still wait for {sources}."
        return child, need, True, f"Assignment {child + 1} will start from HEAD."
    if model.can_need(needs, child, need):
        return child, need, True, f"Assignment {child + 1} will continue assignment {need + 1}’s patch."
    feeds = next(i for i, entry in enumerate(needs) if need in entry)
    return child, need, False, (f"Assignment {need + 1} already feeds assignment {feeds + 1}. "
                                "Each patch can continue in only one later VM.")


def describe(titles, needs):
    """Plain-language description of the graph for assistive technology."""
    parts = []
    for index, entry in enumerate(needs):
        name = titles[index].strip() or "untitled"
        start = ("waits for " + " and ".join(str(n + 1) for n in entry)) if entry else "starts from HEAD"
        parts.append(f"Assignment {index + 1}, {name}, {start}.")
    finals = [str(i + 1) for i in range(len(needs)) if all(i not in entry for entry in needs)]
    parts.append("Lead reviews the patch" + ("es" if len(finals) > 1 else "") + " of assignment"
                 + ("s " if len(finals) > 1 else " ") + " and ".join(finals) + ".")
    return " ".join(parts)


class WorkflowCanvas(W.QWidget):
    """Focusable, editable drawing of the team. See the module docstring."""

    linkRequested = C.Signal(int, int)      # child, need: toggle this dependency
    selectionChanged = C.Signal(int)        # assignment index, LEAD or NONE
    edgeSelected = C.Signal(int, int)       # child, need
    editRequested = C.Signal(int)           # assignment index or LEAD
    clearRequested = C.Signal(int)          # remove every dependency of this assignment
    notice = C.Signal(str, bool)            # message, True when it is a refusal

    def __init__(self, parent=None):
        super().__init__(parent)
        self.titles, self.needs = ["", ""], [[], []]
        self.selected, self.edge, self.link_from = NONE, None, None
        self.press = self.drag = self.hover = None
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.setMinimumSize(420, 150)
        self.setMaximumHeight(260)
        self.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Preferred)
        self.setAccessibleName("Workflow graph")
        self.setToolTip(self.TIP)
        self._describe()

    TIP = ("Drag from one assignment to another to pass its patch on. "
           "Select an assignment and press Space, then select another and press Space.")

    def node_tip(self, index):
        """Full text of a card, which may be elided on narrow windows."""
        if index == LEAD:
            return "Lead review. Return or double-click edits the lead prompt."
        entry = self.needs[index]
        start = ("Continues " + " + ".join(str(n + 1) for n in entry)) if entry else "Starts from HEAD"
        return f"{index + 1}. {self.titles[index].strip() or 'Untitled assignment'}\n{start}"

    def sizeHint(self):
        return C.QSize(640, 172)

    def minimumSizeHint(self):
        return C.QSize(420, 150)

    # ------------------------------------------------------------ state
    def show_steps(self, titles, needs):
        self.titles, self.needs = list(titles), [list(entry) for entry in needs]
        count = len(self.needs)
        # Stack parallel jobs without overlap. Long pipelines scroll with
        # the editor instead of shrinking the labels down to a single glyph.
        depths = model.depths(self.needs)
        rows = max(depths.count(level) for level in set(depths))
        height = max(150, rows * 56 + HINT_H + 32) + self.route_space()
        self.setMaximumHeight(max(260, height))
        self.setMinimumSize(max(420, (max(depths) + 2) * MIN_COLUMN_WIDTH + 28), height)
        if self.selected >= count:
            self.selected = count - 1
        if self.link_from is not None and self.link_from >= count:
            self.link_from = None
        if self.edge and (self.edge[0] >= count or self.edge[1] not in self.needs[self.edge[0]]):
            self.edge = None
        self._describe()
        self.update()

    def reset_interaction(self):
        self.selected, self.edge, self.link_from = NONE, None, None
        self.press = self.drag = self.hover = None
        self.setToolTip(self.TIP)
        self._describe()
        self.update()

    def select(self, index, emit=True):
        if index != self.selected:
            self.selected = index
            self.edge = None
            self._describe()
            self.update()
            if emit:
                self.selectionChanged.emit(index)

    def _describe(self):
        text = describe(self.titles, self.needs)
        if self.selected == LEAD:
            text = "Selected: lead review. " + text
        elif self.selected >= 0:
            text = f"Selected: assignment {self.selected + 1}. " + text
        if self.edge is not None:
            child, need = self.edge
            text = f"Selected: patch from assignment {need + 1} to {child + 1}. " + text
        if self.link_from is not None:
            text = f"Linking from assignment {self.link_from + 1}. " + text
        self.setAccessibleDescription(text)

    def order(self):
        """Keyboard order: assignments by stage, top to bottom, then the lead."""
        level = model.depths(self.needs)
        return sorted(range(len(self.needs)), key=lambda i: (level[i], i)) + [LEAD]

    # ------------------------------------------------------------ geometry
    def connections(self):
        used = {need for entry in self.needs for need in entry}
        return [(child, need) for child, entry in enumerate(self.needs) for need in entry] + [
            (LEAD, index) for index in range(len(self.needs)) if index not in used
        ]

    def route_space(self):
        levels = model.depths(self.needs)
        lead_level = max(levels) + 1
        return ROUTE_SPACING * sum((lead_level if child == LEAD else levels[child]) - levels[need] > 1
                                   for child, need in self.connections())

    def nodes(self):
        """Return ``(boxes, lead)`` rectangles for the current size."""
        level = model.depths(self.needs)
        columns = max(level, default=0) + 2
        area = C.QRectF(self.rect()).adjusted(14, 12, -14, -12 - HINT_H - self.route_space())
        width = area.width() / columns
        box_w = max(96.0, min(NODE_W, width - 28))
        box_h = min(NODE_H, max(40.0, (area.height() - 8) / max(1, max(level.count(d) for d in set(level)))
                                - 8))
        rows = {}
        place = []
        for depth in level:
            place.append((depth, rows.get(depth, 0)))
            rows[depth] = rows.get(depth, 0) + 1
        boxes = []
        for depth, slot in place:
            gap = area.height() / rows[depth]
            left = area.left() + depth * width + (width - box_w) / 2
            boxes.append(C.QRectF(left, area.top() + slot * gap + (gap - box_h) / 2, box_w, box_h))
        lead = C.QRectF(area.left() + (columns - 1) * width + (width - box_w) / 2,
                        area.center().y() - box_h / 2, box_w, box_h)
        return boxes, lead

    @staticmethod
    def curve(start, end):
        a = C.QPointF(start.right(), start.center().y())
        b = C.QPointF(end.left() - 3, end.center().y())
        path = G.QPainterPath(a)
        bend = max(22.0, abs(b.x() - a.x()) / 2)
        path.cubicTo(a + C.QPointF(bend, 0), b - C.QPointF(bend, 0), b)
        return path, b

    def edges(self):
        """``[(child, need, path, tip)]`` for dependencies, ``need`` LEAD for lead inputs."""
        boxes, lead = self.nodes()
        levels = model.depths(self.needs)
        lead_level = max(levels) + 1
        lane_y = self.height() - HINT_H - 8 - self.route_space()
        result = []
        for child, need in self.connections():
            end = lead if child == LEAD else boxes[child]
            end_level = lead_level if child == LEAD else levels[child]
            start = boxes[need]
            if end_level == levels[need] + 1:
                path, tip = self.curve(start, end)
            else:
                # A link that skips columns runs below their cards.
                tip = C.QPointF(end.left() - 3, end.center().y())
                start_x, end_x = start.right() + 10, end.left() - 14
                path = G.QPainterPath(C.QPointF(start.right(), start.center().y()))
                path.lineTo(start_x, start.center().y())
                path.lineTo(start_x, lane_y)
                path.lineTo(end_x, lane_y)
                path.lineTo(end_x, tip.y())
                path.lineTo(tip)
                lane_y += ROUTE_SPACING
            result.append((child, need, path, tip))
        return result

    def node_at(self, point):
        boxes, lead = self.nodes()
        for index, box in enumerate(boxes):
            if box.adjusted(-4, -4, 4, 4).contains(point):
                return index
        return LEAD if lead.adjusted(-4, -4, 4, 4).contains(point) else NONE

    def edge_at(self, point):
        stroker = G.QPainterPathStroker()
        stroker.setWidth(12)
        for child, need, path, _ in self.edges():
            if child != LEAD and stroker.createStroke(path).contains(point):
                return child, need
        return None

    # ------------------------------------------------------------ painting
    def paintEvent(self, event):
        p = G.QPainter(self)
        p.setRenderHint(G.QPainter.Antialiasing)
        p.fillRect(self.rect(), G.QColor(BACKGROUND))
        frame = C.QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(G.QPen(G.QColor(MINT if self.hasFocus() else GRID), 1))
        p.setBrush(G.QColor(BACKGROUND))
        p.drawRoundedRect(frame, 10, 10)
        boxes, lead = self.nodes()
        for child, need, path, tip in self.edges():
            if child == LEAD:
                self._edge(p, path, tip, MUTED, 1.4, Qt.DashLine)
            elif self.edge == (child, need):
                self._edge(p, path, tip, MINT, 3.0)
            elif self.hover == ("edge", child, need):
                self._edge(p, path, tip, "#ffc9a3", 2.4)
            else:
                self._edge(p, path, tip, PEACH, 2.0)
        if self.drag is not None:
            source, point = self.drag
            target = self.node_at(point)
            allowed = target >= 0 and link_state(self.needs, source, target)[2]
            start = boxes[source]
            path = G.QPainterPath(C.QPointF(start.right(), start.center().y()))
            path.lineTo(point)
            color = MINT if allowed else (RED if target >= 0 and target != source else SUBTLE)
            self._edge(p, path, point, color, 2.0, Qt.DashLine)
        font = p.font()
        font.setPixelSize(13)
        p.setFont(font)
        for index, box in enumerate(boxes):
            entry = self.needs[index]
            sub = ("After " + " + ".join(str(n + 1) for n in entry)) if entry else "Starts from HEAD"
            self._node(p, box, str(index + 1), self.titles[index].strip() or f"Assignment {index + 1}",
                       sub, SURFACE, TEXT, self._ring(index), not self.titles[index].strip())
        finals = sum(1 for i in range(len(boxes)) if all(i not in entry for entry in self.needs))
        self._node(p, lead, "L", "Lead review", f"Checks {finals} patch{'es' if finals != 1 else ''}",
                   LEAD_FILL, PEACH, self._ring(LEAD), False)
        small = p.font()
        small.setPixelSize(11)
        p.setFont(small)
        p.setPen(G.QColor(SUBTLE))
        hint = HINT
        if self.link_from is not None:
            hint = f"Linking from {self.link_from + 1}: select another assignment and press Space  ·  Esc cancels"
        elif self.edge is not None:
            child, need = self.edge
            hint = f"Patch from {need + 1} to {child + 1}  ·  Delete removes this link"
        area = C.QRectF(14, self.height() - HINT_H - 6, self.width() - 28, HINT_H)
        p.drawText(area, Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(hint, Qt.ElideRight, int(area.width())))
        p.end()

    def _ring(self, index):
        """Border colour and width for one node, or ``None`` for the default."""
        if self.drag is not None and index >= 0 and index != self.drag[0] and self.hover == ("node", index):
            return (MINT if link_state(self.needs, self.drag[0], index)[2] else RED), 2.4
        if index == self.link_from or (self.drag is not None and index == self.drag[0]):
            return PEACH, 2.4
        if index == self.selected:
            return (MINT if self.hasFocus() else PEACH), 2.0
        if self.hover == ("node", index):
            return "#46595b", 1.4
        return None

    @staticmethod
    def _edge(p, path, tip, color, width, style=Qt.SolidLine):
        pen = G.QPen(G.QColor(color), width, style)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        angle = path.angleAtPercent(1.0)
        line = C.QLineF(tip, tip + C.QPointF(9, 0))
        line.setAngle(angle + 180 - 24)
        left = line.p2()
        line.setAngle(angle + 180 + 24)
        p.setPen(Qt.NoPen)
        p.setBrush(G.QColor(color))
        p.drawPolygon(G.QPolygonF([tip, left, line.p2()]))

    @staticmethod
    def _node(p, box, badge, title, sub, fill, ink, ring, placeholder):
        color, width = ring or (LINE, 1.0)
        p.setPen(G.QPen(G.QColor(color), width))
        p.setBrush(G.QColor(fill))
        p.drawRoundedRect(box, 9, 9)
        disc = C.QRectF(box.left() + 9, box.center().y() - 11, 22, 22)
        p.setPen(Qt.NoPen)
        p.setBrush(G.QColor("#243335" if badge != "L" else "#3a2b22"))
        p.drawEllipse(disc)
        font = p.font()
        bold = G.QFont(font)
        bold.setBold(True)
        p.setFont(bold)
        p.setPen(G.QColor(PEACH))
        p.drawText(disc, Qt.AlignCenter, badge)
        area = box.adjusted(40, 6, -10, -6)
        metrics = p.fontMetrics()
        two = box.height() >= 46
        top = C.QRectF(area.left(), area.top(), area.width(), area.height() / 2 if two else area.height())
        p.setPen(G.QColor(SUBTLE if placeholder else ink))
        p.drawText(top, Qt.AlignLeft | (Qt.AlignBottom if two else Qt.AlignVCenter),
                   metrics.elidedText(title, Qt.ElideRight, int(area.width())))
        p.setFont(font)
        if two:
            small = G.QFont(font)
            small.setPixelSize(11)
            p.setFont(small)
            p.setPen(G.QColor(SUBTLE))
            p.drawText(C.QRectF(area.left(), area.center().y() + 1, area.width(), area.height() / 2),
                       Qt.AlignLeft | Qt.AlignTop, p.fontMetrics().elidedText(sub, Qt.ElideRight, int(area.width())))
            p.setFont(font)

    # ------------------------------------------------------------ links
    def request(self, a, b):
        """Toggle the link between two assignments, or explain why it cannot exist."""
        child, need, allowed, message = link_state(self.needs, a, b)
        if not allowed:
            self.notice.emit(message, True)
            return False
        self.linkRequested.emit(child, need)
        return True

    def waits_for(self, need):
        if self.selected < 0:
            return False
        if need == self.selected or need >= len(self.needs):
            self.notice.emit(f"Assignment {self.selected + 1} cannot wait for itself." if need == self.selected
                             else f"There is no assignment {need + 1}.", True)
            return False
        if need > self.selected:
            self.notice.emit(f"Assignment {self.selected + 1} can only wait for earlier assignments. "
                             "Move it later first (Alt+Down).", True)
            return False
        return self.request(self.selected, need)

    # ------------------------------------------------------------ input
    def keyPressEvent(self, event):
        key, mods = event.key(), event.modifiers()
        if mods & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier):
            return super().keyPressEvent(event)
        order = self.order()
        here = order.index(self.selected) if self.selected in order else -1
        if key in (Qt.Key_Right, Qt.Key_Down):
            self.select(order[(here + 1) % len(order)])
        elif key in (Qt.Key_Left, Qt.Key_Up):
            self.select(order[(here - 1) % len(order)] if here >= 0 else order[-1])
        elif key == Qt.Key_Home:
            self.select(order[0])
        elif key == Qt.Key_End:
            self.select(LEAD)
        elif key in (Qt.Key_Return, Qt.Key_Enter):
            if self.selected != NONE:
                self.editRequested.emit(self.selected)
        elif key == Qt.Key_Space:
            self._space()
        elif Qt.Key_1 <= key <= Qt.Key_6:
            self.waits_for(key - Qt.Key_1)
        elif key in (Qt.Key_Delete, Qt.Key_Backspace):
            if self.edge is not None:
                child, need = self.edge
                self.edge = None
                self._describe()
                self.update()
                self.linkRequested.emit(child, need)
            elif self.selected >= 0 and self.needs[self.selected]:
                self.clearRequested.emit(self.selected)
        elif key == Qt.Key_Escape and (self.link_from is not None or self.edge is not None):
            self.link_from, self.edge = None, None
            self._describe()
            self.update()
        else:
            return super().keyPressEvent(event)
        event.accept()

    def _space(self):
        if self.selected < 0:
            self.notice.emit("Select an assignment to link from.", True)
        elif self.link_from is None:
            self.link_from = self.selected
            self.notice.emit(f"Linking from assignment {self.selected + 1}. Select another assignment "
                             "and press Space. Esc cancels.", False)
        else:
            source, self.link_from = self.link_from, None
            if source != self.selected:
                self.request(source, self.selected)
        self._describe()
        self.update()

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return super().mousePressEvent(event)
        self.setFocus(Qt.MouseFocusReason)
        point = event.position()
        index = self.node_at(point)
        if index != NONE:
            if self.link_from is not None and index >= 0 and index != self.link_from:
                source, self.link_from = self.link_from, None
                self.select(index)
                self.request(source, index)
            else:
                self.link_from = None
                self.select(index)
            self.press = (index, point)
        else:
            self.select(NONE)
            self.edge = self.edge_at(point)
            if self.edge is not None:
                self.edgeSelected.emit(*self.edge)
            self.link_from = None
            self.press = None
        self._describe()
        self.update()

    def mouseMoveEvent(self, event):
        point = event.position()
        if self.press is not None and self.press[0] >= 0 and event.buttons() & Qt.LeftButton:
            if self.drag is None and (point - self.press[1]).manhattanLength() >= W.QApplication.startDragDistance():
                self.drag = (self.press[0], point)
            if self.drag is not None:
                self.drag = (self.drag[0], point)
        index = self.node_at(point)
        if index != NONE:
            hover = ("node", index)
        else:
            edge = None if self.drag else self.edge_at(point)
            hover = ("edge", *edge) if edge else None
        if hover != self.hover:
            self.setToolTip(self.node_tip(index) if index != NONE else self.TIP)
        self.hover = hover
        self.setCursor(Qt.PointingHandCursor if hover else Qt.ArrowCursor)
        self.update()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton:
            return super().mouseReleaseEvent(event)
        if self.drag is not None:
            source = self.drag[0]
            target = self.node_at(event.position())
            self.drag = None
            if target >= 0 and target != source:
                self.request(source, target)
            elif target == LEAD:
                self.notice.emit("Assignments that nothing waits for already pass their patches to the lead.",
                                 False)
        self.press = None
        self.update()

    def mouseDoubleClickEvent(self, event):
        index = self.node_at(event.position())
        if index != NONE:
            self.select(index)
            self.editRequested.emit(index)
        else:
            super().mouseDoubleClickEvent(event)

    def leaveEvent(self, event):
        self.hover = None
        self.update()
        super().leaveEvent(event)

    def focusInEvent(self, event):
        if self.selected == NONE and event.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason):
            self.select(0)
        self.update()
        super().focusInEvent(event)

    def focusOutEvent(self, event):
        self.update()
        super().focusOutEvent(event)

    def contextMenuEvent(self, event):
        if event.reason() == G.QContextMenuEvent.Keyboard and self.selected != NONE:
            index = self.selected
            boxes, lead = self.nodes()
            box = lead if index == LEAD else boxes[index]
            position = self.mapToGlobal(box.bottomLeft().toPoint())
        else:
            index = self.node_at(C.QPointF(event.pos()))
            position = event.globalPos()
        if index == NONE:
            return
        self.select(index)
        self.context_menu(index).exec(position)

    def context_menu(self, index):
        """Menu of edits for one node, also reachable with the Menu key."""
        menu = W.QMenu(self)
        if index == LEAD:
            menu.addAction("Edit lead prompt", lambda: self.editRequested.emit(LEAD))
        else:
            menu.addAction(f"Edit assignment {index + 1}", lambda: self.editRequested.emit(index))
            menu.addSeparator()
            for need in range(index):
                action = menu.addAction(f"Wait for assignment {need + 1}",
                                        lambda n=need: self.request(index, n))
                action.setCheckable(True)
                action.setChecked(need in self.needs[index])
                action.setEnabled(link_state(self.needs, index, need)[2])
            clear = menu.addAction("Start from HEAD", lambda: self.clearRequested.emit(index))
            clear.setEnabled(bool(self.needs[index]))
        return menu
