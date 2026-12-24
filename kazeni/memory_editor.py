"""Manage private memories and review an explicit launch selection."""
from html import escape

from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

MEMORY_STYLE = """
QListWidget#memories, QPlainTextEdit#memoryText {
    background:#10191b; border:1px solid #304244; border-radius:8px;
    color:#e7f2eb; padding:6px; selection-background-color:#35534d; selection-color:#fff9ed}
QPlainTextEdit#memoryText {padding:12px}
QListWidget#memories:focus, QPlainTextEdit#memoryText:focus {border-color:#86cdb4}
QListWidget#memories::item {padding:10px 6px; border-radius:5px}
QListWidget#memories::item:hover {background:#202d30}
QListWidget#memories::item:selected {background:#293b3a; color:#a5e5ce}
"""


class MemoryEditor(W.QDialog):
    def __init__(self, library, parent=None, *, draft="", source="", draft_title="", selected_ids=None):
        super().__init__(parent)
        from .mission_ui import STYLE

        self.library = library
        self.picker = selected_ids is not None
        self.selected_ids = ()
        self.selected_entries = ()
        self.context = ""
        self._selected = dict.fromkeys(selected_ids or ())
        self._loading = False
        self.setWindowTitle("Choose memories" if self.picker else "Agent memory")
        self.setStyleSheet(STYLE + MEMORY_STYLE)
        self.resize(760, 500)

        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 18)
        outer.setSpacing(10)
        heading = W.QLabel("Choose memories for this launch" if self.picker else "Agent memory")
        heading.setObjectName("heading")
        outer.addWidget(heading)
        outer.addWidget(W.QLabel("Every selected model will receive the text shown here." if self.picker else
                                 "Private to this project. Choose what to share when you launch an agent.",
                                 objectName="muted", wordWrap=True))
        self.search = W.QLineEdit(placeholderText="Search memories")
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName("Search memories")
        outer.addWidget(self.search)
        content = W.QHBoxLayout()
        outer.addLayout(content, 1)
        self.entries = W.QListWidget(objectName="memories")
        self.entries.setAccessibleName("Project memories")
        content.addWidget(self.entries, 1)
        detail = W.QVBoxLayout()
        content.addLayout(detail, 2)
        self.preview = W.QPlainTextEdit(readOnly=True, objectName="memoryText")
        self.preview.setPlaceholderText("Check a memory to preview it here." if self.picker else
                                        "Save a note to reuse decisions and findings across sessions.")
        self.preview.setAccessibleName("Memory context preview" if self.picker else "Saved memory")
        detail.addWidget(self.preview)
        self.status = W.QLabel(objectName="muted")
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        outer.addWidget(self.status)
        buttons = W.QHBoxLayout()
        outer.addLayout(buttons)
        if self.picker:
            buttons.addStretch()
            cancel = W.QPushButton("Cancel")
            cancel.clicked.connect(self.reject)
            buttons.addWidget(cancel)
            self.use = W.QPushButton("Use selection", objectName="primary")
            self.use.clicked.connect(self._use_selection)
            buttons.addWidget(self.use)
            self.entries.itemChanged.connect(self._toggle)
        else:
            self.edit = W.QPushButton("Edit", clicked=self._edit_current)
            self.delete = W.QPushButton("Delete", clicked=self._delete)
            buttons.addWidget(W.QPushButton("New memory", objectName="primary", clicked=self._edit))
            buttons.addWidget(self.edit)
            buttons.addWidget(self.delete)
            buttons.addStretch()
            buttons.addWidget(W.QPushButton("Close", clicked=self.reject))
            self.entries.currentItemChanged.connect(self._show_current)
            self.entries.itemDoubleClicked.connect(self._edit_current)
        self.search.textChanged.connect(self._reload)
        self._reload()
        if draft or source:
            C.QTimer.singleShot(0, self, lambda: self._capture(draft, source, draft_title))

    def _reload(self, _query=None, *, select=None):
        self._loading = True
        self.entries.clear()
        try:
            all_entries = self.library.list()
            live = {entry.id for entry in all_entries}
            self._selected = {key: None for key in self._selected if key in live}
            query = self.search.text().strip().casefold()
            for entry in all_entries:
                if not entry.matches(query):
                    continue
                label = f"{entry.title} (Pinned)" if entry.pinned else entry.title
                item = W.QListWidgetItem(label, self.entries)
                item.setData(Qt.UserRole, entry)
                item.setToolTip(escape(entry.title))
                if self.picker:
                    item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                    item.setCheckState(Qt.Checked if entry.id in self._selected else Qt.Unchecked)
                elif entry.id == select:
                    self.entries.setCurrentItem(item)
        except (OSError, ValueError) as exc:
            self.status.setText(str(exc))
            self.preview.clear()
            if self.picker:
                self.use.setEnabled(False)
            return
        finally:
            self._loading = False
        if self.picker:
            self._show_context()
        else:
            if self.entries.count() and self.entries.currentItem() is None:
                self.entries.setCurrentRow(0)
            self.status.setText("" if self.entries.count() else "No matching memories." if query else "No saved memories.")
            self._show_current(self.entries.currentItem())

    def _show_current(self, item, _previous=None):
        self.edit.setEnabled(item is not None)
        self.delete.setEnabled(item is not None)
        value = ""
        if item is not None:
            entry = item.data(Qt.UserRole)
            value = (f"Source: {entry.source}\n\n" if entry.source else "") + entry.text
        self.preview.setPlainText(value)

    def _toggle(self, item):
        if self._loading:
            return
        memory_id = item.data(Qt.UserRole).id
        if item.checkState() == Qt.Checked:
            self._selected[memory_id] = None
        else:
            self._selected.pop(memory_id, None)
        self._show_context()

    def _show_context(self):
        try:
            self._preview_entries, self._preview_text = self.library.review(self._selected)
        except (OSError, ValueError) as exc:
            self.status.setText(str(exc))
            self.preview.clear()
            self.use.setEnabled(False)
            return
        self.preview.setPlainText(self._preview_text)
        count = len(self._selected)
        self.status.setText(f"{count} selected" if count else "No memories selected.")
        self.use.setEnabled(True)

    def _use_selection(self):
        self.selected_ids = tuple(self._selected)
        self.selected_entries = self._preview_entries
        self.context = self._preview_text
        self.accept()

    def _capture(self, draft, source, draft_title):
        self._edit(draft=draft, source=source, draft_title=draft_title)
        self.reject()

    def _edit_current(self, *_):
        item = self.entries.currentItem()
        if item is not None:
            self._edit(entry=item.data(Qt.UserRole))

    def _edit(self, _checked=False, *, entry=None, draft="", source="", draft_title=""):
        dialog = W.QDialog(self)
        dialog.setWindowTitle("Edit memory" if entry else "Save a memory")
        dialog.resize(550, 385)
        outer = W.QVBoxLayout(dialog)
        form = W.QFormLayout()
        outer.addLayout(form, 1)
        title = W.QLineEdit(entry.title if entry else draft_title)
        form.addRow("&Title", title)
        body = W.QPlainTextEdit(entry.text if entry else draft, objectName="memoryText")
        form.addRow("Memory &text", body)
        pinned = W.QCheckBox("&Pin for new sessions")
        pinned.setChecked(entry.pinned if entry else False)
        form.addRow("", pinned)
        origin = entry.source if entry else source
        if origin:
            label = W.QLabel(origin)
            label.setTextFormat(Qt.PlainText)
            form.addRow("Source", label)
        status = W.QLabel()
        status.setTextFormat(Qt.PlainText)
        status.setWordWrap(True)
        outer.addWidget(status)
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.Save | W.QDialogButtonBox.Cancel)
        outer.addWidget(buttons)
        buttons.rejected.connect(dialog.reject)

        def save():
            try:
                if entry:
                    saved = self.library.update(entry.id, title.text(), body.toPlainText(),
                                                expected=entry, pinned=pinned.isChecked())
                else:
                    saved = self.library.create(title.text(), body.toPlainText(), source,
                                                pinned=pinned.isChecked())
            except (OSError, ValueError) as exc:
                status.setText(str(exc))
                return
            dialog.accept()
            self._reload(select=saved.id)

        buttons.accepted.connect(save)
        title.setFocus()
        dialog.exec()

    def _delete(self):
        item = self.entries.currentItem()
        if item is None:
            return
        entry = item.data(Qt.UserRole)
        if W.QMessageBox.question(self, "Delete memory", "Delete the selected memory?",
                                  W.QMessageBox.Yes | W.QMessageBox.Cancel,
                                  W.QMessageBox.Cancel) != W.QMessageBox.Yes:
            return
        try:
            self.library.delete(entry.id, expected=entry)
        except (OSError, ValueError) as exc:
            self.status.setText(str(exc))
        else:
            self._reload()
