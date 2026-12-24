"""Edit and review reusable profiles for a standalone coding agent."""
from html import escape

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from . import agent_profiles as profiles, device
from .model_picker import MODELS

EDITOR_STYLE = """
QFrame#profile-sidebar {background:#151f21; border:1px solid #293638; border-radius:10px}
QFrame#profile-sidebar QLabel {background:transparent}
QListWidget#profile-list {background:transparent; border:none}
QListWidget#profile-list::item {padding:8px 10px; border-radius:7px; margin:1px 0}
QListWidget#profile-list::item:hover {background:#1e2b2e}
QListWidget#profile-list::item:selected {background:#283638; color:#ffb586}
QListWidget#profile-list:focus {border:1px solid #749691; border-radius:7px}
"""


def apply_profile(dialog, profile):
    """Prefill a standalone Launch dialog for review, leaving access choices to Launch."""
    clean = profiles.normalize(profile)
    if dialog.team or dialog.source or dialog.prompt.isReadOnly():
        raise ValueError("Agent profiles apply to new standalone coding agents.")
    provider, model = clean["provider"], clean["model"]
    provider_index = dialog.provider.findData(provider)
    if provider_index < 0 or (provider == "device" and not device.available()):
        raise ValueError("This profile’s provider is unavailable on this host. Edit the profile or set up its model.")
    if provider == "device" and model not in dialog.MODELS[provider]:
        raise ValueError("This profile’s on-device model is unavailable on this host.")

    task = dialog.prompt.toPlainText()
    previous = getattr(dialog, "_profile_prefix", "")
    if previous and task.startswith(previous):
        task = task[len(previous):]
    prefix = clean["instructions"] + "\n\nTask:\n"

    dialog.mode.setCurrentIndex(dialog.mode.findData("agent"))
    if dialog.provider.currentIndex() != provider_index:
        dialog.key.clear()
        dialog.provider.setCurrentIndex(provider_index)
    model_index = dialog.model.findText(model, Qt.MatchFixedString | Qt.MatchCaseSensitive)
    if model_index >= 0:
        dialog.model.setCurrentIndex(model_index)
    else:
        dialog.model.setEditText(model)
    dialog.limit.setValue(clean["limit"])
    if "minutes" in clean:
        dialog.minutes.setValue(clean["minutes"])
    cursor = dialog.prompt.textCursor()
    cursor.select(G.QTextCursor.Document)
    cursor.insertText(prefix + task)
    dialog.prompt.setTextCursor(cursor)
    dialog._profile_prefix = prefix
    return clean


