"""Native review of an exported VM patch: per-file diffs, line notes and copyable feedback.

The reviewer sees each validated file section with old and new line numbers and colour,
and the exact export in a separate tab. Notes stay outside the checkout in Kazeni's private
state directory, tied to the SHA-256 of the reviewed export, and can be copied as plain text
to send back to an agent.
"""
from dataclasses import asdict, dataclass
import hashlib
import json
import os
import re
import secrets
import stat
import unicodedata

from PySide6 import QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .studio_style import ACCENT, MINT, MUTED

_HUNK = re.compile(r"@@ -([0-9]+)(?:,[0-9]+)? \+([0-9]+)(?:,[0-9]+)? @@")
_KINDS = {"added": "A", "modified": "M", "deleted": "D"}
_NOTE_LIMIT = 4000
_MAX_NOTES = 500
GUTTER = 13  # Width of the "old new  " line-number columns in the file view.


def visible(text):
    """Show control and format characters as escapes so nothing is hidden from review."""
    return "".join(char if char in "\n\t" or unicodedata.category(char) not in {"Cc", "Cf", "Zl", "Zp"}
                   else ascii(char)[1:-1] for char in text)


@dataclass(frozen=True)
class Row:
    kind: str  # meta, hunk, context, add or delete
    old: int | None
    new: int | None
    text: str


@dataclass(frozen=True)
class Note:
    path: str
    line: int | None
    side: str | None  # "new", "old" or None for a file note
    quote: str
    text: str

    def location(self):
        if self.line is None:
            return self.path
        return f"{self.path}:{self.line}" + (" (removed line)" if self.side == "old" else "")


def parse_rows(section):
    """Turn one file section of a validated Git patch into display rows."""
    rows, old, new, in_hunk = [], 0, 0, False
    for line in section.decode("utf-8").split("\n")[:-1]:
        match = _HUNK.match(line)
        if match:
            old, new, in_hunk = int(match[1]), int(match[2]), True
            rows.append(Row("hunk", None, None, line))
        elif in_hunk and line[:1] == "+":
            rows.append(Row("add", None, new, line[1:]))
            new += 1
        elif in_hunk and line[:1] == "-":
            rows.append(Row("delete", old, None, line[1:]))
            old += 1
        elif in_hunk and line[:1] == " ":
            rows.append(Row("context", old, new, line[1:]))
            old += 1
            new += 1
        else:
            rows.append(Row("meta", None, None, line))
    return rows


def render_row(row):
    if row.kind in {"meta", "hunk"}:
        return visible(row.text)
    sign = {"add": "+", "delete": "-", "context": " "}[row.kind]
    return f"{row.old or '':>5} {row.new or '':>5}  {sign}{visible(row.text)}"


def feedback_text(review, notes, summary=""):
    """Plain-text review feedback that can be pasted into an agent conversation."""
    export = review.export
    lines = [f"Review of Kazeni session {export.task_id} (commit {export.commit[:12]})"]
    if summary.strip():
        lines += ["", "Overall:", summary.strip()]
    if notes:
        lines += ["", "Notes:"]
        order = {item.path: number for number, item in enumerate(review.files)}
        ordered = sorted(notes, key=lambda n: (order.get(n.path, len(order)), n.line is not None, n.line or 0))
        for number, note in enumerate(ordered, 1):
            lines.append(f"{number}. {note.location()}: {note.text.strip()}")
            if note.quote:
                lines.append(f"   > {note.quote}")
    if len(lines) == 1:
        lines += ["", "No notes."]
    return "\n".join(lines) + "\n"


class NoteStore:
    """Notes for one export, saved privately and discarded if the export changes."""

    def __init__(self, path, patch):
        self.path, self.digest = path, hashlib.sha256(patch).hexdigest()

    def load(self):
        if self.path is None:
            return [], ""
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                        or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 4 << 20):
                    return [], ""
                data = json.loads(stream.read(4 << 20))
            if data.get("patch_sha256") != self.digest:
                return [], ""
            notes = [Note(str(n["path"]), n["line"] if isinstance(n["line"], int) else None,
                          n["side"] if n["side"] in {"new", "old"} else None,
                          str(n["quote"])[:_NOTE_LIMIT], str(n["text"])[:_NOTE_LIMIT])
                     for n in data.get("notes", [])[:_MAX_NOTES]]
            return notes, str(data.get("summary", ""))[:_NOTE_LIMIT * 4]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return [], ""

    def save(self, notes, summary):
        if self.path is None:
            return
        directory = self.path.parent
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not notes and not summary.strip():
            try:
                os.unlink(self.path)
            except FileNotFoundError:
                pass
            return
        data = json.dumps(dict(patch_sha256=self.digest, summary=summary,
                               notes=[asdict(note) for note in notes])).encode()
        temp = directory / f".{self.path.name}.{secrets.token_hex(6)}.tmp"
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
            os.replace(temp, self.path)
        finally:
            temp.unlink(missing_ok=True)


