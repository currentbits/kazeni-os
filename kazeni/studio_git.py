"""Git tab for Kazeni Studio."""
import os

from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from .review import ReviewPane, safe_text
from .studio_branches_store import BranchStore
from .studio_git_store import GitError

ROLE = Qt.ItemDataRole.UserRole
CHANGES = {"M": "Modified", "A": "Added", "D": "Deleted", "T": "Type changed", "?": "Untracked"}


def _label(text="", name="studioMuted"):
    label = W.QLabel(text, objectName=name)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


def _list(name):
    widget = W.QListWidget()
    widget.setAccessibleName(name)
    widget.setUniformItemSizes(True)
    widget.setTextElideMode(Qt.TextElideMode.ElideMiddle)
    return widget


def _display(value):
    text = value.decode("utf-8", "replace") if isinstance(value, bytes) else value
    return safe_text(text.replace("\n", "\\n").replace("\r", "\\r"))


class StudioGit(W.QWidget):
    changed = C.Signal()
    switched = C.Signal()
    worktrees_requested = C.Signal()
    branch_agent_requested = C.Signal(str, str)

    def __init__(self, mission):
        super().__init__()
        self.store = BranchStore(mission.repo)
        self.before_commit = lambda: True
        self.before_switch = lambda: True
        self.snapshot = None
        self.selection = None

        self.branch = _label()
        self.branch.setAccessibleName("Current Git branch")
        self.branch_list = W.QPushButton("Local branches…")
        self.branch_list.clicked.connect(self._branches)
        self.worktrees = W.QPushButton("Worktrees…")
        self.worktrees.clicked.connect(self.worktrees_requested)
        heading = W.QHBoxLayout()
        heading.addWidget(self.branch, 1)
        heading.addWidget(self.branch_list)
        heading.addWidget(self.worktrees)

        self.working = _list("Unstaged files")
        self.staged = _list("Staged files")
        self.history = _list("Recent commits")
        self.views = W.QTabWidget()
        self.views.addTab(self.working, "Unstaged")
        self.views.addTab(self.staged, "Staged")
        self.views.addTab(self.history, "History")
        self.views.currentChanged.connect(self._preview)
        for widget in (self.working, self.staged, self.history):
            widget.currentRowChanged.connect(self._preview)

        self.review = ReviewPane()
        self.review.set_patch(b"", "Select a file or commit to see its diff.")
        split = W.QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self.views)
        split.addWidget(self.review)
        split.setSizes([335, 820])
        split.setStretchFactor(1, 1)

        self.status = _label()
        self.status.setAccessibleName("Git status")
        self.file_button = W.QPushButton("Stage file")
        self.file_button.clicked.connect(self._apply_file)
        self.commit_button = W.QPushButton("Review commit…", objectName="primary")
        self.commit_button.clicked.connect(self._begin_commit)
        buttons = W.QHBoxLayout()
        buttons.addWidget(self.status, 1)
        buttons.addWidget(self.file_button)
        buttons.addWidget(self.commit_button)

        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(heading)
        layout.addWidget(split, 1)
        layout.addLayout(buttons)
        self._buttons()

    @staticmethod
    def _fill(widget, entries):
        selected = widget.currentItem()
        previous = selected.data(ROLE) if selected else None
        with C.QSignalBlocker(widget):
            widget.clear()
            for title, value in entries:
                item = W.QListWidgetItem(title)
                item.setData(ROLE, value)
                widget.addItem(item)
                if value == previous:
                    widget.setCurrentItem(item)

    def refresh(self):
        try:
            self.snapshot = self.store.snapshot()
        except (GitError, OSError) as exc:
            self.snapshot = None
            self.branch.clear()
            for widget in (self.working, self.staged, self.history):
                self._fill(widget, [])
            self._preview()
            self._status(exc)
            return
        snap = self.snapshot
        title = _display(snap.head.label)
        if snap.head.oid:
            title += f"  ·  {snap.head.oid[:12].decode('ascii')}"
        self.branch.setText(title)
        working = [(f"{CHANGES.get(entry.code[1], 'Changed')}  ·  {_display(entry.path)}", entry.path)
                   for entry in snap.entries if entry.unstaged]
        staged = [(f"{CHANGES.get(entry.code[0], 'Changed')}  ·  {_display(entry.path)}", entry.path)
                  for entry in snap.entries if entry.staged]
        history = [(f"{row.oid[:8].decode('ascii')}  ·  {row.date}  ·  {_display(row.subject)}", row.oid)
                   for row in snap.history]
        for tab, widget, title, entries in ((0, self.working, "Unstaged", working),
                                             (1, self.staged, "Staged", staged),
                                             (2, self.history, "History", history)):
            self._fill(widget, entries)
            self.views.setTabText(tab, f"{title} ({len(entries)})")
        self._preview()

    def _status(self, message="", *, error=True):
        self.status.setObjectName("studioError" if error else "studioMuted")
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)
        self.status.setText(safe_text(str(message)))

    def _buttons(self):
        snapshot = self.snapshot
        stage_view = self.views.currentWidget()
        self.branch_list.setEnabled(bool(snapshot))
        self.file_button.setVisible(stage_view is not self.history)
        self.file_button.setText("Unstage file" if stage_view is self.staged else "Stage file")
        self.file_button.setEnabled(bool(self.selection and snapshot and not snapshot.blocked))
        self.commit_button.setEnabled(bool(snapshot and not snapshot.blocked and snapshot.head.ref
                                           and self.staged.count()))

    def _preview(self, *_):
        self.selection = None
        snapshot, widget = self.snapshot, self.views.currentWidget()
        selected = widget.currentItem()
        self.review.set_patch(b"", "Select a file or commit to see its diff.")
        self._status(snapshot.blocked if snapshot else "")
        if snapshot and selected:
            value = selected.data(ROLE)
            try:
                if widget is self.history:
                    patch = self.store.history_patch(value)
                else:
                    self.selection = self.store.file_review(snapshot, value, staged=widget is self.staged)
                    patch = self.selection.patch
                self.review.set_patch(patch, "This commit has no file changes.")
            except (GitError, OSError) as exc:
                self._status(exc)
        self._buttons()

    def _branches(self):
        if self.snapshot is None:
            return
        from .studio_branches import BranchBrowser

        launch_connected = self.isSignalConnected(C.QMetaMethod.fromSignal(self.branch_agent_requested))
        dialog = BranchBrowser(self, agent_launch=launch_connected)
        dialog.exec()
        switched, created, agent_source = dialog.switched, dialog.created, dialog.agent_source
        dialog.deleteLater()
        if switched is not None:
            self.refresh()
            self.switched.emit()
            self._status(f"Switched to {_display(switched.name)}.", error=False)
        elif created:
            self.refresh()
            self.changed.emit()
        if agent_source is not None:
            self.branch_agent_requested.emit(*agent_source)

    def _begin_commit(self):
        if self.before_commit():
            self._review_commit()

    def _apply_file(self):
        review = self.selection
        if review is None:
            return
        try:
            self.store.apply_file_review(review)
        except (GitError, OSError) as exc:
            self.refresh()
            self._status(exc)
            return
        self.refresh()
        self.changed.emit()
        verb = "Unstaged" if review.staged else "Staged"
        self._status(f"{verb} {_display(review.path)}", error=False)

    def _review_commit(self):
        if self.snapshot is None:
            return
        try:
            review = self.store.commit_review(self.snapshot)
        except (GitError, OSError) as exc:
            self.refresh()
            self._status(exc)
            return
        message = self._confirm(review)
        if message is None:
            return
        try:
            revision = self.store.commit(review, message)
        except (GitError, OSError) as exc:
            self.refresh()
            self._status(exc)
            return
        self.refresh()
        self.changed.emit()
        self._status(f"Committed {revision[:12].decode('ascii')} on {_display(review.head.label)}",
                     error=False)

    def _confirm(self, review):
        dialog = W.QDialog(self)
        dialog.setWindowTitle("Review staged commit")
        dialog.resize(900, 660)
        branch = _display(os.fsdecode(review.head.ref.removeprefix(b"refs/heads/")))
        name, email = map(_display, review.identity)
        summary = _label(f"{branch}  ·  {name} <{email}>")
        patch = ReviewPane()
        patch.set_patch(review.patch)
        message = W.QPlainTextEdit(objectName="studioEditor")
        message.setPlaceholderText("Commit message")
        message.setAccessibleName("Commit message")
        message.setMaximumHeight(110)
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.StandardButton.Cancel)
        commit = buttons.addButton("Commit staged files", W.QDialogButtonBox.ButtonRole.AcceptRole)
        commit.setObjectName("primary")
        commit.setEnabled(False)
        commit.setAutoDefault(False)
        message.textChanged.connect(lambda: commit.setEnabled(bool(message.toPlainText().strip())))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout = W.QVBoxLayout(dialog)
        layout.addWidget(summary)
        layout.addWidget(patch, 1)
        layout.addWidget(message)
        layout.addWidget(buttons)
        message.setFocus()
        if dialog.exec() == W.QDialog.DialogCode.Accepted:
            return message.toPlainText()
        return None
