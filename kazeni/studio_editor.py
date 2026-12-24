"""Editor widgets and open-file buffers for Kazeni Studio.

Every open file owns a ``Buffer``: its own ``QTextDocument`` (and therefore
its own undo history and modified flag), syntax highlighter, cursor and
scroll position, plus the SHA-256 stamp of the bytes it was read from. One
``CodeEditor`` view shows the active buffer; switching tabs swaps documents
instead of reading the file again, so unsaved edits in other tabs are kept.

``Buffer.compare`` reads the working tree through ``studio_store.Store`` and
reports whether another program changed or removed the file. It never
changes the buffer itself; the dialog decides whether a clean buffer is
reloaded and leaves dirty buffers untouched.
"""
from pathlib import Path

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .agent_panel import tip
from .review import language, safe_text, tokens
from .studio_store import Refused
from .studio_style import EDGE, GUTTER, LINE, MINT, MUTED, icon

MAX_BUFFERS = 12
KEYWORD, STRING, NUMBER, COMMENT = "#ffb17a", "#e6d39a", "#c9a7e6", "#8fa3a2"
DIRTY_MARK = "●"
DISK_NOTES = {"changed": "changed on disk", "deleted": "deleted on disk", "unreadable": "unreadable on disk"}


def _label(text="", name="", wrap=False):
    item = W.QLabel(objectName=name)
    item.setTextFormat(Qt.PlainText)
    item.setText(text)
    item.setWordWrap(wrap)
    return item


def _button(text, slot=None, name="", tip="", *, glyph=""):
    item = W.QPushButton(text, objectName=name)
    item.setCursor(Qt.PointingHandCursor)
    if slot is not None:
        item.clicked.connect(slot)
    if tip:
        item.setToolTip(tip)
        item.setAccessibleDescription(tip)
    if glyph:
        item.setIcon(icon(glyph, "#271d19" if name == "primary" else MUTED))
        item.setIconSize(C.QSize(16, 16))
    return item


class Highlighter(G.QSyntaxHighlighter):
    def __init__(self, document):
        super().__init__(document)
        self.lang = None
        self.formats = {}
        for kind, color, italic in (("keyword", KEYWORD, False), ("str", STRING, False),
                                    ("num", NUMBER, False), ("comment", COMMENT, True)):
            fmt = G.QTextCharFormat()
            fmt.setForeground(G.QColor(color))
            fmt.setFontItalic(italic)
            self.formats[kind] = fmt

    def set_language(self, lang):
        self.lang = lang
        self.rehighlight()

    def highlightBlock(self, text):
        if not self.lang or len(text) > 4000:
            return
        for start, length, kind in tokens(text, self.lang):
            self.setFormat(start, length, self.formats[kind])


class Buffer:
    """One open working-tree file. ``dirty`` follows the document's modified flag."""

    def __init__(self, path, text, stamp, editor, parent=None):
        self.path, self.stamp = path, stamp
        self.disk = ""  # "", "changed", "deleted" or "unreadable"
        self.document = editor.make_document(parent)
        self.highlighter = Highlighter(self.document)
        self.highlighter.lang = language(path)
        self.cursor = None
        self.scroll = (0, 0)
        self.load(text, stamp)

    @property
    def dirty(self):
        return self.document.isModified()

    @property
    def name(self):
        return Path(self.path).name

    def load(self, text, stamp):
        """Replace the text with the disk version, keeping the cursor near where it was."""
        position = self.cursor.position() if self.cursor is not None else 0
        self.document.setPlainText(text)
        self.document.setModified(False)
        self.stamp, self.disk = stamp, ""
        self.place_cursor(position)

    def place_cursor(self, position):
        cursor = G.QTextCursor(self.document)
        cursor.setPosition(max(0, min(position, self.document.characterCount() - 1)))
        self.cursor = cursor

    def compare(self, store):
        """Return (state, text, stamp) for the file on disk; state is a ``DISK_NOTES`` key or ""."""
        try:
            text, stamp = store.read(self.path)
        except FileNotFoundError:
            return "deleted", None, None
        except (OSError, Refused):
            return "unreadable", None, None
        return ("" if stamp == self.stamp else "changed"), text, stamp

    def note(self):
        parts = (["unsaved"] if self.dirty else []) + ([DISK_NOTES[self.disk]] if self.disk else [])
        return "  ·  ".join(parts)

    def close(self):
        self.document.deleteLater()


