"""Two independent owner-local guest desktops in standalone Studio."""
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from .agent_panel import one_line
from .agent_studio_desktop import BG, EDGE, INK, MINT, MUTED, PEACH, SESSION_ID, DesktopPanel
from .command_session import _allowed

STYLE = f"""
QWidget#splitDesktops {{background:{BG}; color:{INK}}}
#splitDesktops QLabel#splitTitle {{font-size:21px; font-weight:750; color:{INK}}}
#splitDesktops QLabel#splitLeft {{font-size:12px; font-weight:750; color:{PEACH}}}
#splitDesktops QLabel#splitRight {{font-size:12px; font-weight:750; color:{MINT}}}
#splitDesktops QLabel#splitHint {{font-size:12px; color:{MUTED}}}
#splitDesktops QComboBox#splitPicker, #splitDesktops QPushButton#splitAction {{
    background:#202b2d; color:{INK}; border:1px solid #38484a; border-radius:6px; padding:5px 8px;
}}
#splitDesktops QComboBox#splitPicker:focus, #splitDesktops QPushButton#splitAction:focus {{
    border-color:{MINT};
}}
#splitDesktops QPushButton#splitAction:hover {{background:#2a383a}}
#splitDesktops QPushButton#splitAction:disabled {{color:{MUTED}; border-color:{EDGE}; background:{BG}}}
#splitDesktops QSplitter#splitDivider::handle {{background:{EDGE}; margin:1px 5px}}
#splitDesktops QSplitter#splitDivider::handle:hover {{background:{MINT}}}
"""


class _ViewOnlyService:
    def __init__(self, service):
        self.service = service
        self.specs = {name: spec for name, spec in service.specs.items()
                      if name in ("preview", "desktop_status")}

    def permitted(self, name):
        return name in self.specs and self.service.permitted(name)

    def call(self, name, arguments):
        if not self.permitted(name):
            raise PermissionError("The right pane is view-only.")
        return self.service.call(name, arguments)


class _PaneDesktop(DesktopPanel):
    def __init__(self, parent, service, *, view_only):
        self.view_only = view_only
        super().__init__(parent, service)

    def confirm_take(self):
        if any(job.name in ("desktop_take", "desktop_release") for job in self.pending):
            self._note("Wait for the previous input lease to finish releasing.", True)
            self.render()
            return
        super().confirm_take()

    def render(self):
        super().render()
        if self.view_only:
            self.take_button.hide()
        if self.view_only or not self.control:
            self.type_entry.hide()
            self.type_button.hide()
            self.key_entry.hide()
            self.key_button.hide()
            for button in self.quick_buttons.values():
                button.hide()
        else:
            self.type_entry.show()
            self.type_button.show()
            self.key_entry.show()
            self.key_button.show()
            for button in self.quick_buttons.values():
                button.show()
        if self.view_only and not self.note_text:
            self.note.hide()


class SplitDesktops(W.QWidget):
    """Choose, watch and resize two local coding guests side by side."""

    open_session = C.Signal(str)

    def __init__(self, parent, service):
        super().__init__(parent, objectName="splitDesktops")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setStyleSheet(STYLE)
        self.service = service
        self.closed = False
        self.eligible = {}
        self.selected = [None, None]
        self.pickers, self.panels, self.chat_buttons = [], [], []

        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(8)
        heading = W.QHBoxLayout()
        heading.addWidget(W.QLabel("Split desktops", objectName="splitTitle"))
        heading.addStretch(1)
        self.swap = W.QPushButton("Swap panes", objectName="splitAction")
        self.swap.setToolTip("Move a guest to the other pane. Watching and input control reset.")
        self.swap.clicked.connect(self._swap)
        heading.addWidget(self.swap)
        layout.addLayout(heading)
        self.hint = W.QLabel(objectName="splitHint", wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self.hint)

        self.splitter = W.QSplitter(Qt.Horizontal, objectName="splitDivider", handleWidth=14)
        self.splitter.setChildrenCollapsible(False)
        layout.addWidget(self.splitter, 1)
        for index, name in enumerate(("Left", "Right")):
            pane = W.QWidget()
            column = W.QVBoxLayout(pane)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(6)
            column.addWidget(W.QLabel(f"{name} pane · {'View only' if index else 'Input available'}",
                                      objectName=f"split{name}"))
            row = W.QHBoxLayout()
            picker = W.QComboBox(objectName="splitPicker")
            picker.setAccessibleName(f"{name} guest session")
            picker.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
            picker.setMinimumContentsLength(12)
            picker.currentIndexChanged.connect(lambda _, side=index: self._choose(side))
            row.addWidget(picker, 1)
            chat = W.QPushButton("Chat", objectName="splitAction")
            chat.setAccessibleName(f"Open conversation for the {name.lower()} guest")
            chat.clicked.connect(lambda _, side=index: self._open(side))
            row.addWidget(chat)
            column.addLayout(row)
            panel = _PaneDesktop(pane, _ViewOnlyService(service) if index else service, view_only=bool(index))
            column.addWidget(panel, 1)
            self.splitter.addWidget(pane)
            self.splitter.setStretchFactor(index, 1)
            self.pickers.append(picker)
            self.chat_buttons.append(chat)
            self.panels.append(panel)
        self._refresh_pickers()

    def set_tasks(self, tasks):
        if self.closed:
            return
        eligible = {}
        for task in tasks:
            key = task.get("id")
            if (task.get("state") == "running" and task.get("mode") == "coding"
                    and isinstance(key, str) and SESSION_ID.fullmatch(key)
                    and _allowed(self.service, "preview", key)):
                title = one_line(task.get("title") or "", 50)
                eligible[key] = f"{title} · {key[:10]}" if title else f"Session {key[:10]}"
        if list(eligible.items()) == list(self.eligible.items()):
            return
        self.eligible = eligible
        for index, key in enumerate(self.selected):
            if key not in eligible:
                self.selected[index] = None
                self.panels[index].set_session(None)
        self._refresh_pickers()

    def _refresh_pickers(self):
        for index, picker in enumerate(self.pickers):
            key = self.selected[index]
            with C.QSignalBlocker(picker):
                picker.clear()
                picker.addItem("Select a guest", None)
                for guest, title in self.eligible.items():
                    if guest != self.selected[1 - index]:
                        picker.addItem(title, guest)
                picker.setCurrentIndex(max(0, picker.findData(key)))
            picker.setEnabled(not self.closed and (bool(key) or picker.count() > 1))
            self.chat_buttons[index].setEnabled(not self.closed and key is not None)
        self.swap.setEnabled(not self.closed and any(self.selected))
        self.hint.setText("Choose a guest in each pane, then press Watch on each desktop."
                          if self.eligible else "Start a local coding guest to watch its desktop here.")

    def _choose(self, index):
        if self.closed:
            return
        key = self.pickers[index].currentData()
        if key == self.selected[1 - index] and key is not None:
            return
        self.selected[index] = key
        self.panels[index].set_session(key)
        self._refresh_pickers()

    def _open(self, index):
        if not self.closed and self.selected[index] is not None:
            self.open_session.emit(self.selected[index])

    def _swap(self):
        if self.closed:
            return
        for panel in self.panels:
            panel.set_session(None)
        self.selected.reverse()
        for panel, key in zip(self.panels, self.selected):
            panel.set_session(key)
        self._refresh_pickers()

    def hideEvent(self, event):
        super().hideEvent(event)
        for panel in self.panels:
            if panel.watching:
                panel.set_watching(False)

    def shutdown(self):
        self.closed = True
        for panel in self.panels:
            panel.shutdown()
        self._refresh_pickers()
