"""Display topology, profile matching, and the arrangement canvas for System Settings."""

import math

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

import user_settings


def mirror_sources(monitors):
    """Hyprland reports the source's numeric ID as a string, or 'none'."""
    names = {str(monitor["id"]): monitor["name"] for monitor in monitors if "id" in monitor}
    return {monitor["name"]: names[str(monitor["mirrorOf"])] for monitor in monitors
            if str(monitor.get("mirrorOf")) in names}


def logical_rect(monitor):
    width, height = monitor["width"], monitor["height"]
    if monitor.get("transform", 0) % 2:
        width, height = height, width
    return QRectF(monitor["x"], monitor["y"], math.floor(width / monitor["scale"] + 0.5),
                  math.floor(height / monitor["scale"] + 0.5))


def snapped_position(rect, others):
    """Join a neighbouring edge and keep a shared segment for pointer travel."""
    positions = []
    for other in others:
        overlap = min(32, rect.width(), rect.height(), other.width(), other.height())
        x = min(max(rect.x(), other.left() + overlap - rect.width()), other.right() - overlap)
        y = min(max(rect.y(), other.top() + overlap - rect.height()), other.bottom() - overlap)
        for left, top in ((other.left() - rect.width(), y), (other.right(), y),
                          (x, other.top() - rect.height()), (x, other.bottom())):
            candidate = QRectF(round(left), round(top), rect.width(), rect.height())
            if not any(candidate.intersected(item).width() > 0.5 and candidate.intersected(item).height() > 0.5
                       for item in others):
                positions.append(candidate.topLeft())
    return min(positions, key=lambda point: (point - rect.topLeft()).manhattanLength(),
               default=None)


def match_profile(entries, monitors, identity):
    """Bind the whole profile one-to-one, allowing unique serialised displays to change ports."""
    matches = {}
    if len(entries) != len(monitors):
        raise ValueError("Connect the displays saved in this profile before applying it.")
    for entry in entries:
        description = user_settings.same_text(entry.get("description"))
        connector = entry.get("connector")
        key = connector or description
        candidates = [m for m in monitors if identity(m)[0] == description] if description else monitors
        exact = next((m for m in candidates if m["name"] == connector), None)
        if exact is None and description and len(candidates) == 1 and candidates[0].get("serial"):
            exact = candidates[0]
        if exact is None or key in matches or any(exact["name"] == monitor["name"] for monitor in matches.values()):
            raise ValueError("Connect the displays saved in this profile before applying it.")
        matches[key] = exact
    return matches


def find_arrangement(arrangements, monitors, identity):
    for entries in arrangements:
        try:
            matches = match_profile(entries, monitors, identity)
        except ValueError:
            continue
        return [(entry, matches[entry["connector"]]) for entry in entries]
    return []


def display_has_preferences(entry):
    return any(key in entry for key in ("mode", "scale", "position", "mirror"))


def topology(monitors):
    """The output instances participating in a trial, independent of list order."""
    return {monitor["name"]: monitor.get("id") for monitor in monitors}


def remember_arrangement(data, entries, monitors, identity):
    arrangements = data.get("display_arrangements", [])
    if not isinstance(arrangements, list):
        arrangements = []
    previous = []
    for arrangement in arrangements:
        if user_settings.check_display_arrangements([arrangement], []) and find_arrangement(
                [arrangement], monitors, identity):
            continue
        previous.append(arrangement)
    data["display_arrangements"] = [entries, *previous][:user_settings.MAX_DISPLAY_ARRANGEMENTS]


class DisplayArrangement(QWidget):
    selected = Signal(str)
    positioned = Signal(str, str)

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(155)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Display arrangement")
        self.setAccessibleDescription("Drag an extended display or use arrow keys to move the selected display.")
        self.rects = {}
        self.mirrors = {}
        self.current = ""
        self.factor = 1.0
        self.origin = QPointF()
        self.drag_origin = None
        self.offset = QPointF()

    def set_displays(self, monitors):
        self.mirrors = mirror_sources(monitors)
        self.rects = {m["name"]: logical_rect(m) for m in monitors if m["name"] not in self.mirrors}
        self.drag_origin = None
        self.offset = QPointF()
        self.update()

    def select(self, name):
        self.current = name
        self.update()

    def move_selected(self, rect):
        others = [rect for name, rect in self.rects.items() if name != self.current]
        position = snapped_position(rect, others)
        if position is None:
            return
        self.rects[self.current].moveTo(position)
        self.positioned.emit(self.current, f"{int(position.x())}x{int(position.y())}")
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#131a1c"))
        bounds = QRectF()
        for rect in self.rects.values():
            bounds = bounds.united(rect)
        if bounds.isEmpty():
            return
        if self.drag_origin is None:
            self.factor = min((self.width() - 32) / bounds.width(), (self.height() - 28) / bounds.height())
            self.origin = QRectF(self.rect()).center() - bounds.center() * self.factor
        selected = self.mirrors.get(self.current, self.current)
        for name, rect in self.rects.items():
            box = QRectF(self.origin + rect.topLeft() * self.factor, rect.size() * self.factor)
            if self.drag_origin is not None and name == self.current:
                box.translate(self.offset)
            box.adjust(1, 1, -1, -1)
            painter.setBrush(QColor("#3a302a" if name == selected else "#243234"))
            painter.setPen(QPen(QColor("#ffb17a" if name == selected else "#516466"), 2))
            painter.drawRoundedRect(box, 6, 6)
            painter.setPen(QColor("#f8f2eb"))
            names = [name, *(sink for sink, source in self.mirrors.items() if source == name)]
            painter.save()
            painter.setClipRect(box)
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, "\n".join(names))
            painter.restore()

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        point = (event.position() - self.origin) / self.factor
        for name, rect in self.rects.items():
            if rect.contains(point):
                self.selected.emit(name)
                self.select(name)
                if len(self.rects) > 1:
                    self.drag_origin = event.position()
                return

    def mouseMoveEvent(self, event):
        if self.drag_origin is not None:
            self.offset = event.position() - self.drag_origin
            self.update()

    def mouseReleaseEvent(self, event):
        if self.drag_origin is None or event.button() != Qt.MouseButton.LeftButton:
            return
        delta = event.position() - self.drag_origin
        self.drag_origin = None
        self.offset = QPointF()
        if delta.manhattanLength() >= 4 and self.current in self.rects:
            self.move_selected(self.rects[self.current].translated(delta / self.factor))
        self.update()

    def keyPressEvent(self, event):
        directions = {Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0),
                      Qt.Key.Key_Up: (0, -1), Qt.Key.Key_Down: (0, 1)}
        direction = directions.get(event.key())
        if direction is None or self.current not in self.rects or len(self.rects) < 2:
            super().keyPressEvent(event)
            return
        rect = self.rects[self.current]
        horizontal, vertical = direction
        others = [item for name, item in self.rects.items() if name != self.current]
        nearest = min(others, key=lambda item: (rect.center() - item.center()).manhattanLength())
        x = nearest.left() - rect.width() if horizontal < 0 else nearest.right() if horizontal > 0 else nearest.left()
        y = nearest.top() - rect.height() if vertical < 0 else nearest.bottom() if vertical > 0 else nearest.top()
        self.move_selected(QRectF(QPointF(x, y), rect.size()))
