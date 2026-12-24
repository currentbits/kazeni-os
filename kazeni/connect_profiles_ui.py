"""Mission Control tab for Kazeni Connect profiles (T3 Code and Solenta Studio MCP exports)."""
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from . import clients, connect_profiles as cp

STYLE = """
QWidget#connect-panel {background:#131a1c}
QFrame#connect-list {background:#151f21; border:1px solid #293638; border-radius:10px}
QListWidget#connect-items {background:transparent; border:none; outline:none}
QListWidget#connect-items::item {border-radius:7px; padding:8px 10px; margin:1px}
QListWidget#connect-items::item:selected {color:#ffd0ad; background:#2c3a3b}
QListWidget#connect-items::item:hover {background:#263437}
QListWidget#connect-ops {background:#10181a; border:1px solid #334043; border-radius:8px; outline:none; padding:4px}
QListWidget#connect-ops::item {padding:4px 6px}
QScrollArea#connect-scroll, QWidget#connect-form {background:#131a1c; border:none}
QLabel#section-title {color:#f7f2e7; font-weight:750; font-size:17px}
QLabel#connect-status {color:#92d8bd; font-size:13px}
QLabel#connect-status[error="true"] {color:#f28e86}
QFrame#connect-scope {background:#292520; border:1px solid #604b39; border-radius:9px}
QFrame#connect-scope QLabel {background:transparent; color:#f2d9c4; font-size:13px}
QCheckBox {spacing:9px}
QScrollBar:horizontal {height:8px; background:transparent}
QScrollBar::handle:horizontal {background:#394848; border-radius:4px; min-width:32px}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {width:0}
QWidget#connect-form QComboBox, QWidget#connect-form QLineEdit {padding:5px 10px}
QListWidget#connect-ops::item:checked {color:#92d8bd}
"""

NEW = "New profile"


def _badges(spec):
    tags = [tag for tag, on in (("write", spec["write"]), ("private", spec["private"]),
                                ("session", spec["session"])) if on]
    return " · ".join(tags)


