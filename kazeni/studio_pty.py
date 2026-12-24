"""Qt display and keyboard input for Studio's guest PTY."""
from itertools import groupby

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .terminal_screen import DEFAULT

POLL_MS = 80
INPUT_LIMIT = 16 * 1024
OUTPUT_LIMIT = 32 * 1024
_PALETTE = ("#202b2d", "#e59387", "#92d8bd", "#e6d39a", "#9ebdf4", "#c9a7e6", "#92d3db", "#d7e2de",
            "#819397", "#ffc4bc", "#b8efd8", "#fff1bd", "#c5d9ff", "#e5c4ff", "#b5f6fb", "#f7f2e7")
_CURSOR_KEYS = {Qt.Key_Up: "A", Qt.Key_Down: "B", Qt.Key_Right: "C", Qt.Key_Left: "D",
                Qt.Key_Home: "H", Qt.Key_End: "F"}
_EDIT_KEYS = {Qt.Key_Insert: 2, Qt.Key_Delete: 3, Qt.Key_PageUp: 5, Qt.Key_PageDown: 6,
              Qt.Key_F5: 15, Qt.Key_F6: 17, Qt.Key_F7: 18, Qt.Key_F8: 19, Qt.Key_F9: 20,
              Qt.Key_F10: 21, Qt.Key_F11: 23, Qt.Key_F12: 24}
_KEY_BYTES = {Qt.Key_Return: b"\r", Qt.Key_Enter: b"\r", Qt.Key_Backspace: b"\x7f",
              Qt.Key_Escape: b"\x1b", Qt.Key_Tab: b"\t"}
_CONTROL_PUNCTUATION = {
    Qt.Key_Space: 0, Qt.Key_At: 0, Qt.Key_BracketLeft: 27, Qt.Key_Backslash: 28,
    Qt.Key_BracketRight: 29, Qt.Key_AsciiCircum: 30, Qt.Key_Underscore: 31, Qt.Key_Question: 127,
}


def _key_bytes(event, application):
    key, modifiers = event.key(), event.modifiers()
    if modifiers & Qt.MetaModifier:
        return b""
    ctrl, shift, alt = (bool(modifiers & flag) for flag in (Qt.ControlModifier, Qt.ShiftModifier, Qt.AltModifier))
    if key == Qt.Key_Backtab or (key == Qt.Key_Tab and shift):
        return b"\x1b[Z" if not (ctrl or alt) else b""
    if key == Qt.Key_Tab and ctrl:
        return b""
    modifier = 1 + shift + 2 * alt + 4 * ctrl
    if key in _CURSOR_KEYS:
        suffix = _CURSOR_KEYS[key]
        if modifier != 1:
            return f"\x1b[1;{modifier}{suffix}".encode()
        return (("\x1bO" if application else "\x1b[") + suffix).encode()
    if key in _EDIT_KEYS:
        suffix = f";{modifier}" if modifier != 1 else ""
        return f"\x1b[{_EDIT_KEYS[key]}{suffix}~".encode()
    if Qt.Key_F1 <= key <= Qt.Key_F4:
        suffix = chr(ord("P") + key - Qt.Key_F1)
        return (f"\x1b[1;{modifier}{suffix}" if modifier != 1 else f"\x1bO{suffix}").encode()
    if key in _KEY_BYTES:
        data = _KEY_BYTES[key]
        if key == Qt.Key_Backspace and ctrl:
            data = b"\x08"
    elif ctrl and Qt.Key_A <= key <= Qt.Key_Z:
        data = bytes([key - Qt.Key_A + 1])
    elif ctrl and key in _CONTROL_PUNCTUATION:
        data = bytes([_CONTROL_PUNCTUATION[key]])
    else:
        data = "".join(char for char in event.text() if char.isprintable()).encode("utf-8")
    return (b"\x1b" + data) if alt and data else data


