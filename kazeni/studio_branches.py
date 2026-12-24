"""Browse, compare and switch local branches in Studio."""
from html import escape
import os

from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from .review import ReviewPane
from .studio_git import ROLE, _display, _label, _list
from .studio_git_store import GitError


class BranchBrowser(W.QDialog):
    def __init__(self, owner, *, agent_launch):
        super().__init__(owner)
        self.owner = owner
        self.store = owner.store
        self.agent_launch = agent_launch
        self.state = self.selected = None
        self.history = None
        self.switched = None
        self.agent_source = None
        self.created = False
        self.setWindowTitle("Local branches")
        self.resize(1140, 700)

        self.branches = _list("Local branches")
        self.branches.currentItemChanged.connect(self._select_branch)
        self.current = _label(name="studioExplorerTitle")
        self.comparison = _label(name="studioExplorerTitle")
        self.divergence = _label()
        refresh = W.QPushButton("Refresh")
        refresh.clicked.connect(self.refresh)

        self.scope = W.QComboBox()
        self.scope.setAccessibleName("Commit list")
        self.scope.addItems(("Branch history", "Selected branch only", "Current HEAD only"))
        self.scope.currentIndexChanged.connect(self._show_history)
        self.commits = _list("Branch commits")
        self.commits.currentItemChanged.connect(self._select_commit)
        self.commit_patch = ReviewPane()
        self.branch_patch = ReviewPane()
        self.patch_tabs = W.QTabWidget()
        self.patch_tabs.addTab(self.commit_patch, "Commit changes")
        self.patch_tabs.addTab(self.branch_patch, "Branch changes")

        branch_column = W.QWidget()
        branch_layout = W.QVBoxLayout(branch_column)
        branch_layout.setContentsMargins(0, 0, 0, 0)
        branch_layout.addWidget(_label("Local branches", "studioExplorerTitle"))
        branch_layout.addWidget(self.branches, 1)
        commit_column = W.QWidget()
        commit_layout = W.QVBoxLayout(commit_column)
        commit_layout.setContentsMargins(0, 0, 0, 0)
        commit_layout.addWidget(self.scope)
        commit_layout.addWidget(self.commits, 1)
        details = W.QSplitter(Qt.Orientation.Horizontal)
        details.addWidget(branch_column)
        details.addWidget(commit_column)
        details.addWidget(self.patch_tabs)
        details.setStretchFactor(2, 1)
        details.setSizes([195, 335, 585])

        self.status = _label()
        self.status.setAccessibleName("Branch status")
        self.create = W.QPushButton("New branch from commit…")
        self.create.clicked.connect(self._create)
        self.switch = W.QPushButton("Switch branch…", objectName="primary")
        self.switch.clicked.connect(self._switch)
        self.launch = W.QPushButton("Launch agent…")
        self.launch.setVisible(agent_launch)
        self.launch.clicked.connect(self._launch)
        close = W.QPushButton("Close")
        close.clicked.connect(self.reject)
        for button in (refresh, self.create, self.switch, self.launch, close):
            button.setAutoDefault(False)

        heading = W.QHBoxLayout()
        heading.addWidget(self.current, 1)
        heading.addWidget(refresh)
        comparison = W.QHBoxLayout()
        comparison.addWidget(self.comparison)
        comparison.addWidget(self.divergence, 1)
        buttons = W.QHBoxLayout()
        buttons.addWidget(self.status, 1)
        buttons.addWidget(self.create)
        buttons.addWidget(self.launch)
        buttons.addWidget(self.switch)
        buttons.addWidget(close)
        layout = W.QVBoxLayout(self)
        layout.addLayout(heading)
        layout.addLayout(comparison)
        layout.addWidget(details, 1)
        layout.addLayout(buttons)
        self.refresh()

    def refresh(self, *, select=None):
        preferred = select if select is not None else (self.selected.ref if self.selected else None)
        self.status.clear()
        try:
            self.state = self.store.branch_state()
        except (GitError, OSError) as exc:
            self.state = None
            with C.QSignalBlocker(self.branches):
                self.branches.clear()
            self.current.clear()
            self._select_branch()
            self.status.setText(_display(str(exc)))
            return
        head = self.state.snapshot.head
        tip = f"  ·  {head.oid[:12].decode('ascii')}" if head.oid else ""
        self.current.setText(f"Current HEAD  ·  {_display(head.label)}{tip}")
        with C.QSignalBlocker(self.branches):
            self.branches.clear()
            preferred_row, current_row = None, 0
            for row, branch in enumerate(self.state.branches):
                title = _display(branch.name) if branch.ref else "Detached HEAD"
                if branch.ref == head.ref:
                    title += "  ·  Current"
                    current_row = row
                elif branch.worktree:
                    title += "  ·  Linked worktree"
                if branch.ref == preferred:
                    preferred_row = row
                item = W.QListWidgetItem(title)
                item.setData(ROLE, branch)
                self.branches.addItem(item)
            self.branches.setCurrentRow(preferred_row if preferred_row is not None else current_row)
        self._select_branch()

    def _select_branch(self, *_):
        item = self.branches.currentItem()
        self.selected = item.data(ROLE) if item else None
        self.history = None
        self.comparison.clear()
        self.divergence.clear()
        self.status.clear()
        self.branch_patch.set_patch(b"", "Select a branch to compare with current HEAD.")
        if self.selected:
            branch, snap = self.selected, self.state.snapshot
            try:
                self.history = self.store.branch_history(self.state, branch)
                title = _display(branch.name or b"Detached HEAD")
                if branch.oid and snap.head.oid:
                    history = self.history
                    self.comparison.setText(f"Selected  ·  {title}  ·  {branch.oid[:12].decode('ascii')}")
                    self.divergence.setText(
                        f"Unique commits  ·  {history.selected_count} on selected  ·  {history.current_count} on current"
                    )
                elif branch.oid:
                    self.comparison.setText(f"{title}  ·  {branch.oid[:12].decode('ascii')}")
                else:
                    self.comparison.setText(f"{title} has no commits yet.")
                patch = self.store.branch_patch(self.state, branch)
                empty = ("Both tips have the same file contents." if branch.oid and snap.head.oid
                         else "Branch comparison needs a commit at both tips.")
                self.branch_patch.set_patch(patch, empty)
            except (GitError, OSError) as exc:
                self.branch_patch.set_patch(b"", _display(str(exc)))
        self._show_history()
        if self.state:
            snap = self.state.snapshot
            if snap.blocked:
                self.status.setText(_display(snap.blocked))
            elif self.selected and self.selected.worktree:
                self.status.setText(f"Checked out in {_display(self.selected.worktree)}")
            elif snap.entries:
                self.status.setText("Commit or set aside local changes to switch branches.")

    def _show_history(self, *_):
        self.commits.clear()
        if self.history:
            histories = (self.history.commits, self.history.selected_only, self.history.current_only)
            for revision in histories[self.scope.currentIndex()]:
                subject = _display(revision.subject) or "(No subject)"
                item = W.QListWidgetItem(f"{subject}\n{revision.oid[:8].decode('ascii')}  ·  {revision.date}")
                item.setSizeHint(C.QSize(0, 2 * self.commits.fontMetrics().lineSpacing() + 10))
                item.setToolTip(f"<p>{escape(subject)}</p>")
                item.setData(ROLE, revision.oid)
                self.commits.addItem(item)
            if self.commits.count():
                self.commits.setCurrentRow(0)
                return
        self._select_commit()

    def _select_commit(self, *_):
        item = self.commits.currentItem()
        self.commit_patch.set_patch(b"", "Select a commit to inspect its changes.")
        if item:
            try:
                patch = self.store.history_patch(item.data(ROLE))
                self.commit_patch.set_patch(patch, "This commit has no file changes.")
            except (GitError, OSError) as exc:
                self.commit_patch.set_patch(b"", _display(str(exc)))
        snap = self.state.snapshot if self.state else None
        self.create.setEnabled(bool(item and snap and not snap.blocked))
        self.switch.setEnabled(bool(snap and self.selected and self.selected.oid
                                    and self.selected.ref != snap.head.ref and not self.selected.worktree
                                    and not snap.blocked and not snap.entries))
        self.launch.setEnabled(bool(self.agent_launch and self.selected and self.selected.ref and self.selected.oid))

    def _create(self):
        item = self.commits.currentItem()
        if not item or not self.selected:
            return
        revision = item.data(ROLE)
        snap = self.state.snapshot
        source = self.selected
        if self.scope.currentIndex() == 2:
            source = next(branch for branch in self.state.branches if branch.ref == snap.head.ref)
        dialog = W.QInputDialog(self)
        dialog.setWindowTitle("New local branch")
        dialog.setLabelText(f"Branch name for commit {revision[:12].decode('ascii')}")
        dialog.setOkButtonText("Create branch")
        dialog.resize(425, dialog.sizeHint().height())
        if dialog.exec() != W.QDialog.DialogCode.Accepted:
            return
        try:
            branch = self.store.create_branch(self.state, source, revision, dialog.textValue())
        except (GitError, OSError) as exc:
            self.status.setText(_display(str(exc)))
            return
        self.created = True
        self.scope.setCurrentIndex(0)
        self.refresh(select=branch.ref)
        self.status.setText(f"Created {_display(branch.name)} at {revision[:12].decode('ascii')}.")

    def _switch(self):
        state, branch = self.state, self.selected
        if not state or not branch:
            return
        question = W.QMessageBox(self)
        question.setWindowTitle("Switch local branch")
        question.setIcon(W.QMessageBox.Icon.Question)
        question.setTextFormat(Qt.TextFormat.PlainText)
        question.setText(f"Switch the primary checkout to {_display(branch.name)}?")
        question.setInformativeText(f"Commit {branch.oid.decode('ascii')}")
        accept = question.addButton("Switch branch", W.QMessageBox.ButtonRole.AcceptRole)
        cancel = question.addButton(W.QMessageBox.StandardButton.Cancel)
        question.setDefaultButton(cancel)
        question.exec()
        if question.clickedButton() != accept or not self.owner.before_switch():
            return
        try:
            self.store.switch_branch(state, branch)
        except (GitError, OSError) as exc:
            self.refresh()
            self.status.setText(_display(str(exc)))
            return
        self.switched = branch
        self.accept()

    def _launch(self):
        branch = self.selected
        if branch and branch.ref and branch.oid:
            self.agent_source = (os.fsdecode(branch.name), branch.oid.decode("ascii"))
            self.accept()
