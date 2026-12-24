"""Owner review of an exported VM patch: apply it, or check it out in a separate worktree.

Public entry points for Studio:
    review_patch(parent, mission, task_id)        Review, then apply to the clean primary checkout.
    review_in_worktree(parent, mission, task_id)  Review, then prepare a managed worktree on a new branch.
    manage_worktrees(parent, mission)             List, open, copy and remove managed worktrees.
"""
from PySide6 import QtGui as G, QtWidgets as W
from PySide6.QtCore import QUrl, Qt

from .studio_patch import PatchError, _regular_bytes, apply_export, review_export
from .studio_review import NoteStore, ReviewView, notes_path, visible as _visible
from . import studio_worktrees as worktrees

_STATES = {"prepared": "Agent changes, unmodified", "clean": "Clean", "edited": "Has edits",
           "staged": "Has staged changes", "moved": "Different branch checked out",
           "missing": "Folder missing", "broken": "Not linked"}


def _store(mission, review):
    try:
        return NoteStore(notes_path(mission, review.export.task_id), review.export.patch)
    except (AttributeError, OSError):
        return NoteStore(None, review.export.patch)


def _selectable(text):
    label = W.QLabel(text, textFormat=Qt.PlainText, wordWrap=True)
    label.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
    return label


class PatchDialog(W.QDialog):
    """Review an export file by file. mode is "apply" or "worktree"."""

    def __init__(self, parent, review, *, mission=None, mode="apply", store=None):
        super().__init__(parent)
        export = review.export
        self.review, self.mission, self.mode = review, mission, mode
        self.setWindowTitle("Apply agent patch" if mode == "apply" else "Review agent patch in a worktree")
        self.resize(1080, 760)
        layout = W.QVBoxLayout(self)
        layout.addWidget(_selectable(f"{_visible(str(export.repo))}\n{export.commit}\nSession {export.task_id}"))
        layout.addWidget(W.QLabel(
            "Review the patch before writing these changes to your working tree." if mode == "apply" else
            "Review the patch. Studio can check it out on a new local branch in a separate worktree, "
            "starting from the session commit. Your current checkout is not changed.", wordWrap=True))
        self.view = ReviewView(review, store=store)
        self.paths, self.diff = self.view.paths, self.view.diff
        layout.addWidget(self.view, 1)

        buttons = W.QDialogButtonBox(W.QDialogButtonBox.Cancel)
        self.branch = self.branch_message = None
        if mode == "worktree":
            row = W.QHBoxLayout()
            row.addWidget(W.QLabel("New branch"))
            self.branch = W.QLineEdit()
            self.branch.setAccessibleName("New branch name")
            row.addWidget(self.branch, 1)
            self.branch_message = W.QLabel(textFormat=Qt.PlainText)
            row.addWidget(self.branch_message, 1)
            layout.addLayout(row)
            self.apply_button = buttons.addButton("Create worktree", W.QDialogButtonBox.AcceptRole)
            self.branch.textChanged.connect(self._check_branch)
            if mission is not None:
                self.branch.setText(worktrees.suggest_branch(mission, export.task_id, _title(mission, export.task_id)))
        else:
            self.apply_button = buttons.addButton("Apply to working tree", W.QDialogButtonBox.AcceptRole)
        self.apply_button.setAutoDefault(False)
        cancel = buttons.button(W.QDialogButtonBox.Cancel)
        if mode == "worktree":
            cancel.setText("Close")
        cancel.setDefault(True)
        cancel.setFocus()
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _check_branch(self, text):
        problem = "Enter a branch name." if not text else (
            worktrees.check_branch(self.mission, text) if self.mission is not None else None)
        self.branch_message.setText(problem or "")
        self.apply_button.setEnabled(problem is None)


def _title(mission, task_id):
    try:
        return _regular_bytes(mission._owner.path(task_id) / "title", limit=1024)[0].decode("utf-8", "replace")
    except (OSError, ValueError, LookupError):
        return ""


def _warn(parent, title, exc):
    box = W.QMessageBox(W.QMessageBox.Warning, title, _visible(str(exc)), W.QMessageBox.Ok, parent)
    box.setTextFormat(Qt.PlainText)
    box.exec()


def review_patch(parent, mission, task_id):
    """Ask the owner to approve the exact patch before applying it."""
    try:
        review = review_export(mission, task_id)
        if PatchDialog(parent, review, mission=mission, store=_store(mission, review)).exec() != W.QDialog.Accepted:
            return False
        apply_export(mission, review.export)
    except (ValueError, OSError, LookupError) as exc:
        _warn(parent, "Patch application stopped", exc)
        return False
    return True


