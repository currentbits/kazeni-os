"""Owner review of an exported patch before it leaves for a different worker."""
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from . import agent_dispatch, remote_handoff, workers
from .mission_ui import Job, button, column, label, row
from .review import ReviewPane


class HandoffDialog(W.QDialog):
    def __init__(self, parent, mission, review, targets):
        super().__init__(parent)
        self.mission, self.job, self.result_record = mission, None, None
        self.record = record = review["record"]
        self.checked = None
        self.setWindowTitle("Hand off a patch")
        self.resize(960, min(770, self.screen().availableGeometry().height() - 48))
        layout = column(self, 18, gap=8)
        layout.addLayout(row(label("Hand off a patch", "heading"), None,
                             label(f"{record['source_worker']}   ·   {record['commit'][:12]}", "project")))
        layout.addWidget(label("Review the changes. The next worker receives this patch and your instructions. "
                               "Its agent starts in a fresh VM at the original commit.", "muted", True))
        self.diff = ReviewPane()
        self.diff.set_patch(review["patch"])
        layout.addWidget(self.diff, 1)
        digest = label("Patch SHA-256   " + record["patch"]["sha256"], "muted", True)
        digest.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(digest)
        self.target = W.QComboBox()
        self.target.setAccessibleName("Receiving worker")
        self.target.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        for name, destination in targets.items():
            if destination[0] != record["source_fingerprint"]:
                self.target.addItem(name, destination)
        self.check = button("Check worker", self.probe)
        picker = row(label("Send to", "caption"), self.target, self.check)
        picker.setStretch(1, 1)
        layout.addLayout(picker)
        self.identity = label("", "muted", True)
        self.identity.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.identity)
        self.title = W.QLineEdit(placeholderText="Session title (optional)", maxLength=agent_dispatch.TITLE_CHARS)
        self.title.setAccessibleName("Successor title")
        self.title.setText(record.get("title") or "")
        layout.addWidget(self.title)
        self.prompt = W.QPlainTextEdit(placeholderText="What should the next agent check or change?", objectName="brief")
        self.prompt.setAccessibleName("Successor instructions")
        self.prompt.setMaximumHeight(94)
        self.prompt.setPlainText(record.get("prompt") or "")
        layout.addWidget(self.prompt)
        self.note = label("", "muted", True)
        self.back = button("Back", self.reject)
        self.send = button("Send patch and task", self.submit, "primary")
        for control in (self.check, self.send, self.back):
            control.setAutoDefault(False)
        layout.addLayout(row(self.note, None, self.back, self.send))
        self.prompt.textChanged.connect(self.update_buttons)
        self.target.currentIndexChanged.connect(self.changed)
        self.changed()

    def changed(self):
        self.checked = None
        destination = self.target.currentData()
        if destination:
            pin, (host, port, _) = destination
            self.identity.setText(f"{host}:{port}   ·   SHA-256   {pin}")
            self.note.setText("Check the recipient’s grant and capacity.")
        else:
            self.identity.setText("Register a different worker to continue.")
        self.update_buttons()

    def update_buttons(self):
        idle = self.job is None
        for widget in (self.target, self.title, self.prompt, self.back):
            widget.setEnabled(idle)
        self.check.setEnabled(idle and bool(self.target.currentData()))
        prompt = self.prompt.toPlainText().strip()
        self.send.setEnabled(idle and self.checked is not None and
                             self.checked == (self.target.currentText(), self.target.currentData())
                             and 0 < len(prompt.encode()) <= remote_handoff.PROMPT_BYTES)

    def start(self, action, work):
        self.job = Job(action, work)
        self.job.signals.done.connect(self.completed, Qt.QueuedConnection)
        self.update_buttons()
        C.QThreadPool.globalInstance().start(self.job)

    def probe(self):
        name, destination = self.target.currentText(), self.target.currentData()
        self.checked = None
        self.note.setText("Checking worker…")
        self.start("check", lambda: remote_handoff.capacity(
            self.mission, self.record["id"], [name], expected={name: destination})[0])

    def submit(self):
        if not self.send.isEnabled():
            return
        name, destination = self.checked
        title, prompt = self.title.text().strip(), self.prompt.toPlainText().strip()
        self.note.setText("Sending the reviewed patch…")

        def send():
            try:
                return remote_handoff.submit(self.mission, self.record["id"], [name], title=title, prompt=prompt,
                                             expected={name: destination}, reviewed_sha256=self.record["patch"]["sha256"])
            except agent_dispatch.Ambiguous:
                return remote_handoff.load(self.mission, self.record["id"])
        self.start("submit", send)

    @C.Slot(object, object, object)
    def completed(self, action, result, error):
        self.job = self.checked = None
        if error is not None:
            self.note.setText(workers.display_text(error, 260))
        elif action == "submit":
            self.result_record = result
            self.accept()
            return
        elif result["eligible"]:
            self.checked = (self.target.currentText(), self.target.currentData())
            self.note.setText("Ready   ·   " + workers.display_text(result["model"], 80))
        else:
            self.note.setText(workers.display_text(result["reason"]))
        self.update_buttons()

    def reject(self):
        if self.job is None:
            super().reject()
