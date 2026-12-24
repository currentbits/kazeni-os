"""Read-only patch review pane for Kazeni Mission Control.

The patch comes from a guest and is treated as untrusted text. It is parsed,
shown and optionally copied or saved, never applied or executed on the host.
Parsing helpers use only the standard library; the Qt widgets are defined
when PySide6 is importable.
"""
from dataclasses import dataclass, field
from html import escape
import os
import re

MAX_ROWS = 40000          # rendered rows per view; the saved patch is never cut
MAX_LINE = 2000           # characters shown per line

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")


def safe_text(text):
    """Make guest text display-safe: no control or bidi characters, bounded length."""
    text = _CONTROL.sub("\ufffd", text.replace("\t", "    "))
    if len(text) > MAX_LINE:
        text = text[:MAX_LINE] + " … (line truncated)"
    return text


@dataclass
class Row:
    kind: str            # file, hunk, add, del, ctx, note
    text: str
    old: int = None
    new: int = None


@dataclass
class FileDiff:
    old_path: str = ""
    new_path: str = ""
    status: str = "modified"   # modified, added, deleted, renamed, binary
    rows: list = field(default_factory=list)
    additions: int = 0
    deletions: int = 0

    @property
    def path(self):
        return self.new_path if self.status != "deleted" else self.old_path


def _strip_prefix(path):
    path = path.split("\t", 1)[0].strip()
    if path.startswith('"') and path.endswith('"') and len(path) > 1:
        path = path[1:-1]
    if path == "/dev/null":
        return ""
    if path[:2] in ("a/", "b/"):
        path = path[2:]
    return safe_text(path)


def _git_paths(header):
    rest = header[len("diff --git "):]
    half = len(rest) // 2
    if rest[half:half + 3] == " b/" and rest[:2] == "a/":   # same path both sides
        return _strip_prefix(rest[:half]), _strip_prefix(rest[half + 1:])
    parts = rest.split(" b/", 1)
    if len(parts) == 2:
        return _strip_prefix(parts[0]), _strip_prefix("b/" + parts[1])
    return _strip_prefix(rest), _strip_prefix(rest)


def parse_patch(patch):
    """Split a unified or git diff into FileDiff objects with numbered rows."""
    if isinstance(patch, (bytes, bytearray)):
        patch = bytes(patch).decode("utf-8", "replace")
    files, cur = [], None
    old = new = left_old = left_new = 0
    in_hunk = False   # true while the hunk header promises more lines

    def start(old_path="", new_path=""):
        nonlocal cur, in_hunk
        cur = FileDiff(old_path, new_path)
        files.append(cur)
        in_hunk = False

    lines = patch.splitlines()
    for i, raw in enumerate(lines):
        line = raw.rstrip("\r")
        if line.startswith("diff --git "):
            start(*_git_paths(line))
            continue
        if line.startswith("--- ") and not in_hunk \
                and i + 1 < len(lines) and lines[i + 1].startswith("+++ "):
            if cur is None or any(r.kind == "hunk" for r in cur.rows):
                start()
            cur.old_path = _strip_prefix(line[4:])
            if not cur.old_path:
                cur.status = "added"
            continue
        if line.startswith("+++ ") and cur is not None and not in_hunk:
            cur.new_path = _strip_prefix(line[4:])
            if not cur.new_path:
                cur.status = "deleted"
            continue
        if cur is None:
            continue   # preamble such as a commit message
        m = _HUNK.match(line)
        if m:
            old, new = int(m.group(1)), int(m.group(3))
            left_old = int(m.group(2) or 1)
            left_new = int(m.group(4) or 1)
            in_hunk = left_old + left_new > 0
            cur.rows.append(Row("hunk", safe_text(line)))
            continue
        if in_hunk and line[:1] in ("+", "-", " ", ""):
            kind = {"+": "add", "-": "del"}.get(line[:1], "ctx")
            row = Row(kind, safe_text(line or " "))
            if kind != "add":
                row.old, old, left_old = old, old + 1, left_old - 1
            if kind != "del":
                row.new, new, left_new = new, new + 1, left_new - 1
            in_hunk = left_old > 0 or left_new > 0
            cur.additions += kind == "add"
            cur.deletions += kind == "del"
            cur.rows.append(row)
            continue
        if line.startswith("\\"):
            cur.rows.append(Row("note", safe_text(line)))
            continue
        in_hunk = False
        if line.startswith("new file mode"):
            cur.status = "added"
        elif line.startswith("deleted file mode"):
            cur.status = "deleted"
        elif line.startswith("rename from "):
            cur.status, cur.old_path = "renamed", safe_text(line[12:])
        elif line.startswith("rename to "):
            cur.status, cur.new_path = "renamed", safe_text(line[10:])
        elif line.startswith("Binary files ") or line.startswith("GIT binary patch"):
            if cur.status != "binary":
                cur.status = "binary"
                cur.rows.append(Row("note", "Binary file — contents not shown"))
    for f in files:
        f.old_path = f.old_path or f.new_path
        f.new_path = f.new_path or f.old_path
        label = f.path or "(unnamed)"
        if f.status == "renamed" and f.old_path != f.new_path:
            label = f"{f.old_path} → {f.new_path}"
        f.rows.insert(0, Row("file", f"{label}  ·  {f.status}"))
        if len(f.rows) == 1:
            f.rows.append(Row("note", "No content changes"))
    return files