class ProfilesPanel(W.QWidget):
    """Build, save, review, copy, export and handshake-test Studio MCP connection profiles.

    The panel never edits client settings, starts agents, stores credentials or changes
    grants. Copy and export use the saved profile only, so the owner reviews exactly
    what was stored.
    """

    def __init__(self, parent, mission):
        from .mission_ui import STYLE as BASE_STYLE, button, column, label, row

        super().__init__(parent, objectName="connect-panel")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(BASE_STYLE + STYLE)
        self.mission = mission
        self.rows = {}
        self.choices = {"operations": {"local": [], "remote": []}, "workers": []}
        self.current = None          # selected saved profile summary, or None for a new one
        self.exported = None         # export result for the selected, unedited profile
        self.dirty = False
        self.job = None
        self.closed = False
        self.loading = False
        self.reload_devices = False

        outer = W.QHBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(12)

        # Saved profiles.
        listing = W.QFrame(objectName="connect-list")
        listing.setFixedWidth(210)
        side = column(listing, 10, 8)
        side.addWidget(label("CONNECTIONS", "caption"))
        self.items = W.QListWidget(objectName="connect-items")
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.items.setTextElideMode(Qt.ElideRight)
        self.items.setUniformItemSizes(False)
        self.items.currentItemChanged.connect(self.selected)
        side.addWidget(self.items, 1)
        self.new_button = button("New profile", self.new_profile)
        side.addWidget(self.new_button)
        outer.addWidget(listing)

        # Form.
        scroll = W.QScrollArea(objectName="connect-scroll")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        form = W.QWidget(objectName="connect-form")
        scroll.setWidget(form)
        body = column(form, 0, 5)
        self.title = label(NEW, "section-title")
        body.addWidget(self.title)
        grid = W.QFormLayout()
        grid.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        self.name = W.QLineEdit(placeholderText="Review assistant")
        self.name.setMaxLength(cp.NAME_LIMIT)
        self.client = W.QComboBox()
        for key in clients.CLIENTS:
            self.client.addItem(clients.NAMES[key], key)
        self.target = W.QComboBox()
        self.target.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.session = W.QLineEdit(placeholderText="Optional session ID")
        self.session.setMaxLength(24)
        grid.addRow("Name", self.name)
        grid.addRow("Client", self.client)
        grid.addRow("Target", self.target)
        grid.addRow("Session", self.session)
        body.addLayout(grid)
        body.addWidget(label("OPERATIONS", "caption"))
        self.operations = W.QListWidget(objectName="connect-ops")
        self.operations.setMinimumHeight(120)
        self.operations.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body.addWidget(self.operations, 1)
        self.needs = label("", "muted", wrap=True)
        body.addWidget(self.needs)
        scope = W.QFrame(objectName="connect-scope")
        scope_layout = column(scope, 8, 4)
        self.allow_private = W.QCheckBox("Allow private reads")
        self.allow_private.setToolTip("Conversations, previews, diffs and other session content")
        self.allow_write = W.QCheckBox("Allow writes")
        self.allow_write.setToolTip("Replies, cancellation and other changes to project state")
        self.repin = W.QCheckBox("Re-pin current worker registration")
        self.repin.setToolTip("Trust the worker as it is registered now. Review the registration first.")
        scope_layout.addLayout(row(self.allow_private, self.allow_write, None))
        scope_layout.addWidget(self.repin)
        body.addWidget(scope)
        self.save_button = button("Save", self.save, "primary")
        self.delete_button = button("Delete", self.delete)
        editor = W.QVBoxLayout()
        editor.addWidget(scroll, 1)
        editor.addLayout(row(self.save_button, self.delete_button, None))
        outer.addLayout(editor, 3)

        # Reviewed export.
        review = W.QWidget()
        review.setMinimumWidth(280)
        right = column(review, 0, 8)
        right.addWidget(label("REVIEWED MCP SETTINGS", "caption"))
        self.preview = W.QPlainTextEdit(objectName="code", readOnly=True)
        self.preview.setLineWrapMode(W.QPlainTextEdit.NoWrap)
        self.preview.setPlaceholderText("Save a profile to review its exact client settings.")
        right.addWidget(self.preview, 1)
        self.where = label("", "muted", wrap=True)
        right.addWidget(self.where)
        self.copy_button = button("Copy JSON", self.copy)
        self.export_button = button("Export…", self.export)
        self.test_button = button("Test connection", self.test)
        self.test_button.setToolTip("Run the exported command, complete the MCP handshake and list tools. "
                                    "No tool is called.")
        right.addLayout(row(self.copy_button, self.export_button, self.test_button))
        self.status = label("", "connect-status", wrap=True)
        right.addWidget(self.status)
        outer.addWidget(review, 3)

        for signal in (self.name.textEdited, self.session.textEdited):
            signal.connect(self.edited)
        for widget in (self.client, self.target):
            widget.currentIndexChanged.connect(self.edited)
        self.target.currentIndexChanged.connect(self.fill_operations)
        for box in (self.allow_private, self.allow_write, self.repin):
            box.toggled.connect(self.edited)
        self.operations.itemChanged.connect(self.edited)
        self.new_profile()
        self.update_buttons()

    # -- async plumbing ------------------------------------------------------------

    def run(self, work, callback, message):
        from .mission_ui import Job

        if self.job is not None or self.closed:
            return False
        self.say(message)
        self.job = Job(None, work)
        self.job.signals.done.connect(lambda _, result, error: self.finished(callback, result, error),
                                      Qt.QueuedConnection)
        self.update_buttons()
        C.QThreadPool.globalInstance().start(self.job)
        return True

    def finished(self, callback, result, error):
        self.job = None
        if self.closed:
            return
        if error is not None:
            self.say(error, error=True)
        else:
            callback(result)
        self.update_buttons()
        if self.reload_devices and self.job is None:
            self.devices_changed()

    def devices_changed(self):
        # Adding a worker should not erase a partially completed form.
        self.reload_devices = self.job is not None
        if not self.reload_devices:
            if self.dirty:
                self.choices["workers"] = cp.workers(self.mission)
                self.fill_targets()
            else:
                self.refresh()

    def say(self, text, error=False):
        self.status.setProperty("error", bool(error))
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)
        self.status.setText(text)

    def update_buttons(self):
        busy = self.job is not None
        ready = self.exported is not None and not self.dirty and not busy
        self.save_button.setEnabled(not busy and (self.dirty or self.current is None))
        self.delete_button.setEnabled(not busy and self.current is not None)
        self.copy_button.setEnabled(ready)
        self.export_button.setEnabled(ready)
        self.test_button.setEnabled(ready)
        self.new_button.setEnabled(not busy)
        self.items.setEnabled(not busy)
        remote = self.target.currentData() not in (None, "local")
        self.repin.setVisible(remote and self.current is not None)

    # -- loading ---------------------------------------------------------------

    def refresh(self, select=None):
        """Reload saved profiles and worker choices without blocking the event thread."""
        if select is None and self.current is not None:
            select = self.current["id"]

        def work():
            return cp.list_profiles(self.mission), cp.choices(self.mission)

        def loaded(result):
            listing, self.choices = result
            self.show_profiles(listing, select)

        self.run(work, loaded, "Loading connection profiles…")

    def show_profiles(self, listing, select):
        self.rows = {row["id"]: row for row in listing["profiles"]}
        self.loading = True
        with C.QSignalBlocker(self.items):
            self.items.clear()
            for row_data in listing["profiles"]:
                where = "This computer" if row_data["target"] == "local" else row_data["target"]
                text = f"{row_data['name']}\n{clients.NAMES[row_data['client']]} · {where}"
                if row_data["stale"]:
                    text += " · re-pin needed"
                item = W.QListWidgetItem(text)
                item.setData(Qt.UserRole, row_data["id"])
                if row_data["stale"]:
                    item.setForeground(G.QColor("#f2b38b"))
                    item.setToolTip(row_data["stale_reason"])
                self.items.addItem(item)
        self.loading = False
        self.fill_targets()
        problems = listing.get("problems") or []
        if select in self.rows:
            for index in range(self.items.count()):
                if self.items.item(index).data(Qt.UserRole) == select:
                    self.items.setCurrentRow(index)
                    break
        else:
            self.new_profile()
            self.say(f"{len(problems)} profile file(s) could not be read and were skipped." if problems
                     else f"{len(self.rows)} saved profile(s).", error=bool(problems))

    def fill_targets(self, keep=None):
        keep = keep or self.target.currentData() or "local"
        with C.QSignalBlocker(self.target):
            self.target.clear()
            self.target.addItem("This computer", "local")
            for name in self.choices["workers"]:
                self.target.addItem(f"Worker · {name} (pinned)", name)
            if keep != "local" and self.target.findData(keep) < 0:
                self.target.addItem(f"Worker · {keep} (not registered)", keep)
            self.target.setCurrentIndex(max(0, self.target.findData(keep)))
        self.fill_operations()

    def fill_operations(self, *_):
        checked = set(self.checked_operations())
        target = "local" if self.target.currentData() in (None, "local") else "remote"
        with C.QSignalBlocker(self.operations):
            self.operations.clear()
            for spec in self.choices["operations"][target]:
                badges = _badges(spec)
                item = W.QListWidgetItem(spec["name"] + (f"   {badges}" if badges else ""))
                item.setData(Qt.UserRole, spec["name"])
                item.setData(Qt.UserRole + 1, spec)
                item.setToolTip(spec["description"])
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Checked if spec["name"] in checked else Qt.Unchecked)
                self.operations.addItem(item)
        self.show_needs()

    def checked_operations(self):
        return [self.operations.item(i).data(Qt.UserRole) for i in range(self.operations.count())
                if self.operations.item(i).checkState() == Qt.Checked]

    def show_needs(self):
        specs = [self.operations.item(i).data(Qt.UserRole + 1) for i in range(self.operations.count())
                 if self.operations.item(i).checkState() == Qt.Checked]
        needs = [text for text, on in (("private reads", any(s["private"] for s in specs)),
                                        ("writes", any(s["write"] for s in specs))) if on]
        self.needs.setText(f"{len(specs)} selected · needs " + " and ".join(needs) if needs
                           else f"{len(specs)} selected · read-only, non-private")

    # -- selection -------------------------------------------------------------

    def new_profile(self):
        self.current = None
        self.exported = None
        self.loading = True
        with C.QSignalBlocker(self.items):
            self.items.clearSelection()
            self.items.setCurrentRow(-1)
        self.title.setText(NEW)
        self.name.clear()
        self.session.clear()
        self.client.setCurrentIndex(0)
        for box in (self.allow_private, self.allow_write, self.repin):
            box.setChecked(False)
        self.fill_targets("local")
        for i in range(self.operations.count()):
            self.operations.item(i).setCheckState(Qt.Unchecked)
        self.preview.clear()
        self.where.clear()
        self.loading = False
        self.dirty = False
        self.show_needs()
        self.update_buttons()

    def selected(self, item, _previous=None):
        if item is None or self.loading:
            return
        data = self.rows.get(item.data(Qt.UserRole))
        if data is None:
            return
        self.current = data
        self.exported = None
        self.loading = True
        self.title.setText(data["name"])
        self.name.setText(data["name"])
        self.client.setCurrentIndex(max(0, self.client.findData(data["client"])))
        self.session.setText(data["session"] or "")
        self.allow_private.setChecked(data["allow_private"])
        self.allow_write.setChecked(data["allow_write"])
        self.repin.setChecked(False)
        with C.QSignalBlocker(self.operations):
            self.operations.clear()
        self.fill_targets(data["target"])
        chosen = set(data["operations"])
        with C.QSignalBlocker(self.operations):
            for i in range(self.operations.count()):
                entry = self.operations.item(i)
                entry.setCheckState(Qt.Checked if entry.data(Qt.UserRole) in chosen else Qt.Unchecked)
        self.show_needs()
        if chosen:
            first = next((self.operations.item(i) for i in range(self.operations.count())
                          if self.operations.item(i).checkState() == Qt.Checked), None)
            if first:
                self.operations.scrollToItem(first, W.QAbstractItemView.PositionAtTop)
        self.preview.clear()
        self.where.clear()
        self.loading = False
        self.dirty = False
        self.update_buttons()
        if data["stale"]:
            self.preview.setPlainText("")
            self.say(data["stale_reason"], error=True)
            return
        profile_id = data["id"]

        def shown(result):
            if self.current is None or self.current["id"] != profile_id:
                return
            if self.current["stamp"] != result["stamp"]:
                self.say("Profile changed. Refresh and review the new settings.", error=True)
                return
            self.exported = result
            self.preview.setPlainText(result["config"])
            self.where.setText(f"Paste into {result['client_name']} · {result['settings']}."
                               + "".join(f"\n⚠ {w}" for w in result["warnings"]))
            self.where.setToolTip(result["setup"])
            self.say("Review these settings before adding them to the client.")

        self.run(lambda: cp.export_profile(self.mission, profile_id), shown, "Rendering the saved settings…")

    def edited(self, *_):
        if self.loading:
            return
        self.show_needs()
        self.dirty = True
        self.update_buttons()

    # -- actions ---------------------------------------------------------------

    def form(self):
        profile = dict(name=self.name.text(), client=self.client.currentData(),
                       target=self.target.currentData() or "local", operations=self.checked_operations(),
                       allow_private=self.allow_private.isChecked(), allow_write=self.allow_write.isChecked())
        session = self.session.text().strip()
        if session:
            profile["session"] = session
        return profile

    def save(self):
        try:
            profile = cp.normalize(self.form())
        except ValueError as exc:
            self.say(str(exc), error=True)
            return
        profile_id = self.current["id"] if self.current else None
        stamp = self.current["stamp"] if self.current else None
        repin = self.repin.isVisible() and self.repin.isChecked()

        def saved(result):
            self.dirty = False
            self.current = None
            self.refresh(result["id"])

        self.run(lambda: cp.save_profile(self.mission, profile, profile_id, stamp, repin=repin), saved,
                 "Saving the profile…")

    def delete(self):
        if self.current is None:
            return
        data = self.current
        answer = W.QMessageBox.question(self, "Delete connection profile",
                                        f"Delete “{data['name']}”? Client settings you already pasted stay "
                                        "in that client until you remove them there.")
        if answer != W.QMessageBox.Yes:
            return

        def deleted(_):
            self.current = None
            self.refresh()

        self.run(lambda: cp.delete_profile(self.mission, data["id"], data["stamp"]), deleted, "Deleting…")

    def copy(self):
        if self.exported is None or self.dirty:
            return
        W.QApplication.clipboard().setText(self.exported["config"])
        self.say(f"Copied. Paste it into {self.exported['client_name']} yourself after reviewing it.")

    def export(self):
        if self.exported is None or self.dirty:
            return
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in self.exported["name"]).strip("-")
        path, _ = W.QFileDialog.getSaveFileName(self, "Export MCP settings", f"{safe or 'kazeni'}-mcp.json",
                                                "JSON (*.json)")
        if not path:
            return
        try:
            with open(path, "x", encoding="utf-8") as stream:
                stream.write(self.exported["config"] + "\n")
        except FileExistsError:
            self.say("That file already exists. Choose a new file name.", error=True)
        except OSError as exc:
            self.say(f"Could not write the file: {exc.strerror or exc}", error=True)
        else:
            self.say(f"Exported to {path}.")

    def test(self):
        if self.exported is None or self.dirty:
            return
        profile_id, stamp = self.exported["id"], self.exported["stamp"]

        def tested(result):
            missing = result["missing"]
            text = f"Handshake OK · {len(result['tools'])} tool(s) discovered: " + ", ".join(result["tools"])
            if missing:
                text += ". Not offered: " + ", ".join(missing) + " (check the worker grant or session)."
            self.say(text, error=bool(missing))

        self.run(lambda: cp.test_profile(self.mission, profile_id, stamp=stamp), tested,
                 "Starting the exported command and listing tools (no tools are called)…")

    def shutdown(self):
        """Stop delivering results; a running handshake ends on its own timeout."""
        self.closed = True
        if self.job is not None:
            try:
                self.job.signals.done.disconnect()
            except (RuntimeError, TypeError):
                pass
            self.job = None