def review_in_worktree(parent, mission, task_id):
    """Review an export and, on request, check it out in a new managed worktree.

    Works when the primary checkout is dirty or at a different commit. Returns the new
    studio_worktrees.Worktree, or None if the owner closed the review or preparation failed.
    """
    try:
        review = review_export(mission, task_id, host=False)
        dialog = PatchDialog(parent, review, mission=mission, mode="worktree", store=_store(mission, review))
        if dialog.exec() != W.QDialog.Accepted:
            return None
        item = worktrees.prepare_worktree(mission, review.export, dialog.branch.text())
    except (ValueError, OSError, LookupError) as exc:
        _warn(parent, "Worktree not created", exc)
        return None
    box = W.QMessageBox(W.QMessageBox.Information, "Worktree ready",
                        f"Branch {item.branch} is checked out at\n{_visible(str(item.path))}\n\n"
                        "The agent's changes are uncommitted edits. Test, commit or discard them there. "
                        "Use Manage worktrees to remove it later.", W.QMessageBox.Ok, parent)
    box.setTextFormat(Qt.PlainText)
    box.setTextInteractionFlags(Qt.TextSelectableByMouse)
    copy = box.addButton("Copy path", W.QMessageBox.ActionRole)
    box.exec()
    if box.clickedButton() is copy:
        G.QGuiApplication.clipboard().setText(str(item.path))
    return item


