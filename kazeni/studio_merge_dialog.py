"""Owner review of a three-way merge between an agent export and the advanced primary checkout.

Public entry point for Studio:
    review_merge(parent, mission, task_id)   Resolve conflicts, review the exact final diff and
                                             write working files. True only after a successful apply.
"""
from PySide6 import QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .studio_merge import MergeError, apply_merge, choose, file_diff, final_changes, final_diff, prepare_merge
from .studio_review import visible
from .studio_style import ACCENT, MINT, MUTED

_STATUS = {"incoming": "Agent change", "merged": "Merged automatically", "present": "Already in HEAD"}
_ABOUT = {
    "incoming": "HEAD has not changed this file since the session started. The agent's version is used.",
    "merged": "HEAD and the agent changed separate parts of this file. Both changes are kept.",
    "present": "HEAD already has the agent's version of this file. It stays as it is.",
}
_CHOICE_TEXT = {"current": "Using current (HEAD)", "incoming": "Using incoming (agent)",
                "both": "Using both: current, then incoming", "edited": "Edited by you"}


def _selectable(text=""):
    label = W.QLabel(text, textFormat=Qt.PlainText, wordWrap=True)
    label.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
    return label


def _editable(*texts):
    """Editing is offered only when the editor shows exactly the characters it will save."""
    return all(text is None or visible(text) == text for text in texts)


def _mono(view):
    font = G.QFontDatabase.systemFont(G.QFontDatabase.FixedFont)
    view.setFont(font)
    view.setLineWrapMode(W.QPlainTextEdit.NoWrap)
    return view


def _pane(title, name):
    box = W.QWidget()
    layout = W.QVBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    label = W.QLabel(title)
    label.setStyleSheet("font-weight:700")
    view = _mono(W.QPlainTextEdit(readOnly=True))
    view.setAccessibleName(name)
    label.setBuddy(view)
    layout.addWidget(label)
    layout.addWidget(view, 1)
    return box, view


class DiffHighlighter(G.QSyntaxHighlighter):
    def highlightBlock(self, text):
        if text.startswith(("diff --git", "new file mode", "deleted file mode", "--- ", "+++ ")):
            fmt = G.QTextCharFormat()
            fmt.setFontWeight(G.QFont.Bold)
        elif text.startswith("@@"):
            fmt = G.QTextCharFormat()
            fmt.setForeground(G.QColor(ACCENT))
        elif text.startswith("+"):
            fmt = G.QTextCharFormat()
            fmt.setForeground(G.QColor(MINT))
        elif text.startswith("-"):
            fmt = G.QTextCharFormat()
            fmt.setForeground(G.QColor("#ff8f8f"))
        elif text.startswith("\\"):
            fmt = G.QTextCharFormat()
            fmt.setForeground(G.QColor(MUTED))
        else:
            return
        self.setFormat(0, len(text), fmt)