def notes_path(mission, task_id):
    """Private location for review notes of a session, outside the checkout."""
    tasks = mission._owner.tasks
    return tasks.parent / "reviews" / tasks.name / f"{task_id}.json"


class DiffHighlighter(G.QSyntaxHighlighter):
    def __init__(self, document):
        super().__init__(document)
        self.kinds = []

        def fmt(color, background=None, bold=False):
            value = G.QTextCharFormat()
            value.setForeground(G.QColor(color))
            if background:
                value.setBackground(G.QColor(background))
            if bold:
                value.setFontWeight(G.QFont.Bold)
            return value
        self.formats = {"add": fmt("#c7f0dc", "#173a2c"), "delete": fmt("#ffc9c4", "#432124"),
                        "hunk": fmt(ACCENT, bold=True), "meta": fmt(MUTED), "context": None}
        self.gutter = fmt("#6f8384")
        self.marked = fmt("#101719", MINT)

    def highlightBlock(self, text):
        number = self.currentBlock().blockNumber()
        kind = self.kinds[number][0] if number < len(self.kinds) else "meta"
        style = self.formats.get(kind)
        if style is not None:
            self.setFormat(0, len(text), style)
        if kind in {"add", "delete", "context"}:
            self.setFormat(0, min(GUTTER - 2, len(text)), self.gutter)
            if number < len(self.kinds) and self.kinds[number][1]:
                self.setFormat(0, min(GUTTER - 2, len(text)), self.marked)