def render_rows(files, limit=MAX_ROWS):
    """Concatenate rows for display, capping very large patches."""
    rows = []
    for f in files:
        for row in f.rows:
            if len(rows) >= limit:
                rows.append(Row("note", f"… view truncated at {limit} lines; "
                                        "save or copy the patch to see everything"))
                return rows
            rows.append(row)
    return rows


# --- light syntax colouring -------------------------------------------------

_KEYWORDS = {
    "py": "and as assert async await break class continue def del elif else except "
          "False finally for from global if import in is lambda None nonlocal not or "
          "pass raise return True try while with yield self",
    "c": "auto break case char const continue default do double else enum extern "
         "float for goto if int long register return short signed sizeof static "
         "struct switch typedef union unsigned void volatile while class public private "
         "protected namespace template typename virtual new delete true false nullptr "
         "fn let mut impl trait pub use mod match loop where func package import var "
         "type interface go defer chan select range map struct",
    "js": "async await break case catch class const continue default delete do else "
          "export extends false finally for from function if import in instanceof let "
          "new null of return static super switch this throw true try typeof undefined "
          "var void while yield interface type enum implements readonly",
    "sh": "if then else elif fi for while until do done case esac function in return "
          "local export set unset echo exit",
}
_LANG = {".py": "py", ".pyi": "py", ".c": "c", ".h": "c", ".cc": "c", ".cpp": "c",
         ".hpp": "c", ".rs": "c", ".go": "c", ".java": "c", ".kt": "c", ".cs": "c",
         ".qml": "js", ".js": "js", ".mjs": "js", ".ts": "js", ".tsx": "js",
         ".jsx": "js", ".sh": "sh", ".bash": "sh", ".zsh": "sh", ".toml": "conf",
         ".yaml": "conf", ".yml": "conf", ".conf": "conf", ".ini": "conf",
         "Makefile": "sh", "PKGBUILD": "sh", "Dockerfile": "sh"}
_COMMENT = {"py": "#", "sh": "#", "conf": "#", "c": "//", "js": "//"}
_TOKEN = re.compile(r"""(?P<str>"(?:[^"\\]|\\.)*"?|'(?:[^'\\]|\\.)*'?|`[^`]*`?)"""
                    r"|(?P<num>\b\d[\w.]*)|(?P<word>[A-Za-z_]\w*)")


def language(path):
    base = os.path.basename(path or "")
    return _LANG.get(base) or _LANG.get(os.path.splitext(base)[1].lower())


def tokens(code, lang):
    """Return (start, length, kind) spans for keyword, string, number, comment."""
    if not lang:
        return []
    words = set(_KEYWORDS.get(lang, "").split())
    marker = _COMMENT.get(lang)
    spans, pos = [], 0
    while pos < len(code):
        if marker and code.startswith(marker, pos):
            spans.append((pos, len(code) - pos, "comment"))
            break
        m = _TOKEN.search(code, pos)
        cpos = code.find(marker, pos) if marker else -1
        if cpos != -1 and (m is None or cpos < m.start()):
            pos = cpos
            continue
        if m is None:
            break
        kind = m.lastgroup
        if kind != "word" or m.group() in words:
            spans.append((m.start(), m.end() - m.start(),
                          "keyword" if kind == "word" else kind))
        pos = m.end()
    return spans