def _color(value, default):
    if value is None:
        return G.QColor(default)
    if isinstance(value, tuple):
        return G.QColor(*value)
    if value < 16:
        return G.QColor(_PALETTE[value])
    if value >= 232:
        level = 8 + (value - 232) * 10
        return G.QColor(level, level, level)
    ramp = (0, 95, 135, 175, 215, 255)
    offset = value - 16
    return G.QColor(ramp[offset // 36], ramp[offset // 6 % 6], ramp[offset % 6])


def _format(style):
    fg, bg = _color(style.fg, "#d7e2de"), _color(style.bg, "#0e1517")
    if style.reverse:
        fg, bg = bg, fg
    fmt = G.QTextCharFormat()
    fmt.setForeground(fg)
    if style.bg is not None or style.reverse:
        fmt.setBackground(bg)
    if style.bold:
        fmt.setFontWeight(G.QFont.Bold)
    fmt.setFontUnderline(style.underline)
    return fmt


class GuestScreen(W.QPlainTextEdit):
    keystrokes = C.Signal(bytes)

    def __init__(self):
        super().__init__(objectName="studioEditor", readOnly=True)
        self.model = None
        self.accept_input = False
        self.setAccessibleName("Interactive guest shell")
        self.setAccessibleDescription("Type in the guest shell. Use Ctrl+Shift+C to copy and Ctrl+Shift+V to paste.")
        self.setLineWrapMode(W.QPlainTextEdit.NoWrap)
        self.setUndoRedoEnabled(False)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        font = G.QFont("DejaVu Sans Mono")
        font.setStyleHint(G.QFont.Monospace)
        font.setPixelSize(13)
        self.setFont(font)
        options = self.document().defaultTextOption()
        options.setTextDirection(Qt.LeftToRight)
        self.document().setDefaultTextOption(options)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)

    def geometry_cells(self):
        metrics = G.QFontMetricsF(self.font())
        margin = 2 * self.document().documentMargin()
        rows = int((self.viewport().height() - margin) // max(1, metrics.lineSpacing()))
        cols = int((self.viewport().width() - margin) // max(1, metrics.horizontalAdvance("M")))
        return max(1, min(120, rows)), max(1, min(240, cols))

    def update_screen(self, model):
        previous = self.model
        self.model = model
        if model is None:
            self.clear()
            self.setExtraSelections([])
            return
        bar = self.verticalScrollBar()
        follow = previous is not model or bar.value() >= bar.maximum() or model.primary is not None
        offset = bar.maximum() - bar.value()
        cursor = G.QTextCursor(self.document())
        cursor.beginEditBlock()
        cursor.select(G.QTextCursor.Document)
        cursor.removeSelectedText()
        history = [] if model.primary is not None else list(model.history)
        position = None
        formats = {DEFAULT: _format(DEFAULT)}
        for index, line in enumerate(history + model.lines):
            if index:
                cursor.insertBlock()
            on_cursor = index == len(history) + model.y
            target = min(model.x, model.cols - 1) if on_cursor else -1
            end = len(line)
            while end and end - 1 > target and line[end - 1] == (" ", DEFAULT):
                end -= 1
            cells = [(col, cell) for col, cell in enumerate(line[:end]) if cell is not None]
            for style, group in groupby(cells, lambda item: item[1][1]):
                if style not in formats:
                    formats[style] = _format(style)
                chars = []
                for col, cell in group:
                    if on_cursor and (col == target or (col == target - 1 and line[target] is None)):
                        prefix = "".join(chars).encode("utf-16-le")
                        position = cursor.position() + len(prefix) // 2, len(cell[0].encode("utf-16-le")) // 2
                    chars.append(cell[0])
                cursor.insertText("".join(chars), formats[style])
        cursor.endEditBlock()
        if position is not None and model.cursor_visible:
            cursor.setPosition(position[0])
            cursor.setPosition(position[0] + position[1], G.QTextCursor.KeepAnchor)
            marker = W.QTextEdit.ExtraSelection()
            marker.cursor = cursor
            marker.format.setForeground(G.QColor("#131a1c"))
            marker.format.setBackground(G.QColor("#92d8bd"))
            self.setExtraSelections([marker])
        else:
            self.setExtraSelections([])
        bar.setValue(bar.maximum() if follow else max(0, bar.maximum() - offset))

    def event(self, event):
        if event.type() in (C.QEvent.ShortcutOverride, C.QEvent.KeyPress):
            key, modifiers = event.key(), event.modifiers()
            clipboard = modifiers == (Qt.ControlModifier | Qt.ShiftModifier) and key in (Qt.Key_C, Qt.Key_V)
            data = _key_bytes(event, self.model.application if self.model else False)
            if clipboard or (self.accept_input and data):
                event.accept()
                if event.type() == C.QEvent.KeyPress:
                    if clipboard and key == Qt.Key_C:
                        self.copy()
                    elif clipboard:
                        self._paste()
                    else:
                        self.keystrokes.emit(data)
                return True
        return super().event(event)

    def _menu(self, point):
        menu = W.QMenu(self)
        copy = menu.addAction("Copy selection", self.copy)
        copy.setEnabled(self.textCursor().hasSelection())
        paste = menu.addAction("Paste into guest", self._paste)
        paste.setEnabled(self.accept_input)
        menu.exec(self.mapToGlobal(point))

    def _paste(self):
        if not self.accept_input:
            return
        text = W.QApplication.clipboard().text()[:INPUT_LIMIT]
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        text = "".join(char for char in text if char.isprintable() or char in "\n\t")
        envelope = (b"\x1b[200~", b"\x1b[201~") if self.model and self.model.bracketed else (b"", b"")
        budget = INPUT_LIMIT - sum(map(len, envelope))
        data = text.encode("utf-8")[:budget].decode("utf-8", errors="ignore").encode("utf-8")
        if data:
            self.keystrokes.emit(envelope[0] + data + envelope[1])