class ProfileEditor(W.QDialog):
    """Manage private project profiles, or return the reviewed values to Launch."""

    def __init__(self, parent, mission):
        super().__init__(parent)
        from .mission_ui import STYLE, button, column, label, row

        self.store = profiles.Profiles(mission)
        self.profile = None
        self.current_id = self.stamp = None
        self.entries = []
        self.saved = self._blank()
        self.loading = False
        self.setWindowTitle("Kazeni  ·  Agent profiles")
        self.resize(820, min(525, self.screen().availableGeometry().height() - 48))
        self.setMinimumSize(620, 420)
        self.setStyleSheet(STYLE + EDITOR_STYLE)

        outer = column(self, 20, 12)
        repo = getattr(getattr(mission, "repo", None), "name", "")
        project = self.fontMetrics().elidedText(repo, Qt.ElideMiddle, 200)
        outer.addLayout(row(label("Agent profiles", "heading"), None,
                            label(f"{project}  ·  Private project settings" if project else
                                  "Private project settings", "muted")))
        split = W.QHBoxLayout(spacing=16)
        outer.addLayout(split, 1)

        sidebar = W.QFrame(objectName="profile-sidebar")
        sidebar.setMinimumWidth(178)
        sidebar.setMaximumWidth(228)
        side = column(sidebar, 10, 8)
        split.addWidget(sidebar, 1)
        new = button("New profile", self.new)
        new.setShortcut(G.QKeySequence.New)
        side.addWidget(new)
        self.list = W.QListWidget(objectName="profile-list")
        self.list.setAccessibleName("Saved profiles")
        self.list.setTextElideMode(Qt.ElideRight)
        self.list.currentItemChanged.connect(self.choose)
        side.addWidget(self.list, 1)
        self.empty = label("No saved profiles in this project.", "muted", True)
        side.addWidget(self.empty)
        self.delete_button = button("Delete profile…", self.delete)
        side.addWidget(self.delete_button)

        form = W.QWidget()
        fields = column(form, gap=9)
        split.addWidget(form, 3)
        self.name = W.QLineEdit(placeholderText="Profile name", maxLength=profiles.NAME_LIMIT)
        self.name.setAccessibleName("Profile name")
        fields.addWidget(self.name)
        grid = W.QFormLayout()
        grid.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
        fields.addLayout(grid)
        self.provider = W.QComboBox()
        for value, provider_name in profiles.PROVIDERS.items():
            self.provider.addItem(provider_name, value)
        self.provider.currentIndexChanged.connect(self.configure)
        grid.addRow("&Provider", self.provider)
        self.model = W.QComboBox()
        self.model.setInsertPolicy(W.QComboBox.NoInsert)
        self.model.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.model.setMinimumContentsLength(12)
        grid.addRow("&Model ID", self.model)
        self.limit = W.QSpinBox(minimum=profiles.MIN_TURNS, maximum=profiles.MAX_TURNS)
        grid.addRow("Maximum model &turns", self.limit)
        self.minutes = W.QSpinBox(minimum=0, maximum=profiles.MAX_MINUTES, suffix=" min",
                                  specialValueText="Use launch setting")
        grid.addRow("Time &limit", self.minutes)

        self.instructions = W.QPlainTextEdit(objectName="code", tabChangesFocus=True,
                                             placeholderText="Describe the agent’s role, approach and checks.")
        self.instructions.setAccessibleName("Reusable instructions")
        instructions_label = label("&Instructions")
        instructions_label.setBuddy(self.instructions)
        fields.addWidget(instructions_label)
        fields.addWidget(self.instructions, 1)
        fields.addWidget(label("These instructions go to the model with the task you review at launch. "
                               "Use the launch form or vault for API keys.", "muted", True))

        self.status = label("", "muted", True)
        self.status.setAccessibleName("Profile status")
        outer.addWidget(self.status)
        self.reload_button = button("Reload", self.reload)
        self.save_button = button("Save", self.save)
        self.review_button = button("Review launch", self.accept, "primary")
        close = button("Close", self.reject)
        for control in (new, close, self.reload_button, self.delete_button, self.save_button, self.review_button):
            control.setAutoDefault(False)
        self.save_button.setToolTip("Save the profile to this project (Ctrl+S)")
        self.review_button.setToolTip("Open the launch form with these settings (Ctrl+Return)")
        outer.addLayout(row(self.reload_button, None, close, self.save_button, self.review_button))
        for keys, handler in (("Ctrl+S", self.save), ("Ctrl+Return", self.accept)):
            G.QShortcut(G.QKeySequence(keys), self, activated=handler)
        for signal in (self.name.textChanged, self.instructions.textChanged, self.model.currentTextChanged,
                       self.limit.valueChanged, self.minutes.valueChanged):
            signal.connect(self.changed)

        self.load()
        if self.refresh() and self.entries:
            self.load(self.entries[0])
        elif self.store.problems:
            self._notice()

    @staticmethod
    def _blank():
        return dict(name="", instructions="", provider="local", model="", limit=profiles.DEFAULT_TURNS)

    def values(self):
        data = dict(name=self.name.text(), instructions=self.instructions.toPlainText(),
                    provider=self.provider.currentData(), model=self.model.currentText(), limit=self.limit.value())
        if self.minutes.value():
            data["minutes"] = self.minutes.value()
        return data

    def dirty(self):
        return self.values() != self.saved

    def configure(self):
        provider = self.provider.currentData()
        with C.QSignalBlocker(self.model):
            self.model.clear()
            self.model.setEditable(provider != "device")
            self.model.addItems(MODELS[provider])
            if self.model.isEditable():
                self.model.lineEdit().setMaxLength(profiles.MODEL_LIMIT)
                self.model.lineEdit().setPlaceholderText("Enter the model ID")
        self.changed()

    def changed(self):
        if not self.loading:
            self.update_actions()
            self._notice()

    def update_actions(self):
        self.delete_button.setEnabled(self.current_id is not None)
        self.save_button.setEnabled(self.dirty())
        self.review_button.setEnabled(self.provider.currentData() != "device" or device.available())

    def _say(self, text, color=""):
        self.status.setStyleSheet(f"color:{color}" if color else "")
        self.status.setText(text)

    def _notice(self):
        if self.provider.currentData() == "device" and not device.available():
            self._say("Set up the on-device model to launch with this provider.", "#ffb17a")
        elif self.store.problems:
            self._say(f"{len(self.store.problems)} profile file(s) could not be read.", "#ffb17a")
        elif self.dirty():
            self._say("Unsaved changes. Review launch uses these settings for this launch.")
        else:
            self._say("")

    def refresh(self):
        try:
            entries = self.store.list()
        except (OSError, ValueError) as exc:
            self._say(str(exc), "#f28e86")
            return False
        with C.QSignalBlocker(self.list):
            self.entries = entries
            self.list.clear()
            for entry in self.entries:
                data = entry["profile"]
                item = W.QListWidgetItem(data["name"])
                model = f"{profiles.PROVIDERS[data['provider']]} · {data['model']}"
                item.setToolTip(f"<span>{escape(data['name'])}<br>{escape(model)}</span>")
                self.list.addItem(item)
            self.select_current()
        self.empty.setVisible(not entries)
        return True

    def select_current(self):
        with C.QSignalBlocker(self.list):
            self.list.setCurrentRow(next((row for row, entry in enumerate(self.entries)
                                          if entry["id"] == self.current_id), -1))

    def load(self, entry=None):
        self.loading = True
        data = entry["profile"] if entry else self._blank()
        self.current_id = entry["id"] if entry else None
        self.stamp = entry["stamp"] if entry else None
        self.saved = data
        self.select_current()
        self.name.setText(data["name"])
        self.instructions.setPlainText(data["instructions"])
        with C.QSignalBlocker(self.provider):
            self.provider.setCurrentIndex(self.provider.findData(data["provider"]))
        self.configure()
        if self.model.isEditable():
            self.model.setEditText(data["model"])
        else:
            self.model.setCurrentText(data["model"])
        self.limit.setValue(data["limit"])
        self.minutes.setValue(data.get("minutes", 0))
        self.loading = False
        self.reload_button.setVisible(False)
        self.update_actions()
        self._notice()

    def confirm_discard(self):
        return W.QMessageBox.question(self, "Discard changes?", "Discard the unsaved profile changes?",
                                      W.QMessageBox.Discard | W.QMessageBox.Cancel,
                                      W.QMessageBox.Cancel) == W.QMessageBox.Discard

    def choose(self, item):
        if item is not None and (not self.dirty() or self.confirm_discard()):
            self.load(self.entries[self.list.row(item)])
        else:
            self.select_current()

    def new(self):
        if not self.dirty() or self.confirm_discard():
            self.load()
            self.name.setFocus()

    def reload(self):
        if self.refresh():
            entry = next((entry for entry in self.entries if entry["id"] == self.current_id), None)
            self.load(entry)
            if entry is None:
                self._say("This agent profile is no longer available.", "#ffb17a")

    def save(self):
        try:
            data = profiles.normalize(self.values())
            if self.current_id is None:
                self.current_id, self.stamp = self.store.create(data)
            else:
                self.stamp = self.store.save(self.current_id, data, self.stamp)
        except (OSError, ValueError) as exc:
            self._error(exc)
            return False
        self.load(dict(id=self.current_id, stamp=self.stamp, profile=data))
        if self.refresh():
            self._say("Profile saved.", "#92d8bd")
        return True

    def _error(self, exc):
        self._say(str(exc), "#f28e86")
        self.reload_button.setVisible(isinstance(exc, profiles.Conflict))

    def confirm_delete(self):
        box = W.QMessageBox(W.QMessageBox.Question, "Delete agent profile?",
                            f"Delete “{self.saved['name']}” from this project?",
                            W.QMessageBox.Yes | W.QMessageBox.Cancel, self)
        box.setTextFormat(Qt.PlainText)
        box.setDefaultButton(W.QMessageBox.Cancel)
        return box.exec() == W.QMessageBox.Yes

    def delete(self):
        if self.current_id is None or not self.confirm_delete():
            return
        try:
            self.store.delete(self.current_id, self.stamp)
        except (OSError, ValueError) as exc:
            self._error(exc)
            return
        self.load()
        if self.refresh():
            self._say("Profile deleted.", "#92d8bd")

    def accept(self):
        try:
            data = profiles.normalize(self.values())
            if data["provider"] == "device" and not device.available():
                raise ValueError("Set up the on-device model or select another provider.")
        except ValueError as exc:
            self._error(exc)
            return
        self.profile = data
        super().accept()

    def reject(self):
        if not self.dirty() or self.confirm_discard():
            super().reject()
