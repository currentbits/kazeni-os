"""Mission Control's local project chooser and opt-in shelf."""
from pathlib import Path

from PySide6 import QtWidgets as W
from PySide6.QtCore import Qt

from .agent_panel import one_line, tip


class ProjectShelfDialog(W.QDialog):
    def __init__(self, shelf, current=None, parent=None):
        super().__init__(parent, windowTitle="Open a Git project")
        self.shelf = shelf
        self.current = current
        self.selected_project = None
        self.resize(540, 300)

        layout = W.QVBoxLayout(self)
        description = W.QLabel("Remember trusted Git checkouts on this computer so you can reopen them here.")
        description.setWordWrap(True)
        layout.addWidget(description)
        self.projects = W.QListWidget()
        self.projects.setAccessibleName("Remembered projects")
        self.projects.setTextElideMode(Qt.ElideMiddle)
        self.projects.itemSelectionChanged.connect(self._selection_changed)
        self.projects.itemActivated.connect(self._open)
        layout.addWidget(self.projects)
        self.notice = W.QLabel()
        self.notice.setTextFormat(Qt.PlainText)
        self.notice.setWordWrap(True)
        self.notice.hide()
        layout.addWidget(self.notice)

        shelf_actions = W.QHBoxLayout()
        self.remember_button = W.QPushButton("Remember current project", clicked=self._remember)
        self.remember_button.setVisible(current is not None)
        shelf_actions.addWidget(self.remember_button)
        self.forget_button = W.QPushButton("Forget", clicked=self._forget)
        self.forget_button.setAccessibleName("Forget selected project")
        shelf_actions.addWidget(self.forget_button)
        shelf_actions.addStretch(1)
        layout.addLayout(shelf_actions)

        buttons = W.QDialogButtonBox(W.QDialogButtonBox.Cancel)
        buttons.rejected.connect(self.reject)
        buttons.addButton("Browse…", W.QDialogButtonBox.ActionRole).clicked.connect(self._browse)
        self.open_button = buttons.addButton("Open project", W.QDialogButtonBox.AcceptRole)
        self.open_button.clicked.connect(self._open)
        layout.addWidget(buttons)
        self._reload()
        self.projects.setFocus()

    def _message(self, text):
        self.notice.setText(text)
        self.notice.setVisible(bool(text))

    def _reload(self, preferred=None):
        self.projects.clear()
        try:
            paths = self.shelf.list()
        except (ValueError, OSError) as exc:
            self._message(str(exc))
            self.remember_button.setEnabled(False)
        else:
            self._message("No remembered projects." if not paths else "")
            self.remember_button.setEnabled(self.current is not None and self.current.repo not in paths)
            for path in paths:
                item = W.QListWidgetItem(one_line(str(path)))
                item.setData(Qt.UserRole, str(path))
                item.setToolTip(tip(str(path)))
                self.projects.addItem(item)
                if path == preferred:
                    self.projects.setCurrentItem(item)
        self._selection_changed()

    def _selection_changed(self):
        selected = bool(self.projects.selectedItems())
        self.open_button.setEnabled(selected)
        self.forget_button.setEnabled(selected)

    def _remember(self):
        if self.current is None:
            return
        try:
            path = self.shelf.remember(self.current)
        except (ValueError, OSError) as exc:
            self._message(str(exc))
        else:
            self._reload(path)

    def _forget(self):
        items = self.projects.selectedItems()
        if not items:
            return
        try:
            self.shelf.forget(items[0].data(Qt.UserRole))
        except (ValueError, OSError) as exc:
            self._message(str(exc))
        else:
            self._reload()

    def _open(self):
        items = self.projects.selectedItems()
        if not items:
            return
        try:
            self.selected_project = self.shelf.reopen(items[0].data(Qt.UserRole))
        except (ValueError, LookupError, OSError) as exc:
            self._message(str(exc))
        else:
            self.accept()

    def _browse(self):
        directory = str(self.current.repo) if self.current else ""
        path = W.QFileDialog.getExistingDirectory(self, "Open a Git project", directory)
        if path:
            self.selected_project = Path(path)
            self.accept()
