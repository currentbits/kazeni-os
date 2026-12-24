"""Publish a saved version or compare a worker's copy before pulling it."""
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from . import workspace_sync as sync, workers, workspaces
from .dispatch_panel import confirm
from .mission_ui import Job, button, column, label, row


def picker(name):
    widget = W.QComboBox()
    widget.setAccessibleName(name)
    widget.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
    widget.setMinimumContentsLength(12)
    return widget


def notes(name):
    view = W.QPlainTextEdit(readOnly=True, placeholderText=name)
    view.setAccessibleName(name)
    return view


class WorkspaceSync(W.QDialog):
    def __init__(self, parent, mission):
        super().__init__(parent)
        self.mission, self.job, self.review = mission, None, None
        self.setWindowTitle("Sync workspaces")
        self.resize(790, 540)
        self.setStyleSheet("""
            QPlainTextEdit {background:#0f1719; border:1px solid #2c3d40; border-radius:9px;
                            padding:10px; selection-background-color:#294743}
            QLabel#pin {font-family:monospace; color:#99c9b9; font-size:12px}
        """)
        layout = column(self, 22)
        layout.addLayout(row(label("Sync workspaces", "heading"), None,
                             label(self.fontMetrics().elidedText(mission.repo.name, Qt.ElideMiddle, 250), "muted")))
        self.tabs = W.QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.notice = label("", "muted", True)
        self.done_button = button("Close", self.reject)
        layout.addLayout(row(self.notice, None, self.done_button))
        self.peers = sync.registrations(mission)
        self.worker, self.controller = picker("Worker"), picker("Controller")
        for name, info in self.peers.items():
            (self.worker if info["address"] else self.controller).addItem(name)
        self.receive_page()
        self.share_page()
        if not self.worker.count() and self.controller.count():
            self.tabs.setCurrentIndex(1)
        for b in self.findChildren(W.QPushButton):
            b.setAutoDefault(False)
            b.setSizePolicy(W.QSizePolicy.Fixed, W.QSizePolicy.Fixed)
        self.tabs.currentChanged.connect(self.notice.clear)

    def page(self, name):
        page = W.QWidget()
        self.tabs.addTab(page, name)
        return column(page, 12)

    def receive_page(self):
        layout = self.page("From a worker")
        self.fetch = button("Find workspaces", self.find)
        layout.addLayout(row(self.worker, self.fetch))
        self.worker_pin = label("", "pin")
        layout.addWidget(self.worker_pin)
        self.incoming = picker("Published workspace")
        self.incoming.setPlaceholderText("Choose a published workspace")
        self.compare = button("Compare copies", self.compare_copies)
        layout.addLayout(row(self.incoming, self.compare))
        self.here, self.there = label("This computer", "caption"), label("Worker", "caption")
        self.local_notes, self.remote_notes = notes("Saved local notes"), notes("Published notes")
        columns = W.QGridLayout()
        for i, (caption, view) in enumerate(((self.here, self.local_notes), (self.there, self.remote_notes))):
            caption.setWordWrap(True)
            columns.addWidget(caption, 0, i)
            columns.addWidget(view, 1, i)
            columns.setColumnStretch(i, 1)
        layout.addLayout(columns, 1)
        self.pull = button("Save local copy", self.save, "primary")
        self.change = label("", "muted", True)
        layout.addLayout(row(self.change, self.pull))
        self.worker.currentIndexChanged.connect(self.worker_changed)
        self.incoming.currentIndexChanged.connect(self.reset)
        self.worker_changed()

    def worker_changed(self):
        name = self.worker.currentText()
        self.incoming.clear()
        self.worker_pin.setText(self.peers[name]["fingerprint"] if name else "Set up an outbound worker in Workers.")
        self.fetch.setEnabled(bool(name))
        self.reset()

    def reset(self):
        self.review = None
        self.pull.setEnabled(False)
        self.compare.setEnabled(bool(self.incoming.currentData()))
        self.here.setText("This computer")
        self.there.setText("Worker")
        self.local_notes.clear()
        self.remote_notes.clear()
        self.notice.clear()
        self.change.setText("Compare the saved name and notes before importing. Sessions and files stay on their hosts.")

    def find(self):
        name = self.worker.currentText()
        self.incoming.clear()
        self.reset()

        def found(rows):
            for item in rows:
                self.incoming.addItem(item["name"], item["id"])
            if rows:
                self.incoming.setCurrentIndex(0)
            else:
                self.notice.setText("No current versions. Ask the worker owner to publish a saved workspace.")

        self.start(lambda: sync.available(self.mission, name, expected=self.peers[name]), found)

    def compare_copies(self):
        name, key = self.worker.currentText(), self.incoming.currentData()
        self.reset()

        def display(review):
            self.review = review
            local, remote = review["local"], review["remote"]
            if local:
                self.here.setText("Local   ·   " + local["name"])
                self.local_notes.setPlainText(local["memory"])
            else:
                self.here.setText("New local workspace")
            self.there.setText(name + "   ·   " + remote["name"])
            self.remote_notes.setPlainText(remote["memory"])
            same = local and all(local[k] == remote[k] for k in ("name", "memory"))
            self.pull.setText("Replace local copy…" if local else "Save local copy")
            self.pull.setEnabled(not same)
            self.change.setText("Both copies match." if same else
                                "The saved name and notes differ. Review both before replacing the local copy."
                                if local else "Save these notes to a new workspace. Check the text before using it with an agent.")

        self.start(lambda: sync.preview(self.mission, name, key, expected=self.peers[name]), display)

    def save(self):
        review = self.review
        if not review:
            return
        if review["local"] and not confirm(self, "Replace saved workspace?",
                                          "This replaces the saved name and notes on this computer. "
                                          "Local changes to these fields will be lost.", "Replace local copy"):
            return

        def saved(record):
            self.reset()
            self.refresh_local()
            self.notice.setText(f"Saved {record['name']} on this computer.")

        self.start(lambda: sync.pull(self.mission, review["worker"], review["remote"]["id"], review["token"]), saved)

    def share_page(self):
        layout = self.page("Share with a controller")
        self.outgoing = picker("Local workspace")
        layout.addLayout(row(self.controller, self.outgoing))
        self.controller_pin = label("", "pin")
        layout.addWidget(self.controller_pin)
        layout.addWidget(label("Share only this saved name and these notes. Editing the workspace ends access to "
                               "this version. The controller can keep copies it has already downloaded.", "muted", True))
        self.published_notes = notes("Save notes in Workspaces to preview them here.")
        layout.addWidget(self.published_notes, 1)
        self.status = label("", "muted", True)
        self.revoke = button("Stop sharing", self.stop_sharing)
        self.publish = button("Publish version…", self.share, "primary")
        layout.addLayout(row(self.status, self.revoke, self.publish))
        self.controller.currentIndexChanged.connect(self.refresh_local)
        self.outgoing.currentIndexChanged.connect(self.show_saved)
        self.refresh_local()

    def refresh_local(self):
        name = self.controller.currentText()
        self.controller_pin.setText(self.peers[name]["fingerprint"] if name else "Set up an inbound controller in Workers.")
        self.records = {w["id"]: w for w in workspaces.list_workspaces(self.mission)}
        key = self.outgoing.currentData()
        with C.QSignalBlocker(self.outgoing):
            self.outgoing.clear()
            for item in self.records.values():
                self.outgoing.addItem(item["name"], item["id"])
            for stale in self.peers.get(name, {}).get("published", {}).keys() - self.records.keys():
                self.outgoing.addItem("Deleted · " + stale[:10], stale)
            if key and self.outgoing.findData(key) >= 0:
                self.outgoing.setCurrentIndex(self.outgoing.findData(key))
        self.show_saved()

    def show_saved(self):
        name, key = self.controller.currentText(), self.outgoing.currentData()
        record = self.records.get(key)
        grant = self.peers.get(name, {}).get("published", {}).get(key)
        current = bool(record and grant and record["revision"] == grant["revision"])
        self.published_notes.setPlainText(record["memory"] if record else "")
        self.status.setText("Published" if current else "Version withdrawn after edits" if grant else
                            "Private" if record else "Create a workspace first.")
        self.publish.setEnabled(bool(name and record and not current))
        self.revoke.setEnabled(bool(grant))

    def share(self):
        name, key = self.controller.currentText(), self.outgoing.currentData()
        entry, record = self.peers[name], self.records[key]
        if not confirm(self, "Publish saved workspace?",
                       f"Allow {name} to download “{record['name']}” and its saved notes?\n\n{entry['fingerprint']}",
                       "Publish version"):
            return

        def publish():
            offer = sync.offer(self.mission, name, key)
            if (offer["workspace"] != record or offer["previous"] != entry["published"].get(key)
                    or any(entry[k] != value for k, value in offer["peer"].items())):
                raise workspaces.Conflict("The controller or workspace changed. Reopen workspace sync.")
            return sync.publish(self.mission, name, key, offer["token"])

        def published(grant):
            entry["published"][key] = grant
            self.show_saved()
            self.notice.setText(f"{name} can now download this version.")

        self.start(publish, published)

    def stop_sharing(self):
        name, key = self.controller.currentText(), self.outgoing.currentData()
        entry = self.peers[name]

        def stopped(_):
            del entry["published"][key]
            self.show_saved()
            self.notice.setText(f"Stopped sharing this workspace with {name}.")

        self.start(lambda: sync.unpublish(self.mission, name, key, expected=entry), stopped)

    def start(self, work, callback):
        if self.job:
            return
        self.tabs.setEnabled(False)
        self.done_button.setEnabled(False)
        self.notice.setText("Checking the saved version…")
        self.job = Job(None, work)
        self.callback = callback
        self.job.signals.done.connect(self.completed, Qt.QueuedConnection)
        C.QThreadPool.globalInstance().start(self.job)

    @C.Slot(object, object, object)
    def completed(self, _, result, error):
        self.job = None
        self.tabs.setEnabled(True)
        self.done_button.setEnabled(True)
        self.notice.clear()
        if error is not None:
            self.notice.setText(workers.display_text(error, 300))
        else:
            self.callback(result)

    def reject(self):
        if self.job is None:
            super().reject()