class ReviewView(W.QWidget):
    """Per-file navigation, a readable diff, the exact patch and review notes."""

    def __init__(self, review, *, store=None, parent=None):
        super().__init__(parent)
        self.review = review
        self.store = store or NoteStore(None, review.export.patch)
        self._notes, summary = self.store.load()
        known = {item.path for item in review.files}
        self._notes = [note for note in self._notes if note.path in known]
        self.rows = [parse_rows(item.section) for item in review.files]
        fixed = G.QFontDatabase.systemFont(G.QFontDatabase.FixedFont)

        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        split = W.QSplitter(Qt.Horizontal)
        left = W.QWidget()
        left_layout = W.QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        added = sum(item.added for item in review.files)
        deleted = sum(item.deleted for item in review.files)
        count = len(review.files)
        self.totals = W.QLabel(f"{count} file{'s' if count != 1 else ''} · +{added} −{deleted}")
        left_layout.addWidget(self.totals)
        self.paths = W.QListWidget()
        self.paths.setAccessibleName("Files to change")
        left_layout.addWidget(self.paths, 1)
        nav = W.QHBoxLayout()
        self.previous_button = W.QPushButton("Previous file")
        self.next_button = W.QPushButton("Next file")
        self.previous_button.setToolTip("Alt+Up")
        self.next_button.setToolTip("Alt+Down")
        for button in (self.previous_button, self.next_button):
            button.setAutoDefault(False)
            nav.addWidget(button)
        left_layout.addLayout(nav)
        split.addWidget(left)

        self.tabs = W.QTabWidget()
        page = W.QWidget()
        page_layout = W.QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        self.file_view = W.QPlainTextEdit(readOnly=True, lineWrapMode=W.QPlainTextEdit.NoWrap)
        self.file_view.setAccessibleName("Selected file diff")
        self.file_view.setFont(fixed)
        self.highlighter = DiffHighlighter(self.file_view.document())
        page_layout.addWidget(self.file_view, 1)
        entry = W.QHBoxLayout()
        self.note_target = W.QLabel()
        self.note_target.setTextFormat(Qt.PlainText)
        self.note_entry = W.QLineEdit(placeholderText="Note on the selected line, then press Enter")
        self.note_entry.setAccessibleName("Review note")
        self.note_entry.setMaxLength(_NOTE_LIMIT)
        self.add_note_button = W.QPushButton("Add note")
        self.add_note_button.setAutoDefault(False)
        entry.addWidget(self.note_target)
        entry.addWidget(self.note_entry, 1)
        entry.addWidget(self.add_note_button)
        page_layout.addLayout(entry)
        self.tabs.addTab(page, "File")
        self.diff = W.QPlainTextEdit(readOnly=True, lineWrapMode=W.QPlainTextEdit.NoWrap)
        self.diff.setAccessibleName("Full exported patch")
        self.diff.setFont(fixed)
        self.diff.setPlainText(visible(review.export.patch.decode("utf-8")))
        self.tabs.addTab(self.diff, "Exact patch")
        split.addWidget(self.tabs)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 3)
        split.setSizes([240, 720])

        lower = W.QWidget()
        lower_layout = W.QGridLayout(lower)
        lower_layout.setContentsMargins(0, 0, 0, 0)
        lower_layout.addWidget(W.QLabel("Notes"), 0, 0)
        lower_layout.addWidget(W.QLabel("Overall feedback"), 0, 1)
        self.notes_list = W.QListWidget()
        self.notes_list.setAccessibleName("Review notes")
        lower_layout.addWidget(self.notes_list, 1, 0)
        self.summary = W.QPlainTextEdit()
        self.summary.setAccessibleName("Overall feedback")
        self.summary.setPlaceholderText("Optional summary for the agent")
        self.summary.setPlainText(summary)
        lower_layout.addWidget(self.summary, 1, 1)
        actions = W.QHBoxLayout()
        self.remove_note_button = W.QPushButton("Remove note")
        self.copy_button = W.QPushButton("Copy feedback")
        self.copy_button.setToolTip("Copy the notes as plain text to send to an agent")
        self.status = W.QLabel()
        for button in (self.remove_note_button, self.copy_button):
            button.setAutoDefault(False)
        actions.addWidget(self.remove_note_button)
        actions.addStretch(1)
        actions.addWidget(self.status)
        actions.addWidget(self.copy_button)
        lower_layout.addLayout(actions, 2, 0, 1, 2)
        vertical = W.QSplitter(Qt.Vertical)
        vertical.addWidget(split)
        vertical.addWidget(lower)
        vertical.setStretchFactor(0, 4)
        vertical.setStretchFactor(1, 1)
        layout.addWidget(vertical)

        self.paths.currentRowChanged.connect(self.show_file)
        self.previous_button.clicked.connect(lambda: self.step(-1))
        self.next_button.clicked.connect(lambda: self.step(1))
        for key, step in (("Alt+Up", -1), ("Alt+Down", 1)):
            G.QShortcut(G.QKeySequence(key), self, lambda s=step: self.step(s))
        self.file_view.cursorPositionChanged.connect(self._update_target)
        self.note_entry.returnPressed.connect(self.add_note)
        self.add_note_button.clicked.connect(self.add_note)
        self.remove_note_button.clicked.connect(self.remove_note)
        self.notes_list.itemActivated.connect(self._jump)
        self.notes_list.currentRowChanged.connect(lambda _: self._update_buttons())
        self.copy_button.clicked.connect(self.copy_feedback)
        self.summary.textChanged.connect(self._save)
        self._refresh_paths()
        self._refresh_notes()
        if review.files:
            self.paths.setCurrentRow(0)
        self._update_buttons()

    # Navigation
    def step(self, delta):
        row = self.paths.currentRow() + delta
        if 0 <= row < self.paths.count():
            self.paths.setCurrentRow(row)

    def show_file(self, index):
        if not 0 <= index < len(self.rows):
            self.file_view.clear()
            return
        self.tabs.setCurrentIndex(0)
        self._render(index)
        first = next((n for n, row in enumerate(self.rows[index]) if row.kind == "hunk"), 0)
        cursor = G.QTextCursor(self.file_view.document().findBlockByNumber(first))
        self.file_view.setTextCursor(cursor)
        self.file_view.centerCursor()
        self._update_buttons()

    def _render(self, index):
        path = self.review.files[index].path
        marked = {(n.side, n.line) for n in self._notes if n.path == path and n.line is not None}
        rows = self.rows[index]
        self.highlighter.kinds = [
            (row.kind, ("new", row.new) in marked or ("old", row.old) in marked) for row in rows]
        position = self.file_view.textCursor().blockNumber()
        self.file_view.setPlainText("\n".join(render_row(row) for row in rows))
        block = self.file_view.document().findBlockByNumber(min(position, len(rows) - 1))
        self.file_view.setTextCursor(G.QTextCursor(block))

    def select_line(self, path, line, side="new"):
        """Move the file view to a line of the new (or old) file."""
        index = next(i for i, item in enumerate(self.review.files) if item.path == path)
        if self.paths.currentRow() != index:
            self.paths.setCurrentRow(index)
        self.tabs.setCurrentIndex(0)
        for number, row in enumerate(self.rows[index]):
            if line is None or (row.new if side == "new" else row.old) == line:
                self.file_view.setTextCursor(G.QTextCursor(self.file_view.document().findBlockByNumber(number)))
                self.file_view.centerCursor()
                return True
        return False

    def current_target(self):
        """The file and line a new note would attach to."""
        index = self.paths.currentRow()
        if not 0 <= index < len(self.rows):
            return None
        rows = self.rows[index]
        number = self.file_view.textCursor().blockNumber()
        row = rows[number] if 0 <= number < len(rows) else None
        path = self.review.files[index].path
        if row is None or row.kind in {"meta", "hunk"}:
            return path, None, None, ""
        side, line = ("old", row.old) if row.kind == "delete" else ("new", row.new)
        return path, line, side, visible(row.text).strip()[:200]

    def _update_target(self):
        target = self.current_target()
        if target is None:
            self.note_target.setText("")
        else:
            path, line, side, _ = target
            self.note_target.setText(Note(path, line, side, "", "").location().rsplit("/", 1)[-1])

    # Notes
    def notes(self):
        return list(self._notes)

    def add_note(self, text=None):
        text = (self.note_entry.text() if text is None or isinstance(text, bool) else text).strip()
        target = self.current_target()
        if not text or target is None or len(self._notes) >= _MAX_NOTES:
            return None
        path, line, side, quote = target
        note = Note(path, line, side, quote, text[:_NOTE_LIMIT])
        self._notes.append(note)
        self.note_entry.clear()
        self._render(self.paths.currentRow())
        self._refresh_notes()
        self._refresh_paths()
        self._save()
        return note

    def remove_note(self):
        row = self.notes_list.currentRow()
        if 0 <= row < len(self._notes):
            del self._notes[row]
            self._render(self.paths.currentRow())
            self._refresh_notes()
            self._refresh_paths()
            self._save()

    def _jump(self, item):
        note = self._notes[self.notes_list.row(item)]
        self.select_line(note.path, note.line, note.side or "new")

    def feedback(self):
        return feedback_text(self.review, self._notes, self.summary.toPlainText())

    def copy_feedback(self):
        G.QGuiApplication.clipboard().setText(self.feedback())
        self.status.setText("Copied to the clipboard")
        return self.feedback()

    def _save(self):
        try:
            self.store.save(self._notes, self.summary.toPlainText())
        except OSError:
            self.status.setText("Notes could not be saved")

    def _refresh_notes(self):
        current = self.notes_list.currentRow()
        self.notes_list.clear()
        for note in self._notes:
            self.notes_list.addItem(f"{visible(note.location())} — {visible(note.text)}")
        self.notes_list.setCurrentRow(min(current, self.notes_list.count() - 1))
        self._update_buttons()

    def _refresh_paths(self):
        current = self.paths.currentRow()
        blocked = self.paths.blockSignals(True)
        self.paths.clear()
        for item in self.review.files:
            count = sum(note.path == item.path for note in self._notes)
            label = f"{_KINDS[item.kind]}  {visible(item.path)}   +{item.added} −{item.deleted}"
            if count:
                label += f"   · {count} note{'s' if count != 1 else ''}"
            entry = W.QListWidgetItem(label)
            entry.setToolTip(f"{item.kind.capitalize()}: {visible(item.path)}")
            self.paths.addItem(entry)
        self.paths.setCurrentRow(current)
        self.paths.blockSignals(blocked)

    def _update_buttons(self):
        row = self.paths.currentRow()
        self.previous_button.setEnabled(row > 0)
        self.next_button.setEnabled(0 <= row < self.paths.count() - 1)
        self.remove_note_button.setEnabled(self.notes_list.currentRow() >= 0)
