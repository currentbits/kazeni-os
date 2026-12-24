"""Review local Tailscale candidates and open the normal peer registration form."""
from html import escape
from time import monotonic

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from . import discovery, workers
from .studio_style import ACCENT, MINT, MUTED
from .workers_panel import RegisterDialog

REFRESH_MS = 20_000
STALE_SECONDS = REFRESH_MS / 1000 + discovery.TIMEOUT + 5
STYLE = """
QDialog#workerDiscovery {background:#131a1c}
QLabel#discoveryTitle {font-size:25px; font-weight:750}
QLabel#discoveryDetail {color:#b4c6c3}
QLabel#discoveryError {color:#ffb586}
QFrame#discoveryEmpty, QTreeWidget#discoveredWorkers {
    background:#151f21; border:1px solid #293638; border-radius:8px;
}
QTreeWidget#discoveredWorkers {alternate-background-color:#192426; outline:none}
QTreeWidget#discoveredWorkers:focus {border-color:#92d8bd}
QTreeWidget#discoveredWorkers::item {padding:6px; border-bottom:1px solid #253234}
QTreeWidget#discoveredWorkers::item:selected {background:#29423e; color:#fff9ed}
QTreeWidget#discoveredWorkers QHeaderView::section {
    background:#1b282a; color:#c0cfcb; border:none; border-bottom:1px solid #334446;
    padding:7px; font-size:12px; font-weight:700;
}
"""


def _label(text="", name="discoveryDetail"):
    label = W.QLabel(text, objectName=name)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    return label


