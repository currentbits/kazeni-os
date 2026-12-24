"""Host Studio's single guest terminal in its full tab or docked under the editor.

Studio owns exactly one ``StudioTerminal``. ``TerminalHost`` containers stand
in its two possible places, and ``TerminalHost.adopt`` reparents that same
widget, so the selected guest, command history, transcript and any running
interactive shell are shared rather than copied. A host that does not hold
the terminal shows a short note instead.
"""
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .studio_editor import _button, _label
from .studio_style import MUTED, icon

DOCK_KEYS = "Ctrl+J"
DOCK_HINT = "Ctrl+J shows or hides · Ctrl+Tab returns to the editor · Ctrl+` opens the full tab"


class TerminalHost(W.QWidget):
    """A place the shared terminal can be shown. Only one host holds it at a time."""

    def __init__(self, note, name=""):
        super().__init__(objectName=name)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.note = _label(note, "studioMuted", wrap=True)
        self.note.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.note, 1)

    def holds(self, widget):
        return widget is not None and widget.parentWidget() is self

    def adopt(self, widget):
        """Move ``widget`` here, keeping keyboard focus inside it when it had focus."""
        if widget is None or self.holds(widget):
            return False
        focus = W.QApplication.focusWidget()
        keep = focus if focus is not None and (focus is widget or widget.isAncestorOf(focus)) else None
        previous = widget.parentWidget()
        self.note.hide()
        self.layout().addWidget(widget, 1)
        widget.show()
        if isinstance(previous, TerminalHost):
            previous.note.show()
        if keep is not None and keep.isVisible():
            keep.setFocus()
        return True


class TerminalDock(W.QFrame):
    """The bottom half of the Files editor split. Emits requests; Studio decides placement."""

    full_tab = C.Signal()
    hide_requested = C.Signal()
    editor_requested = C.Signal()

    def __init__(self):
        super().__init__(objectName="studioTerminalDock")
        self.setAccessibleName("Docked terminal")
        self.setMinimumHeight(120)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(9, 6, 9, 6)
        layout.setSpacing(6)
        header = W.QHBoxLayout()
        header.setSpacing(6)
        glyph = W.QLabel()
        glyph.setPixmap(icon("terminal", MUTED).pixmap(16, 16))
        header.addWidget(glyph)
        header.addWidget(_label("Terminal", "studioExplorerTitle"))
        hint = _label(DOCK_HINT, "studioMuted")
        hint.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Preferred)
        header.addWidget(hint, 1)
        self.full_button = _button("Full tab", self.full_tab.emit, tip="Ctrl+` · open the terminal in its own tab")
        self.full_button.setAutoDefault(False)
        self.hide_button = _button("Hide", self.hide_requested.emit, tip=f"{DOCK_KEYS} · hide the docked terminal")
        self.hide_button.setAutoDefault(False)
        header.addWidget(self.full_button)
        header.addWidget(self.hide_button)
        layout.addLayout(header)
        self.host = TerminalHost("The terminal is open in its own tab. Return to Files to dock it here.",
                                 "studioTerminalDockHost")
        layout.addWidget(self.host, 1)
        # Ctrl+Tab is the one key the interactive shell leaves unclaimed, so it can always leave the dock.
        for keys in ("Ctrl+Tab", "Ctrl+Shift+Tab", "Ctrl+Backtab"):
            G.QShortcut(G.QKeySequence(keys), self, self.editor_requested.emit,
                        context=Qt.WidgetWithChildrenShortcut)