class WorktreeDialog(W.QDialog):
    """List this project's managed worktrees and remove clean or unmodified ones."""

    def __init__(self, parent, mission):
        super().__init__(parent)
        self.mission, self.items = mission, []
        self.setWindowTitle("Agent worktrees")
        self.resize(900, 480)
        layout = W.QVBoxLayout(self)
        layout.addWidget(W.QLabel(
            "Each worktree has its own branch, starting from the session commit. Studio removes only "
            "worktrees without your edits. Branches are kept unless you choose otherwise.", wordWrap=True))
        policy = W.QHBoxLayout()
        self.days = W.QSpinBox(minimum=0, maximum=365, suffix=" days")
        self.days.setSpecialValueText("Off")
        self.days.setAccessibleName("Age for automatic worktree cleanup")
        self.days.setValue(worktrees.retention_days(mission))
        self.save_policy = W.QPushButton("Save cleanup setting", clicked=self.save_retention)
        policy.addWidget(W.QLabel("Remove untouched automatic worktrees after"))
        policy.addWidget(self.days)
        policy.addWidget(self.save_policy)
        policy.addStretch()
        layout.addLayout(policy)
        layout.addWidget(W.QLabel("Applies to this project while Mission Control is open. "
                                  "Keeps pinned worktrees, Git branches and original patches.", wordWrap=True))
        self.table = W.QTreeWidget()
        self.table.setAccessibleName("Managed worktrees")
        self.table.setHeaderLabels(["Branch", "Session", "State", "Folder"])
        self.table.setRootIsDecorated(False)
        self.table.setAlternatingRowColors(True)
        self.table.setTextElideMode(Qt.ElideMiddle)
        layout.addWidget(self.table, 1)
        self.details = _selectable("")
        layout.addWidget(self.details)
        row = W.QHBoxLayout()
        self.refresh_button = W.QPushButton("Refresh")
        self.copy_button = W.QPushButton("Copy path")
        self.open_button = W.QPushButton("Open folder")
        self.pin_button = W.QPushButton("Pin", clicked=self.toggle_pin)
        self.remove_button = W.QPushButton("Remove…")
        close = W.QPushButton("Close")
        for button in (self.refresh_button, self.copy_button, self.open_button, self.pin_button, self.remove_button):
            button.setAutoDefault(False)
            row.addWidget(button)
        row.addStretch(1)
        row.addWidget(close)
        layout.addLayout(row)
        self.refresh_button.clicked.connect(self.refresh)
        G.QShortcut(G.QKeySequence("F5"), self, self.refresh)
        self.copy_button.clicked.connect(self.copy_path)
        self.open_button.clicked.connect(self.open_folder)
        self.remove_button.clicked.connect(self.remove)
        close.clicked.connect(self.accept)
        self.table.currentItemChanged.connect(lambda *_: self._selected())
        self.refresh()

    def save_retention(self):
        try:
            worktrees.set_retention(self.mission, self.days.value())
            self.details.setText("Cleanup setting saved for this project.")
        except (ValueError, OSError) as exc:
            _warn(self, "Cleanup setting", exc)

    def toggle_pin(self):
        item = self.current()
        if item and item.automatic:
            try:
                worktrees.set_pinned(self.mission, item, not item.pinned)
            except (ValueError, OSError) as exc:
                _warn(self, "Worktree pin", exc)
            self.refresh()

    def refresh(self):
        try:
            self.items = worktrees.list_worktrees(self.mission)
        except (ValueError, OSError) as exc:
            self.items = []
            self.details.setText(_visible(str(exc)))
        current = self.current()
        self.table.clear()
        for item in self.items:
            row = W.QTreeWidgetItem([_visible(item.branch), item.task_id[:12], _STATES.get(item.state, item.state),
                                     _visible(str(item.path))])
            if item.automatic:
                row.setText(2, ("Pinned" if item.pinned else "Automatic") + " · " + row.text(2))
            row.setToolTip(2, item.detail)
            self.table.addTopLevelItem(row)
            if current is not None and item.name == current.name:
                self.table.setCurrentItem(row)
        if self.table.currentItem() is None and self.items:
            self.table.setCurrentItem(self.table.topLevelItem(0))
        for column in range(3):
            self.table.resizeColumnToContents(column)
        if not self.items:
            self.details.setText("No managed worktrees for this project. Use Review in worktree on a finished agent.")
        self._selected()

    def current(self):
        row = self.table.indexOfTopLevelItem(self.table.currentItem()) if self.table.currentItem() else -1
        return self.items[row] if 0 <= row < len(self.items) else None

    def _selected(self):
        item = self.current()
        exists = item is not None and item.state not in {"missing", "broken"}
        self.pin_button.setEnabled(item is not None and item.automatic)
        self.pin_button.setText("Unpin" if item and item.pinned else "Pin")
        self.copy_button.setEnabled(exists)
        self.open_button.setEnabled(exists)
        self.remove_button.setEnabled(item is not None and item.removable)
        self.remove_button.setText("Forget…" if item is not None and item.state == "missing" else "Remove…")
        if item is None:
            return
        lines = [f"{_STATES.get(item.state, item.state)}. {item.detail}",
                 f"Session {item.task_id} · base {item.commit[:12]}" +
                 (f" · HEAD {item.head[:12]}" if item.head and item.head != item.commit else "")]
        if item.state in {"edited", "staged"} and item.edited:
            shown = ", ".join(_visible(path) for path in item.edited[:8])
            lines.append(f"Changed: {shown}" + (" …" if len(item.edited) > 8 else ""))
        if item.ignored:
            lines.append(f"Ignored files present: {len(item.ignored)}")
        self.details.setText("\n".join(lines))

    def copy_path(self):
        item = self.current()
        if item is None:
            return
        try:
            path = worktrees.worktree_path(self.mission, item.name)
        except (ValueError, OSError) as exc:
            _warn(self, "Worktree unavailable", exc)
            return
        G.QGuiApplication.clipboard().setText(str(path))

    def open_folder(self):
        item = self.current()
        if item is None:
            return
        try:
            path = worktrees.worktree_path(self.mission, item.name)
        except (ValueError, OSError) as exc:
            _warn(self, "Worktree unavailable", exc)
            return
        G.QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def confirm_removal(self, removal):
        """Ask the owner to confirm. Returns None to cancel, otherwise whether to delete the branch."""
        item = removal.worktree
        text = (f"Remove the worktree for {item.branch}?\n\n{_visible(str(item.path))}" if item.state != "missing"
                else f"Forget the missing worktree for {item.branch}?")
        if item.state == "prepared":
            text += "\n\nThe uncommitted agent changes are deleted. The export stays available in Studio."
        if item.ignored:
            shown = "\n".join(_visible(path) for path in item.ignored[:10])
            text += f"\n\nThese ignored files are also deleted:\n{shown}" + ("\n…" if len(item.ignored) > 10 else "")
        if removal.branch_commits:
            text += f"\n\nThe branch keeps its {removal.branch_commits} new commit(s)."
        box = W.QMessageBox(W.QMessageBox.Question, "Remove worktree", text,
                            W.QMessageBox.Cancel, self)
        box.setTextFormat(Qt.PlainText)
        remove = box.addButton("Remove" if item.state != "missing" else "Forget", W.QMessageBox.DestructiveRole)
        box.setDefaultButton(W.QMessageBox.Cancel)
        delete = W.QCheckBox(f"Also delete branch {item.branch}")
        delete.setEnabled(removal.can_delete_branch)
        if not removal.can_delete_branch:
            delete.setToolTip("Kept because it has new commits or no other branch contains its commit.")
        box.setCheckBox(delete)
        box.exec()
        if box.clickedButton() is not remove:
            return None
        return delete.isChecked() and removal.can_delete_branch

    def remove(self):
        item = self.current()
        if item is None:
            return False
        try:
            removal = worktrees.inspect_removal(self.mission, item.name)
            delete_branch = self.confirm_removal(removal)
            if delete_branch is None:
                return False
            worktrees.remove_worktree(self.mission, removal, delete_branch=delete_branch)
        except (ValueError, OSError) as exc:
            _warn(self, "Worktree not removed", exc)
            self.refresh()
            return False
        self.refresh()
        return True


def manage_worktrees(parent, mission):
    """Open the managed worktree list for the project. Returns when the owner closes it."""
    try:
        dialog = WorktreeDialog(parent, mission)
    except (ValueError, OSError) as exc:
        _warn(parent, "Worktrees unavailable", exc)
        return
    dialog.exec()


__all__ = ["PatchDialog", "PatchError", "WorktreeDialog", "manage_worktrees", "review_in_worktree", "review_patch"]