class MergeDialog(W.QDialog):
    """Resolve each conflict, then confirm the exact final diff.

    apply, if given, is called with the resolutions when the owner confirms. The dialog stays open
    with the error shown if it raises, so the owner can fix the checkout and try again or cancel.
    """

    def __init__(self, parent, plan, *, apply=None):
        super().__init__(parent)
        self.plan, self._apply = plan, apply
        self.resolved = {}
        self.conflicts = plan.conflicts
        self.current_conflict = None
        self._loading = False
        export = plan.export
        self.setWindowTitle("Merge agent patch")
        self.resize(1180, 820)
        layout = W.QVBoxLayout(self)
        where = f"on {plan.branch}" if plan.branch else "detached"
        lines = [visible(str(export.repo)),
                 f"Session base  {export.commit}",
                 f"Current HEAD  {plan.head} ({visible(where)})",
                 f"Session {export.task_id}"]
        layout.addWidget(_selectable("\n".join(lines)))
        intro = ("Studio combined the agent's changes, made on the session base, with the commits in your "
                 "checkout since then. Resolve each conflict, then review the exact final diff. Only working "
                 "files change. HEAD, the index and commits stay as they are.")
        if not plan.contains_base:
            intro += " HEAD does not contain the session base, so the merge also compares against a different history."
        layout.addWidget(W.QLabel(intro, wordWrap=True))

        self.pages = W.QStackedWidget()
        layout.addWidget(self.pages, 1)
        self.pages.addWidget(self._resolve_page())
        self.pages.addWidget(self._final_page())

        footer = W.QHBoxLayout()
        self.progress = W.QLabel(textFormat=Qt.PlainText)
        self.progress.setAccessibleName("Merge progress")
        footer.addWidget(self.progress, 1)
        self.cancel_button = W.QPushButton("Cancel")
        self.back_button = W.QPushButton("Back to conflicts")
        self.review_button = W.QPushButton("Review final diff…")
        self.apply_button = W.QPushButton("Apply to working tree")
        self.apply_button.setObjectName("primary")
        for button in (self.back_button, self.review_button, self.apply_button):
            button.setAutoDefault(False)
            footer.addWidget(button)
        footer.addWidget(self.cancel_button)
        layout.addLayout(footer)
        self.cancel_button.setDefault(True)
        self.cancel_button.clicked.connect(self.reject)
        self.back_button.clicked.connect(lambda: self.show_page(0))
        self.review_button.clicked.connect(lambda: self.show_page(1))
        self.apply_button.clicked.connect(self.confirm)

        G.QShortcut(G.QKeySequence("Alt+Down"), self, lambda: self.step_conflict(1))
        G.QShortcut(G.QKeySequence("Alt+Up"), self, lambda: self.step_conflict(-1))
        self._fill_files()
        self.show_page(0)
        self.cancel_button.setFocus()

    # Layout ---------------------------------------------------------------------------------

    def _resolve_page(self):
        page = W.QSplitter(Qt.Horizontal)
        self.files = W.QTreeWidget()
        self.files.setAccessibleName("Files in the merge")
        self.files.setHeaderLabels(["File", "Status"])
        self.files.setRootIsDecorated(False)
        self.files.setHeaderHidden(True)
        self.files.setTextElideMode(Qt.ElideMiddle)
        self.files.currentItemChanged.connect(lambda *_: self._show_file())
        page.addWidget(self.files)

        right = W.QWidget()
        column = W.QVBoxLayout(right)
        column.setContentsMargins(6, 0, 0, 0)
        self.file_title = _selectable()
        self.file_title.setStyleSheet("font-weight:700")
        column.addWidget(self.file_title)
        self.detail = W.QStackedWidget()
        column.addWidget(self.detail, 1)

        info = W.QWidget()
        info_layout = W.QVBoxLayout(info)
        info_layout.setContentsMargins(0, 0, 0, 0)
        self.file_about = W.QLabel(wordWrap=True, textFormat=Qt.PlainText)
        info_layout.addWidget(self.file_about)
        self.file_diff = _mono(W.QPlainTextEdit(readOnly=True))
        self.file_diff.setAccessibleName("Changes to this file")
        DiffHighlighter(self.file_diff.document())
        info_layout.addWidget(self.file_diff, 1)
        self.detail.addWidget(info)

        merge = W.QWidget()
        grid = W.QVBoxLayout(merge)
        grid.setContentsMargins(0, 0, 0, 0)
        nav = W.QHBoxLayout()
        self.conflict_label = W.QLabel(textFormat=Qt.PlainText)
        self.conflict_label.setStyleSheet("font-weight:700")
        nav.addWidget(self.conflict_label, 1)
        self.base_toggle = W.QPushButton("Show base")
        self.base_toggle.setCheckable(True)
        self.prev_button = W.QPushButton("Previous conflict")
        self.next_button = W.QPushButton("Next conflict")
        self.prev_button.setToolTip("Alt+Up")
        self.next_button.setToolTip("Alt+Down")
        for button in (self.base_toggle, self.prev_button, self.next_button):
            button.setAutoDefault(False)
            nav.addWidget(button)
        grid.addLayout(nav)
        self.prev_button.clicked.connect(lambda: self.step_conflict(-1))
        self.next_button.clicked.connect(lambda: self.step_conflict(1))

        sides = W.QSplitter(Qt.Horizontal)
        current_box, self.current_view = _pane("Current (HEAD)", "Current HEAD text")
        base_box, self.base_view = _pane("Session base", "Session base text")
        incoming_box, self.incoming_view = _pane("Incoming (agent)", "Incoming agent text")
        for box in (current_box, base_box, incoming_box):
            sides.addWidget(box)
        self.base_box = base_box
        base_box.setVisible(False)
        self.sides = sides
        self.base_toggle.toggled.connect(self._toggle_base)

        lower = W.QWidget()
        lower_layout = W.QVBoxLayout(lower)
        lower_layout.setContentsMargins(0, 0, 0, 0)
        choices = W.QHBoxLayout()
        self.use_current = W.QPushButton("Use current")
        self.use_incoming = W.QPushButton("Use incoming")
        self.use_both = W.QPushButton("Use both")
        self.use_both.setToolTip("Current text followed by incoming text")
        for button, choice in ((self.use_current, "current"), (self.use_incoming, "incoming"),
                               (self.use_both, "both")):
            button.setAutoDefault(False)
            button.clicked.connect(lambda _=False, c=choice: self.pick(c))
            choices.addWidget(button)
        self.choice_label = W.QLabel(textFormat=Qt.PlainText)
        choices.addWidget(self.choice_label, 1)
        lower_layout.addLayout(choices)
        label = W.QLabel("Resolution")
        label.setStyleSheet("font-weight:700")
        lower_layout.addWidget(label)
        self.editor = _mono(W.QPlainTextEdit())
        self.editor.setAccessibleName("Resolution text")
        self.editor.setTabChangesFocus(True)
        label.setBuddy(self.editor)
        self.editor.textChanged.connect(self._edited)
        lower_layout.addWidget(self.editor, 1)
        self.editor_note = W.QLabel(wordWrap=True, textFormat=Qt.PlainText)
        self.editor_note.setStyleSheet(f"color:{MUTED}")
        lower_layout.addWidget(self.editor_note)

        vertical = W.QSplitter(Qt.Vertical)
        vertical.addWidget(sides)
        vertical.addWidget(lower)
        grid.addWidget(vertical, 1)
        self.detail.addWidget(merge)

        page.addWidget(right)
        page.setStretchFactor(1, 1)
        page.setSizes([280, 900])
        return page

    def _final_page(self):
        page = W.QWidget()
        layout = W.QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        self.final_summary = _selectable()
        layout.addWidget(self.final_summary)
        self.diff = _mono(W.QPlainTextEdit(readOnly=True))
        self.diff.setAccessibleName("Exact final diff")
        DiffHighlighter(self.diff.document())
        layout.addWidget(self.diff, 1)
        return page

    def _toggle_base(self, shown):
        self.base_box.setVisible(shown)
        self.base_toggle.setText("Hide base" if shown else "Show base")
        if shown:
            width = max(sum(self.sides.sizes()), 3)
            self.sides.setSizes([width // 3] * 3)

    # State ----------------------------------------------------------------------------------

    def resolutions(self):
        return dict(self.resolved)

    def remaining(self):
        return sum(conflict.key not in self.resolved for conflict in self.conflicts)

    def _fill_files(self):
        self.files.clear()
        for item in self.plan.files:
            self.files.addTopLevelItem(W.QTreeWidgetItem([visible(item.path), ""]))
        self._refresh_statuses()
        first = next((n for n, item in enumerate(self.plan.files) if item.conflicts), 0)
        if self.plan.files:
            self.files.setCurrentItem(self.files.topLevelItem(first))
        self.files.resizeColumnToContents(0)

    def _refresh_statuses(self):
        for number, item in enumerate(self.plan.files):
            row = self.files.topLevelItem(number)
            if item.conflicts:
                left = sum(c.key not in self.resolved for c in item.conflicts)
                total = len(item.conflicts)
                text = ("Resolved" if not left else f"{left} conflict left" if total == 1 else
                        f"{left} of {total} conflicts left")
                row.setForeground(1, G.QBrush(G.QColor(ACCENT if left else MINT)))
            else:
                text = _STATUS[item.status]
            row.setText(1, text)
        left = self.remaining()
        self.review_button.setEnabled(left == 0)
        if self.pages.currentIndex() == 0:
            self.progress.setText(f"{left} conflict{'s' if left != 1 else ''} left to resolve" if left else
                                  "All conflicts resolved. Review the final diff before applying.")

    def current_file(self):
        row = self.files.indexOfTopLevelItem(self.files.currentItem()) if self.files.currentItem() else -1
        return self.plan.files[row] if 0 <= row < len(self.plan.files) else None

    def _show_file(self, conflict=None):
        item = self.current_file()
        if item is None:
            return
        self.file_title.setText(visible(item.path))
        if not item.conflicts:
            self.current_conflict = None
            self.file_about.setText(_ABOUT[item.status])
            self.file_diff.setPlainText(visible(file_diff(item)) or "No changes.")
            self.detail.setCurrentIndex(0)
            return
        self.detail.setCurrentIndex(1)
        if conflict is None or conflict.path != item.path:
            conflict = next((c for c in item.conflicts if c.key not in self.resolved), item.conflicts[0])
        self.show_conflict(conflict)

    def show_conflict(self, conflict):
        self.current_conflict = conflict
        item = self.current_file()
        if item is None or item.path != conflict.path:
            number = next(n for n, f in enumerate(self.plan.files) if f.path == conflict.path)
            self.files.blockSignals(True)
            self.files.setCurrentItem(self.files.topLevelItem(number))
            self.files.blockSignals(False)
            item = self.plan.files[number]
            self.file_title.setText(visible(item.path))
            self.detail.setCurrentIndex(1)
        overall = self.conflicts.index(conflict) + 1
        if conflict.whole_file:
            where = ("HEAD deleted this file and the agent changed it" if conflict.current is None else
                     "The agent deleted this file and HEAD changed it")
        else:
            where = f"HEAD line {conflict.line}"
        self.conflict_label.setText(f"Conflict {conflict.number} of {len(item.conflicts)} in this file · "
                                    f"{overall} of {len(self.conflicts)} overall · {where}")
        self.current_view.setPlainText("(deleted)" if conflict.current is None else visible(conflict.current))
        self.incoming_view.setPlainText("(deleted)" if conflict.incoming is None else visible(conflict.incoming))
        self.base_view.setPlainText("(no base: added on both sides)" if conflict.base is None else visible(conflict.base))
        self.prev_button.setEnabled(overall > 1)
        self.next_button.setEnabled(overall < len(self.conflicts))
        self.use_current.setText("Keep deleted" if conflict.current is None else "Use current")
        self.use_incoming.setText("Delete file" if conflict.incoming is None else "Use incoming")
        self.use_both.setEnabled(conflict.current is not None and conflict.incoming is not None)
        self._load_editor()

    def _load_editor(self):
        conflict = self.current_conflict
        resolution = self.resolved.get(conflict.key)
        editable = _editable(conflict.current, conflict.incoming)
        self._loading = True
        try:
            if resolution is None:
                self.editor.setPlainText("")
                self.editor.setPlaceholderText("Choose current, incoming or both, then edit the text if needed.")
            elif resolution.text is None:
                self.editor.setPlainText("")
                self.editor.setPlaceholderText("The file will be deleted.")
            else:
                self.editor.setPlainText(resolution.text if editable else visible(resolution.text))
                self.editor.setPlaceholderText("Empty: the conflicting lines are removed.")
        finally:
            self._loading = False
        self.editor.setReadOnly(not editable or (resolution is not None and resolution.text is None))
        if not editable:
            self.editor_note.setText("This conflict contains control or format characters, shown as escapes. "
                                     "Choose a side; editing is unavailable so the exact text is kept.")
        elif resolution is not None and resolution.text is None:
            self.editor_note.setText("Choose the side that keeps the file to edit its text.")
        else:
            self.editor_note.setText("Your edits replace only the conflicting lines. Lines around them stay as merged."
                                     if not conflict.whole_file else "Your edits become the whole file.")
        self.choice_label.setText(_CHOICE_TEXT[resolution.choice] if resolution else "Not resolved")
        self.choice_label.setStyleSheet(f"color:{MINT if resolution else ACCENT}")

    def pick(self, choice):
        conflict = self.current_conflict
        if conflict is None:
            return
        try:
            self.resolved[conflict.key] = choose(conflict, choice)
        except MergeError:
            return
        self._load_editor()
        self._refresh_statuses()

    def _edited(self):
        conflict = self.current_conflict
        if self._loading or conflict is None or self.editor.isReadOnly():
            return
        self.resolved[conflict.key] = choose(conflict, "edited", self.editor.toPlainText())
        self.choice_label.setText(_CHOICE_TEXT["edited"])
        self.choice_label.setStyleSheet(f"color:{MINT}")
        self._refresh_statuses()

    def step_conflict(self, offset):
        if self.pages.currentIndex() != 0 or not self.conflicts:
            return
        if self.current_conflict is None:
            order = {item.path: number for number, item in enumerate(self.plan.files)}
            item = self.current_file()
            here = order[item.path] if item is not None else -1
            after = [n for n, c in enumerate(self.conflicts) if order[c.path] > here]
            before = [n for n, c in enumerate(self.conflicts) if order[c.path] < here]
            index = (after[0] if after else -1) if offset > 0 else (before[-1] if before else -1)
        else:
            index = self.conflicts.index(self.current_conflict) + offset
        if 0 <= index < len(self.conflicts):
            self.show_conflict(self.conflicts[index])

    def show_page(self, page):
        if page == 1:
            try:
                changes = final_changes(self.plan, self.resolved)
                text = final_diff(self.plan, self.resolved)
            except MergeError as exc:
                _warn(self, "Merge not ready", exc)
                return
            counts = {"added": 0, "modified": 0, "deleted": 0}
            for change in changes:
                counts["added" if change.before is None else "deleted" if change.after is None else "modified"] += 1
            if changes:
                summary = ", ".join(f"{n} {kind}" for kind, n in counts.items() if n)
                self.final_summary.setText(
                    f"These exact changes will be written to the working tree: {summary}. "
                    "Studio checks the export, HEAD, the index and the clean working tree again before writing.")
            else:
                self.final_summary.setText("These choices leave every file as it is in HEAD. There is nothing to apply.")
            self.diff.setPlainText(visible(text))
            self.apply_button.setEnabled(bool(changes))
            self.progress.setText(f"{len(changes)} file{'s' if len(changes) != 1 else ''} will change")
        self.pages.setCurrentIndex(page)
        self.back_button.setVisible(page == 1)
        self.apply_button.setVisible(page == 1)
        self.review_button.setVisible(page == 0)
        if page == 0:
            self._refresh_statuses()

    def confirm(self):
        if self.pages.currentIndex() != 1 or self.remaining():
            return
        if self._apply is not None:
            try:
                self._apply(self.resolutions())
            except (ValueError, OSError, LookupError) as exc:
                _warn(self, "Merge not applied", exc)
                return
        self.accept()


def _warn(parent, title, exc):
    box = W.QMessageBox(W.QMessageBox.Warning, title, visible(str(exc)), W.QMessageBox.Ok, parent)
    box.setTextFormat(Qt.PlainText)
    box.exec()


def _inform(parent, title, text):
    box = W.QMessageBox(W.QMessageBox.Information, title, text, W.QMessageBox.Ok, parent)
    box.setTextFormat(Qt.PlainText)
    box.exec()


def review_merge(parent, mission, task_id):
    """Merge a successful coding session's export onto the clean, advanced primary checkout.

    The owner resolves conflicts and confirms the exact final diff. Returns True only when the
    working files were written. HEAD, refs, the index and commits are never changed.
    """
    try:
        plan = prepare_merge(mission, task_id)
    except (ValueError, OSError, LookupError) as exc:
        _warn(parent, "Merge unavailable", exc)
        return False
    if plan.unchanged:
        _inform(parent, "Nothing to merge", "HEAD already contains every change in this agent patch.")
        return False
    dialog = MergeDialog(parent, plan, apply=lambda resolutions: apply_merge(mission, plan, resolutions))
    return dialog.exec() == W.QDialog.Accepted


__all__ = ["MergeDialog", "MergeError", "review_merge"]