class LineNumbers(W.QWidget):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor

    def sizeHint(self):
        return C.QSize(self.editor.gutter_width(), 0)

    def paintEvent(self, event):
        self.editor.paint_gutter(event)


class CodeEditor(W.QPlainTextEdit):
    """A single view that shows one ``Buffer`` document at a time."""

    next_buffer = C.Signal(int)

    def __init__(self):
        super().__init__(objectName="studioEditor")
        font = G.QFont("DejaVu Sans Mono")
        font.setStyleHint(G.QFont.Monospace)
        self.setFont(font)
        self.setLineWrapMode(W.QPlainTextEdit.NoWrap)
        self.setAccessibleName("Code editor")
        self.blank = self.make_document(self)
        self.blank_highlighter = Highlighter(self.blank)
        self.setDocument(self.blank)
        self._tab_stop()
        self.highlighter = self.blank_highlighter
        self.buffer = None
        self.gutter = LineNumbers(self)
        self.blockCountChanged.connect(self._margins)
        self.updateRequest.connect(self._scroll_gutter)
        self._margins()

    def _tab_stop(self):
        self.setTabStopDistance(self.fontMetrics().horizontalAdvance(" ") * 4)

    def make_document(self, parent=None):
        document = G.QTextDocument(parent)
        document.setDocumentLayout(W.QPlainTextDocumentLayout(document))
        document.setDefaultFont(self.font())
        document.setDocumentMargin(9)
        option = document.defaultTextOption()
        option.setTabStopDistance(self.fontMetrics().horizontalAdvance(" ") * 4)
        option.setWrapMode(G.QTextOption.NoWrap)
        document.setDefaultTextOption(option)
        document.setModified(False)
        return document

    def remember(self):
        """Store the active buffer's cursor and scroll position before another one is shown."""
        if self.buffer is not None:
            self.buffer.cursor = G.QTextCursor(self.textCursor())
            self.buffer.scroll = (self.horizontalScrollBar().value(), self.verticalScrollBar().value())

    def show_buffer(self, buffer):
        if buffer is self.buffer and self.document() is (buffer.document if buffer else self.blank):
            return
        self.remember()
        self.buffer = buffer
        document = buffer.document if buffer is not None else self.blank
        self.setDocument(document)
        self._tab_stop()
        self.highlighter = buffer.highlighter if buffer is not None else self.blank_highlighter
        self.setReadOnly(buffer is None)
        if buffer is not None:
            if buffer.cursor is None:
                buffer.place_cursor(0)
            self.setTextCursor(buffer.cursor)
            horizontal, vertical = buffer.scroll
            self.horizontalScrollBar().setValue(horizontal)
            self.verticalScrollBar().setValue(vertical)
            self.setAccessibleName(f"Code editor, {buffer.path}")
        else:
            self.setAccessibleName("Code editor")
        self._margins()
        self.mark_current_line()

    def gutter_width(self):
        digits = len(str(max(1, self.blockCount())))
        return 18 + self.fontMetrics().horizontalAdvance("9") * max(3, digits)

    def _margins(self, *_):
        self.setViewportMargins(self.gutter_width(), 0, 0, 0)
        if hasattr(self, "gutter"):
            area = self.contentsRect()
            self.gutter.setGeometry(C.QRect(area.left(), area.top(), self.gutter_width(), area.height()))
            self.gutter.update()

    def _scroll_gutter(self, rect, dy):
        if dy:
            self.gutter.scroll(0, dy)
        else:
            self.gutter.update(0, rect.y(), self.gutter.width(), rect.height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        area = self.contentsRect()
        self.gutter.setGeometry(C.QRect(area.left(), area.top(), self.gutter_width(), area.height()))

    def paint_gutter(self, event):
        painter = G.QPainter(self.gutter)
        painter.fillRect(event.rect(), G.QColor(GUTTER))
        painter.setPen(G.QColor(EDGE))
        painter.drawLine(self.gutter.width() - 1, event.rect().top(),
                         self.gutter.width() - 1, event.rect().bottom())
        if self.isReadOnly():
            return
        block = self.firstVisibleBlock()
        top = round(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
        current = self.textCursor().blockNumber()
        height = self.fontMetrics().height()
        while block.isValid() and top <= event.rect().bottom():
            bottom = top + round(self.blockBoundingRect(block).height())
            if block.isVisible() and bottom >= event.rect().top():
                number = block.blockNumber()
                if number == current:
                    painter.fillRect(0, top, self.gutter.width() - 1, height, G.QColor(LINE))
                painter.setPen(G.QColor(MINT if number == current else "#859999"))
                painter.drawText(0, top, self.gutter.width() - 8, height, Qt.AlignRight, str(number + 1))
            block, top = block.next(), bottom
        painter.end()

    def mark_current_line(self):
        selections = []
        if not self.isReadOnly():
            line = W.QTextEdit.ExtraSelection()
            line.format.setBackground(G.QColor(LINE))
            line.format.setProperty(G.QTextFormat.FullWidthSelection, True)
            line.cursor = self.textCursor()
            line.cursor.clearSelection()
            selections.append(line)
        self.setExtraSelections(selections)
        self.gutter.update()

    def keyPressEvent(self, event):
        # Tab inserts four spaces. Ctrl+Tab and Ctrl+Shift+Tab move between open files;
        # Esc is left for the find bar and the dialog.
        modifiers = event.modifiers() & ~Qt.KeypadModifier
        if event.key() == Qt.Key_Tab and modifiers == Qt.NoModifier:
            self.textCursor().insertText("    ")
            return
        if event.key() in (Qt.Key_Tab, Qt.Key_Backtab) and modifiers & Qt.ControlModifier:
            backward = event.key() == Qt.Key_Backtab or bool(modifiers & Qt.ShiftModifier)
            self.next_buffer.emit(-1 if backward else 1)
            return
        super().keyPressEvent(event)


class FindBar(W.QWidget):
    def __init__(self, editor, report):
        super().__init__()
        self.editor, self.report = editor, report
        layout = W.QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.field = W.QLineEdit(placeholderText="Find in file")
        self.field.setAccessibleName("Find in file")
        self.field.returnPressed.connect(self.next)
        self.case = W.QCheckBox("Match case")
        self.result = _label(name="studioMuted")
        layout.addWidget(self.field, 1)
        layout.addWidget(self.case)
        layout.addWidget(_button("Previous", self.previous, tip="Shift+Enter or Shift+F3"))
        layout.addWidget(_button("Next", self.next, tip="Enter or F3"))
        layout.addWidget(_button("Close", self.close_bar, tip="Esc"))
        layout.addWidget(self.result)
        for keys, slot in (("Shift+Return", self.previous), ("Shift+Enter", self.previous),
                           ("Escape", self.close_bar)):
            G.QShortcut(G.QKeySequence(keys), self.field, slot, context=Qt.WidgetShortcut)
        self.hide()

    def open(self):
        selected = self.editor.textCursor().selectedText()
        if selected and "\u2029" not in selected:
            self.field.setText(selected)
        self.show()
        self.field.setFocus()
        self.field.selectAll()

    def close_bar(self):
        self.hide()
        self.editor.setFocus()

    def find(self, backward=False):
        text = self.field.text()
        if not text:
            self.result.setText("")
            return False
        flags = G.QTextDocument.FindFlag(0)
        if backward:
            flags |= G.QTextDocument.FindBackward
        if self.case.isChecked():
            flags |= G.QTextDocument.FindCaseSensitively
        if self.editor.find(text, flags):
            self.result.setText(f"Line {self.editor.textCursor().blockNumber() + 1}")
            return True
        cursor = self.editor.textCursor()
        cursor.movePosition(G.QTextCursor.End if backward else G.QTextCursor.Start)
        self.editor.setTextCursor(cursor)
        if self.editor.find(text, flags):
            self.result.setText(f"Wrapped · line {self.editor.textCursor().blockNumber() + 1}")
            return True
        self.result.setText("No matches")
        return False

    def next(self):
        return self.find()

    def previous(self):
        return self.find(backward=True)


def tab_titles(buffers):
    """Return {path: title}; files that share a name show their parent folder."""
    names = {}
    for buffer in buffers:
        names.setdefault(buffer.name, []).append(buffer)
    titles = {}
    for name, group in names.items():
        for buffer in group:
            title = safe_text(name)
            if len(group) > 1:
                parent = Path(buffer.path).parent.as_posix()
                title += f" — {safe_text(parent if parent != '.' else '/')}"
            if buffer.dirty:
                title = f"{DIRTY_MARK} {title}"
            if buffer.disk:
                title += " !"
            titles[buffer.path] = title.replace("&", "&&")
    return titles


def tab_tooltip(buffer):
    note = buffer.note()
    return tip(buffer.path + (f" · {note}" if note else ""))