class DiscoveryDialog(W.QDialog):
    registered = C.Signal(str)

    def __init__(self, parent, mission):
        super().__init__(parent, objectName="workerDiscovery")
        self.mission = mission
        self.process = None
        self.review = None
        self.candidates = []
        self.updated = None
        self.issue = ""
        self.setWindowTitle("Discover workers")
        self.resize(744, 472)
        self.setMinimumSize(580, 398)
        self.setStyleSheet(STYLE)

        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(12)
        layout.addWidget(_label("Discover workers", "discoveryTitle"))
        layout.addWidget(_label(f"Find devices tagged {discovery.TAG} in this computer’s Tailscale device list."))

        controls = W.QHBoxLayout()
        self.summary = _label()
        controls.addWidget(self.summary, 1)
        self.refresh_button = W.QPushButton("Refresh now", clicked=self.refresh, autoDefault=False)
        controls.addWidget(self.refresh_button)
        layout.addLayout(controls)

        self.pages = W.QStackedWidget()
        layout.addWidget(self.pages, 1)
        self.table = W.QTreeWidget(objectName="discoveredWorkers", rootIsDecorated=False,
                                  alternatingRowColors=True, uniformRowHeights=True)
        self.table.setAccessibleName("Discovered Tailscale workers")
        self.table.setHeaderLabels(["Device", "Tailscale IPv4", "Tailnet status"])
        header = self.table.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, W.QHeaderView.Stretch)
        header.setSectionResizeMode(1, W.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, W.QHeaderView.ResizeToContents)
        self.table.currentItemChanged.connect(self.update_action)
        self.table.itemActivated.connect(self.open_registration)
        self.pages.addWidget(self.table)

        empty_page = W.QFrame(objectName="discoveryEmpty")
        empty_layout = W.QVBoxLayout(empty_page)
        self.empty = _label()
        self.empty.setAlignment(Qt.AlignCenter)
        empty_layout.addWidget(self.empty)
        self.pages.addWidget(empty_page)

        self.notice = _label("Get the worker’s public certificate and verify its SHA-256 fingerprint "
                             "with the worker owner before registering.")
        layout.addWidget(self.notice)
        self.error = _label(name="discoveryError")
        self.error.hide()
        layout.addWidget(self.error)
        footer = W.QHBoxLayout()
        footer.addStretch()
        close = W.QPushButton("Close", clicked=self.reject, autoDefault=False)
        footer.addWidget(close)
        self.register_button = W.QPushButton("Review registration…", objectName="primary",
                                             clicked=self.open_registration, autoDefault=False, enabled=False)
        footer.addWidget(self.register_button)
        layout.addLayout(footer)
        self.setTabOrder(self.refresh_button, self.table)
        self.setTabOrder(self.table, self.register_button)
        self.setTabOrder(self.register_button, close)
        G.QShortcut(G.QKeySequence.Refresh, self, activated=self.refresh_button.click)

        self.timer = C.QTimer(self, interval=REFRESH_MS, singleShot=True)
        self.timer.timeout.connect(self.refresh)
        self.deadline = C.QTimer(self, interval=discovery.TIMEOUT * 1000, singleShot=True)
        self.deadline.timeout.connect(lambda: self.finish(issue=discovery.TIMED_OUT))

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def hideEvent(self, event):
        self.timer.stop()
        self.deadline.stop()
        self.stop_process()
        self.candidates = []
        self.updated = None
        self.issue = ""
        if self.review is not None:
            self.review.reject()
        super().hideEvent(event)

    def refresh(self):
        if not self.isVisible() or self.process is not None:
            return
        self.timer.stop()
        self.output = bytearray()
        process = self.process = C.QProcess(self)
        process.setStandardInputFile(C.QProcess.nullDevice())
        process.setStandardErrorFile(C.QProcess.nullDevice())
        process.readyReadStandardOutput.connect(lambda: self.read_output(process))
        process.finished.connect(lambda code, status: self.process_finished(process, code, status))
        process.errorOccurred.connect(lambda error: self.process_error(process, error))
        self.deadline.start()
        self.refresh_button.setEnabled(False)
        self.render()
        process.start(discovery.COMMAND[0], list(discovery.COMMAND[1:]))

    def read_output(self, process):
        if self.process is not process:
            return
        self.output.extend(process.readAllStandardOutput().data())
        if len(self.output) > discovery.MAX_STATUS:
            self.finish(issue=discovery.TOO_LARGE)

    def process_finished(self, process, code, status):
        if self.process is not process:
            return
        self.read_output(process)
        if self.process is not process:
            return
        if code != 0 or status != C.QProcess.NormalExit:
            self.finish(issue=discovery.UNAVAILABLE)
            return
        try:
            candidates = discovery.parse_status(self.output)
        except ValueError as exc:
            self.finish(issue=str(exc))
        else:
            self.finish(candidates=candidates)

    def process_error(self, process, error):
        if self.process is process and error == C.QProcess.FailedToStart:
            self.finish(issue=discovery.NOT_INSTALLED)

    def stop_process(self):
        process, self.process = self.process, None
        if process is not None:
            if process.state() != C.QProcess.NotRunning:
                # Defer deletion until Qt reaps the killed child.
                process.finished.connect(process.deleteLater)
                process.kill()
            else:
                process.deleteLater()

    def finish(self, *, candidates=None, issue=""):
        self.deadline.stop()
        self.stop_process()
        self.output.clear()
        self.issue = issue
        if candidates is not None:
            self.candidates = candidates
            self.updated = monotonic()
        self.render()
        self.refresh_button.setEnabled(True)
        if self.isVisible():
            self.timer.start()

    def is_fresh(self):
        return (self.updated is not None and not self.issue
                and monotonic() - self.updated < STALE_SECONDS)

    def render(self):
        selected = self.selected()
        key = (selected.peer_id, selected.address) if selected else None
        fresh = self.is_fresh()
        count = len(self.candidates)
        refresh_note = "Reading local Tailscale status…" if self.process is not None else "Refreshes every 20 seconds while open"
        self.summary.setText(refresh_note if not count else
                             f"{count} candidate{'s' if count != 1 else ''} · {refresh_note}")
        if count:
            self.pages.setCurrentWidget(self.table)
        else:
            message = "Looking for tagged devices…" if self.process is not None else "No tagged devices found"
            self.empty.setText("Tailscale status unavailable" if self.issue else message)
            self.pages.setCurrentIndex(1)
        self.error.setText(self.issue + (" Previously seen devices are marked stale." if count else "")
                           if self.issue else "")
        self.error.setVisible(bool(self.issue))
        scroll = self.table.verticalScrollBar().value()
        with C.QSignalBlocker(self.table):
            self.table.clear()
            for candidate in self.candidates:
                state = candidate.status if fresh else "Stale"
                item = W.QTreeWidgetItem([candidate.name, candidate.address, state])
                item.setData(0, Qt.UserRole, candidate)
                item.setForeground(2, G.QColor(MINT if state == "Online" else
                                              ACCENT if state in ("Stale", "Expired") else MUTED))
                item.setToolTip(0, "<qt>" + escape(candidate.name) + "</qt>")
                if candidate.last_seen:
                    item.setToolTip(2, f"Last seen by Tailscale {candidate.last_seen}")
                self.table.addTopLevelItem(item)
                if key == (candidate.peer_id, candidate.address):
                    self.table.setCurrentItem(item)
            self.table.verticalScrollBar().setValue(scroll)
        self.update_action()

    def selected(self):
        item = self.table.currentItem()
        return item.data(0, Qt.UserRole) if item else None

    def update_action(self, *_):
        selected = self.selected()
        self.register_button.setEnabled(self.review is None and self.is_fresh() and
                                        selected is not None and selected.status == "Online")

    def open_registration(self, *_):
        self.update_action()
        if not self.register_button.isEnabled():
            return
        candidate = self.selected()
        dialog = self.review = RegisterDialog(self)
        dialog.setWindowTitle("Verify worker registration")
        dialog.name.setText(candidate.registration_name)
        dialog.address.setText(candidate.address)
        dialog.address.setReadOnly(True)
        for box in dialog.scopes.values():
            box.setEnabled(False)
        register = dialog.findChild(W.QDialogButtonBox).button(W.QDialogButtonBox.Ok)

        def update_register():
            register.setEnabled(all(field.text().strip() for field in
                                    (dialog.name, dialog.certificate, dialog.fingerprint)))

        for field in (dialog.name, dialog.certificate, dialog.fingerprint):
            field.textChanged.connect(update_register)
        update_register()
        dialog.finished.connect(lambda result: self.save_registration(candidate, result))
        self.update_action()
        dialog.open()

    def save_registration(self, candidate, result):
        dialog, self.review = self.review, None
        dialog.deleteLater()
        self.update_action()
        if result != W.QDialog.Accepted or not self.isVisible():
            return
        if not self.is_fresh() or not any(
                row.peer_id == candidate.peer_id and row.address == candidate.address and row.status == "Online"
                for row in self.candidates):
            W.QMessageBox.warning(self, "Discovery changed", "Refresh Tailscale status and select the worker again.")
            return
        values = dialog.values()
        try:
            workers.register(self.mission, values["name"], values["certificate"],
                             values["fingerprint"], address=candidate.address, port=values["port"])
        except (OSError, ValueError, LookupError) as exc:
            W.QMessageBox.warning(self, "Registration failed", str(exc))
            return
        self.notice.setText(f"Registered {values['name']}. Verify another worker or close discovery.")
        self.registered.emit(values["name"])