# --- Qt widgets ---------------------------------------------------------------

try:
    from PySide6 import QtCore, QtGui, QtWidgets
except ImportError:      # parsing stays usable on hosts without PySide6
    QtWidgets = None

BASE, SURFACE, DIVIDER = "#11181a", "#182123", "#2b3537"
FG, MUTED, ACCENT, MINT, RED = "#f3efe6", "#95a5a6", "#ffae79", "#93d6b7", "#f28e86"
ADD_BG, DEL_BG, HUNK_BG = "#15292a", "#2c1d1f", "#162022"

if QtWidgets is not None:
    _STYLE = f"""
    #reviewPane {{ background: {BASE}; }}
    #reviewBar {{ background: {SURFACE}; border-bottom: 1px solid {DIVIDER}; }}
    #reviewBar QLabel {{ color: {MUTED}; }}
    #reviewBar QPushButton {{ color: {FG}; background: transparent; border: 1px solid {DIVIDER};
        border-radius: 6px; padding: 4px 10px; }}
    #reviewBar QPushButton:hover {{ border-color: {ACCENT}; color: {ACCENT}; }}
    #reviewBar QPushButton:focus {{ border-color: {ACCENT}; }}
    #reviewBar QPushButton:disabled {{ color: #5d6b6c; border-color: {DIVIDER}; }}
    QListView#reviewFiles {{ background: {SURFACE}; color: {FG}; border: none;
        border-right: 1px solid {DIVIDER}; outline: none; }}
    QPlainTextEdit#reviewDiff {{ background: {BASE}; color: {FG}; border: none;
        selection-background-color: #3d4a4c; selection-color: {FG}; }}
    #reviewEmpty {{ color: {MUTED}; background: {BASE}; }}
    QSplitter::handle {{ background: {DIVIDER}; }}
    QScrollBar {{ background: {BASE}; border: none; width: 10px; height: 10px; }}
    QScrollBar::handle {{ background: {DIVIDER}; border-radius: 4px; min-height: 24px; min-width: 24px; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
    QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}
    """

    def _mono():
        font = QtGui.QFont("DejaVu Sans Mono")
        font.setStyleHint(QtGui.QFont.StyleHint.Monospace)
        font.setPointSizeF(max(9.0, QtGui.QFont().pointSizeF() * 0.95))
        return font

    def _fmt(color, bold=False, italic=False):
        f = QtGui.QTextCharFormat()
        f.setForeground(QtGui.QColor(color))
        if bold:
            f.setFontWeight(QtGui.QFont.Weight.Bold)
        f.setFontItalic(italic)
        return f

    class _Highlighter(QtGui.QSyntaxHighlighter):
        FORMATS = None

        def __init__(self, view):
            super().__init__(view.document())
            self.view = view
            if _Highlighter.FORMATS is None:
                _Highlighter.FORMATS = {
                    "keyword": _fmt(ACCENT), "str": _fmt("#e6d39a"),
                    "num": _fmt("#c9a7e6"), "comment": _fmt(MUTED, italic=True),
                    "add": _fmt(MINT), "del": _fmt(RED), "hunk": _fmt(ACCENT),
                    "file": _fmt(FG, bold=True), "note": _fmt(MUTED, italic=True)}

        def highlightBlock(self, text):
            n = self.currentBlock().blockNumber()
            if n >= len(self.view.rows):
                return
            row, lang = self.view.rows[n], self.view.langs[n]
            f = self.FORMATS
            if row.kind in ("hunk", "file", "note"):
                self.setFormat(0, len(text), f[row.kind])
                return
            if row.kind in ("add", "del"):
                self.setFormat(0, 1, f[row.kind])
            for start, length, kind in tokens(text[1:], lang):
                self.setFormat(start + 1, length, f[kind])

    class _Gutter(QtWidgets.QWidget):
        def __init__(self, view):
            super().__init__(view)
            self.view = view

        def sizeHint(self):
            return QtCore.QSize(self.view.gutter_width(), 0)

        def paintEvent(self, event):
            self.view.paint_gutter(self, event)

    class DiffView(QtWidgets.QPlainTextEdit):
        """Read-only unified diff with old/new line numbers in a gutter."""

        def __init__(self, parent=None):
            super().__init__(parent)
            self.setObjectName("reviewDiff")
            self.setReadOnly(True)
            self.setUndoRedoEnabled(False)
            self.setLineWrapMode(QtWidgets.QPlainTextEdit.LineWrapMode.NoWrap)
            self.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse
                                         | QtCore.Qt.TextInteractionFlag.TextSelectableByKeyboard)
            self.setFont(_mono())
            self.rows, self.langs = [], []
            self.gutter = _Gutter(self)
            self.highlighter = _Highlighter(self)
            self.blockCountChanged.connect(self._margins)
            self.updateRequest.connect(self._scroll_gutter)
            self._margins()

        def set_rows(self, rows, files):
            languages = {id(f.rows[0]): language(f.path) for f in files if f.rows}
            langs, lang = [], None
            for row in rows:
                if row.kind == "file":
                    lang = languages.get(id(row))
                langs.append(lang)
            self.rows, self.langs = rows, langs
            self.setPlainText("\n".join(r.text for r in rows))
            bg = {"add": ADD_BG, "del": DEL_BG, "hunk": HUNK_BG, "file": SURFACE}
            cursor = QtGui.QTextCursor(self.document())
            cursor.beginEditBlock()
            block = self.document().firstBlock()
            for row in rows:
                if row.kind in bg:
                    fmt = QtGui.QTextBlockFormat()
                    fmt.setBackground(QtGui.QColor(bg[row.kind]))
                    if row.kind == "file":
                        fmt.setTopMargin(6)
                    cursor.setPosition(block.position())
                    cursor.setBlockFormat(fmt)
                block = block.next()
            cursor.endEditBlock()
            self.moveCursor(QtGui.QTextCursor.MoveOperation.Start)
            self._margins()

        def gutter_width(self):
            top = max((max(r.old or 0, r.new or 0) for r in self.rows), default=0)
            digits = max(3, len(str(top)))
            return 2 * self.fontMetrics().horizontalAdvance("9" * digits) + 28

        def _margins(self, *_):
            self.setViewportMargins(self.gutter_width(), 0, 0, 0)

        def _scroll_gutter(self, rect, dy):
            if dy:
                self.gutter.scroll(0, dy)
            else:
                self.gutter.update(0, rect.y(), self.gutter.width(), rect.height())

        def resizeEvent(self, event):
            super().resizeEvent(event)
            r = self.contentsRect()
            self.gutter.setGeometry(r.left(), r.top(), self.gutter_width(), r.height())

        def paint_gutter(self, widget, event):
            p = QtGui.QPainter(widget)
            p.fillRect(event.rect(), QtGui.QColor(BASE))
            w = widget.width()
            p.setPen(QtGui.QColor(DIVIDER))
            p.drawLine(w - 1, event.rect().top(), w - 1, event.rect().bottom())
            col = (w - 14) // 2
            block = self.firstVisibleBlock()
            top = round(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
            colors = {"add": QtGui.QColor(MINT), "del": QtGui.QColor(RED)}
            muted = QtGui.QColor(MUTED)
            while block.isValid() and top <= event.rect().bottom():
                height = round(self.blockBoundingRect(block).height())
                n = block.blockNumber()
                if n < len(self.rows):
                    row = self.rows[n]
                    if row.kind in colors:
                        tint = QtGui.QColor(ADD_BG if row.kind == "add" else DEL_BG)
                        p.fillRect(0, top, w - 1, height, tint)
                    elif row.kind in ("hunk", "file"):
                        p.fillRect(0, top, w - 1, height,
                                   QtGui.QColor(HUNK_BG if row.kind == "hunk" else SURFACE))
                    p.setPen(colors.get(row.kind, muted))
                    align = QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignBottom
                    fh = self.fontMetrics().height()
                    for x, num in ((4, row.old), (col + 8, row.new)):
                        if num is not None:
                            p.drawText(x, top + height - fh, col, fh, align, str(num))
                block = block.next()
                top += height
            p.end()

    class _FileDelegate(QtWidgets.QStyledItemDelegate):
        def paint(self, painter, option, index):
            f = index.data(QtCore.Qt.ItemDataRole.UserRole)
            painter.save()
            rect = option.rect.adjusted(10, 0, -10, 0)
            selected = option.state & QtWidgets.QStyle.StateFlag.State_Selected
            if selected or option.state & QtWidgets.QStyle.StateFlag.State_MouseOver:
                painter.fillRect(option.rect, QtGui.QColor("#223033" if selected else "#1d2729"))
            if selected:
                painter.fillRect(option.rect.left(), option.rect.top(), 3,
                                 option.rect.height(), QtGui.QColor(ACCENT))
            fm = option.fontMetrics
            half = rect.height() // 2
            line1 = QtCore.QRect(rect.left(), rect.top() + 3, rect.width(), half - 3)
            line2 = QtCore.QRect(rect.left(), rect.top() + half, rect.width(), half - 3)
            Align = QtCore.Qt.AlignmentFlag
            if f is None:
                painter.setPen(QtGui.QColor(FG))
                painter.drawText(rect, Align.AlignVCenter, index.data())
                painter.restore()
                return
            counts = []
            if f.status == "binary":
                counts = [("binary", MUTED)]
            elif f.additions or f.deletions:
                counts = [(f"+{f.additions}", MINT), (f"\u2212{f.deletions}", RED)]
            right = rect.right()
            for text, color in reversed(counts):
                width = fm.horizontalAdvance(text)
                painter.setPen(QtGui.QColor(color))
                painter.drawText(QtCore.QRect(right - width, line2.top(), width, line2.height()),
                                 Align.AlignTop, text)
                right -= width + 6
            name = os.path.basename(f.path) or f.path or "(unnamed)"
            painter.setPen(QtGui.QColor(FG))
            painter.drawText(line1, Align.AlignBottom,
                             fm.elidedText(name, QtCore.Qt.TextElideMode.ElideMiddle, line1.width()))
            sub = os.path.dirname(f.path)
            if f.status in ("added", "deleted", "renamed"):
                sub = f"{f.status} · {sub}" if sub else f.status
            room = max(0, right - rect.left() - 6)
            painter.setPen(QtGui.QColor(MUTED))
            painter.drawText(QtCore.QRect(line2.left(), line2.top(), room, line2.height()),
                             Align.AlignTop,
                             fm.elidedText(sub, QtCore.Qt.TextElideMode.ElideMiddle, room))
            painter.restore()

        def sizeHint(self, option, index):
            return QtCore.QSize(120, option.fontMetrics.height() * 2 + 10)

    class ReviewPane(QtWidgets.QWidget):
        """Patch review: file list, coloured diff, copy and save. Never applies."""

        def __init__(self, parent=None):
            super().__init__(parent)
            self.setObjectName("reviewPane")
            self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
            self.setStyleSheet(_STYLE)
            self.setMinimumSize(320, 200)
            self.patch, self.files = b"", []
            self.patch_name = "kazeni.patch"

            bar = QtWidgets.QWidget(objectName="reviewBar")
            bar.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
            self.summary = QtWidgets.QLabel()
            self.summary.setTextFormat(QtCore.Qt.TextFormat.PlainText)
            self.summary.setMinimumWidth(40)
            self.copy_button = QtWidgets.QPushButton("Copy patch")
            self.save_button = QtWidgets.QPushButton("Save patch…")
            self.copy_button.setToolTip("Copy the raw patch text to the clipboard")
            self.save_button.setToolTip("Write the raw patch to a file. It is not applied.")
            self.copy_button.clicked.connect(self.copy_patch)
            self.save_button.clicked.connect(self.save_patch)
            row = QtWidgets.QHBoxLayout(bar)
            row.setContentsMargins(12, 6, 8, 6)
            row.setSpacing(6)
            row.addWidget(self.summary, 1)
            row.addWidget(self.copy_button)
            row.addWidget(self.save_button)

            self.file_list = QtWidgets.QListWidget(objectName="reviewFiles")
            self.file_list.setItemDelegate(_FileDelegate(self.file_list))
            self.file_list.setMouseTracking(True)
            self.file_list.setMinimumWidth(130)
            self.file_list.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.file_list.currentRowChanged.connect(self._show_file)
            self.diff = DiffView()
            self.split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
            self.split.setHandleWidth(1)
            self.split.setChildrenCollapsible(False)
            self.split.addWidget(self.file_list)
            self.split.addWidget(self.diff)
            self.split.setStretchFactor(1, 1)
            self.split.setSizes([170, 500])

            self.empty = QtWidgets.QLabel(objectName="reviewEmpty")
            self.empty.setTextFormat(QtCore.Qt.TextFormat.PlainText)
            self.empty.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            self.empty.setWordWrap(True)
            self.stack = QtWidgets.QStackedWidget()
            self.stack.addWidget(self.empty)
            self.stack.addWidget(self.split)

            layout = QtWidgets.QVBoxLayout(self)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(0)
            layout.addWidget(bar)
            layout.addWidget(self.stack, 1)
            QtWidgets.QWidget.setTabOrder(self.file_list, self.diff)
            QtWidgets.QWidget.setTabOrder(self.diff, self.copy_button)
            QtWidgets.QWidget.setTabOrder(self.copy_button, self.save_button)
            self.set_patch(b"")

        def set_patch(self, patch: bytes, placeholder: str = "No changes yet"):
            """Show a new patch. Bytes are kept verbatim for copy and save."""
            self.patch = bytes(patch or b"")
            self.files = parse_patch(self.patch) if self.patch.strip() else []
            has_patch = bool(self.patch.strip())
            self.copy_button.setEnabled(has_patch)
            self.save_button.setEnabled(has_patch)
            self.file_list.blockSignals(True)
            self.file_list.clear()
            if not self.files:
                self.diff.set_rows([], [])
                self.empty.setText(safe_text(placeholder) if not has_patch else
                                   "This patch has no recognisable file changes.\n"
                                   "Copy or save it to inspect the raw text.")
                self.summary.setText("" if not has_patch else "Unrecognised patch")
                self.stack.setCurrentWidget(self.empty)
                self.file_list.blockSignals(False)
                return
            adds = sum(f.additions for f in self.files)
            dels = sum(f.deletions for f in self.files)
            count = len(self.files)
            self.summary.setText(f"{count} file{'s' * (count != 1)} changed  ·  +{adds}  −{dels}")
            if count > 1:
                item = QtWidgets.QListWidgetItem(f"All files ({count})")
                self.file_list.addItem(item)
            for f in self.files:
                item = QtWidgets.QListWidgetItem(f.path)
                item.setData(QtCore.Qt.ItemDataRole.UserRole, f)
                item.setToolTip(f"{escape(f.path)}\n{f.status}  +{f.additions} −{f.deletions}")
                self.file_list.addItem(item)
            self.file_list.blockSignals(False)
            self.stack.setCurrentWidget(self.split)
            self.file_list.setCurrentRow(0)

        def _show_file(self, index):
            if index < 0:
                return
            item = self.file_list.item(index)
            f = item.data(QtCore.Qt.ItemDataRole.UserRole) if item else None
            shown = [f] if f is not None else self.files
            self.diff.set_rows(render_rows(shown), shown)

        def patch_text(self):
            return self.patch.decode("utf-8", "replace")

        def copy_patch(self):
            if not self.patch.strip():
                return
            data = QtCore.QMimeData()
            data.setText(self.patch_text())
            data.setData("text/x-patch", QtCore.QByteArray(self.patch))
            QtGui.QGuiApplication.clipboard().setMimeData(data)
            self._flash(self.copy_button, "Copied")

        def save_patch(self):
            if not self.patch.strip():
                return
            path, _ = QtWidgets.QFileDialog.getSaveFileName(
                self, "Save patch", os.path.join(os.path.expanduser("~"), self.patch_name),
                "Patch files (*.patch *.diff);;All files (*)")
            if not path:
                return
            try:
                with open(path, "wb") as out:
                    out.write(self.patch)
            except OSError as exc:
                self.summary.setText(safe_text(f"Could not save: {exc.strerror or exc}"))
                return
            self._flash(self.save_button, "Saved")

        def _flash(self, button, text):
            original = "Copy patch" if button is self.copy_button else "Save patch…"
            button.setText(text)
            QtCore.QTimer.singleShot(1400, button, lambda: button.setText(original))
else:
    class ReviewPane:   # pragma: no cover - only reached without PySide6
        def __init__(self, *args, **kwargs):
            raise ImportError("ReviewPane needs PySide6 (PySide6-Essentials)")
