"""Owner-guided enrollment using the existing Kazeni peer registry."""
from dataclasses import dataclass
from functools import partial
from pathlib import Path
import re
import shlex
import sys

from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from . import discovery, peers, workers
from .controller import ROOT

STAGES = ("Connection", "Certificates", "Review", "Next steps")
STYLE = """
QDialog#workerSetup, QWidget#setupPage, QScrollArea#setupScroll {background:#131a1c; border:0}
QFrame#setupHeader {background:#243531; border:1px solid #3b514c; border-radius:12px}
QFrame#setupCard {background:#192325; border:1px solid #304244; border-radius:8px}
QLabel#setupTitle {font-size:25px; font-weight:800}
QLabel#setupStep {color:#b4c6c3; font-weight:650}
QLabel#setupStep[current="true"] {color:#ffb586}
QLabel#setupMessage {color:#b4c6c3}
QLabel#setupMessage[error="true"] {color:#ffb586}
"""


def _label(text="", name="muted"):
    return W.QLabel(text, objectName=name, wordWrap=True, textFormat=Qt.PlainText)


def _button(text, slot, name=""):
    return W.QPushButton(text, clicked=slot, objectName=name, autoDefault=False)


def _form(layout):
    card = W.QFrame(objectName="setupCard")
    form = W.QFormLayout(card)
    form.setRowWrapPolicy(W.QFormLayout.WrapLongRows)
    form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
    form.setVerticalSpacing(9)
    layout.addWidget(card)
    return form


@dataclass(frozen=True)
class _Registration:
    name: str
    certificate: Path
    fingerprint: str
    address: str | None
    port: int
    candidate: discovery.Candidate | None

    def verify_certificate(self):
        if not self.certificate.is_file():
            raise ValueError("Choose a public PEM certificate file.")
        if peers._certificate(self.certificate)[1] != self.fingerprint:
            raise ValueError("Peer certificate fingerprint does not match.")

    def register(self, mission):
        if self.candidate is not None and not any(
            row.peer_id == self.candidate.peer_id and row.address == self.address and row.status == "Online"
            for row in discovery.read_status()
        ):
            raise ValueError("The selected device changed or went offline. Go back to Connection and refresh.")
        # The registry checks the pin again when it reads the file to save it.
        if not self.certificate.is_file():
            raise ValueError("The public PEM certificate file is no longer available.")
        workers.register(mission, self.name, self.certificate, self.fingerprint,
                         address=self.address, port=self.port)

    def test_connection(self, mission):
        return workers.remote_status(mission, {
            "name": self.name, "kind": "worker", "fingerprint": self.fingerprint,
            "endpoint": (self.address, self.port, False),
        })


class _Signals(C.QObject):
    finished = C.Signal(object, object, str)


class _Job(C.QRunnable):
    def __init__(self, work):
        super().__init__()
        self.work = work
        self.signals = _Signals()

    def run(self):
        try:
            result = self.work()
        except (OSError, ValueError, LookupError) as exc:
            self.signals.finished.emit(self, None, workers.display_text(str(exc), 300) or "The setup action failed.")
        else:
            self.signals.finished.emit(self, result, "")


class WorkerSetup(W.QDialog):
    """Review a pinned registration for one project, then optionally test it."""

    registered = C.Signal(str)

    def __init__(self, parent, mission):
        super().__init__(parent, objectName="workerSetup")
        self.mission = mission
        self.draft = None
        self.job = None
        self.on_result = None
        self.saving = False
        self.suggested_name = ""
        self.setWindowTitle("Set up a worker")
        self.setStyleSheet(STYLE)
        geometry = self.screen().availableGeometry()
        self.resize(min(660, geometry.width() - 24), min(592, geometry.height() - 48))

        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 16)
        layout.setSpacing(12)
        header = W.QFrame(objectName="setupHeader")
        head = W.QVBoxLayout(header)
        head.setContentsMargins(14, 8, 14, 8)
        head.setSpacing(2)
        head.addWidget(_label("Set up a worker", "setupTitle"))
        head.addWidget(_label(str(mission.repo)))
        layout.addWidget(header)

        navigation = W.QHBoxLayout()
        self.steps = [_label(step, "setupStep") for step in STAGES]
        for marker in self.steps:
            navigation.addWidget(marker, 1)
        layout.addLayout(navigation)

        self.stack = W.QStackedWidget()
        layout.addWidget(self.stack, 1)
        self._connection_page()
        self._certificates_page()
        self._review_page()
        self._finish_page()

        self.message = _label(name="setupMessage")
        self.message.setAccessibleName("Setup status")
        layout.addWidget(self.message)
        footer = W.QHBoxLayout()
        self.cancel = _button("Cancel", self.reject)
        self.back = _button("&Back", self._back)
        self.next = _button("&Continue", self._advance, "primary")
        self.next.setMinimumWidth(146)
        footer.addWidget(self.cancel)
        footer.addStretch()
        footer.addWidget(self.back)
        footer.addWidget(self.next)
        layout.addLayout(footer)
        self._show_stage(0)

    def _page(self, heading, intro):
        scroll = W.QScrollArea(widgetResizable=True, frameShape=W.QFrame.NoFrame,
                               objectName="setupScroll")
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        contents = W.QWidget(objectName="setupPage")
        layout = W.QVBoxLayout(contents)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(10)
        layout.addWidget(_label(heading, "heading"))
        layout.addWidget(_label(intro))
        scroll.setWidget(contents)
        self.stack.addWidget(scroll)
        return layout

    def _connection_page(self):
        layout = self._page("Which computer are you setting up?",
                            "Both computers need Tailscale access to each other. "
                            "Each peer listener serves one project.")
        form = _form(layout)
        self.role = W.QComboBox()
        self.role.addItems(["Connect to a worker", "Allow a controller to connect here"])
        form.addRow("&Role", self.role)
        self.name = W.QLineEdit(placeholderText="build-worker", maxLength=63)
        form.addRow("Peer &name", self.name)

        self.worker_fields = W.QWidget()
        layout.addWidget(self.worker_fields)
        worker_layout = W.QVBoxLayout(self.worker_fields)
        worker_layout.setContentsMargins(0, 0, 0, 0)
        worker_form = _form(worker_layout)
        self.candidates = W.QComboBox()
        self.candidates.addItem("Enter an address manually")
        self.find = _button("Find tagged &workers", self._discover)
        candidates = W.QHBoxLayout()
        candidates.addWidget(self.candidates, 1)
        candidates.addWidget(self.find)
        discover_label = _label("&Endpoint")
        discover_label.setBuddy(self.candidates)
        worker_form.addRow(discover_label, candidates)
        self.inventory = _label(f"Find devices tagged {discovery.TAG} in the local Tailscale inventory.")
        worker_form.addRow(self.inventory)
        self.address = W.QLineEdit(placeholderText="100.64.10.1")
        self.port = W.QSpinBox(minimum=1, maximum=65535, value=peers.PORT)
        worker_form.addRow("Tailscale &IPv4", self.address)
        worker_form.addRow("Listener &port", self.port)
        self.inbound_info = _label("The controller receives permission to read this project’s session status. "
                                   "Set up its public certificate and pin on the next page.")
        layout.addWidget(self.inbound_info)
        self.inbound_info.hide()
        layout.addStretch()
        self.role.currentIndexChanged.connect(self._set_role)
        self.candidates.currentIndexChanged.connect(self._select_candidate)

    def _certificates_page(self):
        layout = self._page("Verify the other computer’s certificate",
                            "Get its public PEM certificate. Confirm its SHA-256 fingerprint separately "
                            "with its owner over a trusted channel, such as a call.")
        form = _form(layout)
        self.certificate = W.QLineEdit(placeholderText="Path to the public PEM certificate")
        certificate = W.QHBoxLayout()
        certificate.addWidget(self.certificate, 1)
        certificate.addWidget(_button("&Browse…", self._browse))
        file_label = _label("&Certificate")
        file_label.setBuddy(self.certificate)
        form.addRow(file_label, certificate)
        self.fingerprint = W.QLineEdit(placeholderText="Independently confirmed SHA-256 fingerprint")
        form.addRow("Confirmed &fingerprint", self.fingerprint)

        self.identity_card = W.QFrame(objectName="setupCard")
        identity = W.QVBoxLayout(self.identity_card)
        identity.addWidget(_label("This project’s public identity", "heading"))
        identity.addWidget(_label("Share the public PEM with the other owner. Confirm the fingerprint "
                                  "with them separately. Keep the private key in this project’s state directory."))
        self.identity = _button("Show &public identity", self._identity)
        self.identity.setSizePolicy(W.QSizePolicy.Fixed, W.QSizePolicy.Fixed)
        identity.addWidget(self.identity)

        self.identity_details = W.QWidget()
        details = W.QFormLayout(self.identity_details)
        details.setContentsMargins(0, 0, 0, 0)
        self.public_path = W.QLineEdit(readOnly=True, accessibleName="Public certificate path")
        self.public_pin = W.QLineEdit(readOnly=True, accessibleName="Project SHA-256 fingerprint")
        details.addRow("Public PEM path", self.public_path)
        details.addRow("SHA-256", self.public_pin)
        identity.addWidget(self.identity_details)
        self.identity_details.hide()

        layout.addWidget(self.identity_card)
        layout.addStretch()

    def _review_page(self):
        layout = self._page("Review this registration",
                            "Saving pins the certificate to this project’s peer registry.")
        form = _form(layout)
        self.review_name = _label()
        self.review_target = _label()
        self.review_pin = _label()
        self.review_pin.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        self.review_path = _label()
        form.addRow("Peer name", self.review_name)
        form.addRow("Connection", self.review_target)
        form.addRow("Public PEM path", self.review_path)
        form.addRow("Pinned SHA-256", self.review_pin)
        self.review_access = _label()
        form.addRow("Permissions", self.review_access)
        layout.addStretch()

    def _finish_page(self):
        self.finish_layout = self._page("Registration saved",
                                        "Mission Control lists this peer under Workers → Peers.")
        card = _form(self.finish_layout)
        self.saved = _label()
        self.next_steps = _label()
        self.grants = _label()
        self.serve = W.QLineEdit(readOnly=True, accessibleName="Worker listener command")
        self.test = _button("&Test connection", self._test)
        card.addRow("Peer", self.saved)
        card.addRow(self.next_steps)
        card.addRow(self.serve)
        card.addRow(self.test)
        card.addRow(self.grants)
        self.finish_layout.addStretch()

    def _set_role(self, index):
        self.worker_fields.setVisible(index == 0)
        self.inbound_info.setVisible(index != 0)
        self.name.setText(self.suggested_name if index == 0 else "")
        self.name.setPlaceholderText("build-worker" if index == 0 else "controller")
        self.certificate.clear()
        self.fingerprint.clear()
        self._status()

    def _select_candidate(self, _index):
        candidate = self.candidates.currentData()
        if self.name.text().strip() in ("", self.suggested_name):
            self.name.setText(candidate.registration_name if candidate else "")
        self.suggested_name = candidate.registration_name if candidate else ""
        if self.address.isReadOnly() or candidate:
            self.address.setText(candidate.address if candidate else "")
        self.address.setReadOnly(candidate is not None)
        self._status()

    def _discover(self):
        self._show_candidates([])
        self.inventory.setText("Choose a device from the local inventory or enter an address manually.")
        self._run(discovery.read_status, self._show_candidates, "Reading local Tailscale status…")

    def _show_candidates(self, rows):
        with C.QSignalBlocker(self.candidates):
            self.candidates.clear()
            self.candidates.addItem("Enter an address manually")
            for row in rows:
                self.candidates.addItem(f"{row.name} · {row.address} · {row.status}", row)
                self.candidates.model().item(self.candidates.count() - 1).setEnabled(row.status == "Online")
        self._select_candidate(0)
        self.inventory.setText("Choose an online device or enter an address manually."
                               if any(row.status == "Online" for row in rows)
                               else "No tagged devices are online. You can enter an address manually.")

    def _browse(self):
        path, _ = W.QFileDialog.getOpenFileName(self, "Choose public PEM certificate", "",
                                                "PEM certificates (*.pem *.crt);;All files (*)")
        if path:
            self.certificate.setText(path)

    def _identity(self):
        self._run(partial(peers.identity, self.mission), self._show_identity, "Preparing this project’s identity…")

    def _show_identity(self, identity):
        path, pin = identity
        self.public_path.setText(str(path))
        self.public_pin.setText(pin)
        self.public_path.setCursorPosition(0)
        self.public_pin.setCursorPosition(0)
        self.identity.hide()
        self.identity_details.show()
        self.public_path.setFocus()

    def _endpoint(self):
        if self.role.currentIndex() == 1:
            return None, None
        candidate = self.candidates.currentData()
        if candidate is not None:
            return candidate.address, candidate
        if not self.address.text().strip():
            raise ValueError("Enter the worker’s Tailscale IPv4 address or select a discovered device.")
        return peers._address(self.address.text().strip(), False), None

    def _advance(self):
        if self.job is not None:
            return
        stage = self.stack.currentIndex()
        try:
            if stage == 0:
                name = self.name.text().strip()
                if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}", name) or name.lower() == "local":
                    self.name.setFocus()
                    raise ValueError("Use a peer name other than local. Start with a letter or digit and use "
                                     "only letters, digits, hyphens or underscores.")
                self._endpoint()
                self._show_stage(1)
            elif stage == 1:
                if not self.certificate.text().strip():
                    self.certificate.setFocus()
                    raise ValueError("Choose the other computer’s public PEM certificate.")
                pin = self.fingerprint.text().strip().replace(":", "").lower()
                if not re.fullmatch(r"[0-9a-f]{64}", pin):
                    self.fingerprint.setFocus()
                    raise ValueError("Enter the SHA-256 fingerprint you confirmed with the other owner.")
                address, candidate = self._endpoint()
                certificate = Path(self.certificate.text().strip()).expanduser()
                self.draft = _Registration(self.name.text().strip(), certificate, pin,
                                           address, self.port.value(), candidate)
                self._run(self.draft.verify_certificate, self._show_review,
                          "Checking the certificate against its pin…")
            elif stage == 2:
                self.saving = True
                self._run(partial(self.draft.register, self.mission), self._show_saved,
                          "Saving the reviewed registration…")
            else:
                self.accept()
        except (OSError, ValueError, RuntimeError) as exc:
            self._status(str(exc), error=True)

    def _show_review(self, _result):
        draft = self.draft
        self.review_name.setText(draft.name)
        self.review_target.setText(f"{draft.address}:{draft.port}" if draft.address else "Inbound controller")
        self.review_pin.setText(draft.fingerprint)
        self.review_path.setText(str(draft.certificate))
        self.review_access.setText("The worker owner controls this controller’s access." if draft.address
                                   else "Status only · read session lists and state")
        self._show_stage(2)

    def _show_saved(self, _result):
        draft = self.draft
        outbound = draft.address is not None
        self.saved.setText(f"{draft.name} · {draft.address}:{draft.port}" if outbound
                           else f"{draft.name} · inbound · status only")
        self.next_steps.setText(
            "Ask the worker owner to register this project’s public identity and start its project listener "
            "on the port shown. Then test the pinned connection here."
            if outbound else
            "Share this project’s public identity and Tailscale IPv4 address with the controller owner. "
            "Start this project’s listener from a terminal when you are ready to accept connections.")
        if not outbound:
            command = (["kazeni"] if ROOT == Path("/opt/kazeni") else
                       ["env", f"PYTHONPATH={ROOT}", sys.executable, "-m", "kazeni"])
            command.extend(["--repo", str(self.mission.repo), "peers"])
            if self.mission.state_dir is not None:
                command.extend(["--state-dir", str(self.mission.state_dir)])
            self.serve.setText(shlex.join([*command, "serve", "--port", str(peers.PORT)]))
            self.serve.setCursorPosition(0)
        self.serve.setVisible(not outbound)
        self.test.setVisible(outbound)
        self.grants.setText("The worker owner can change desktop scopes in the peer registration. "
                            "Use peers grant-ci for CI, peers grant-agents for coding agents, "
                            "Kazeni Connect for individual Studio permissions, and "
                            "Workers → Shared models for shared inference.")
        self.finish_layout.insertWidget(3, self.identity_card)
        self._show_stage(3)
        self.registered.emit(draft.name)

    def _test(self):
        self._run(partial(self.draft.test_connection, self.mission), self._show_test,
                  "Testing the pinned connection…")

    def _show_test(self, result):
        self._status(f"Connected to {self.draft.name}. Project on worker · {result['repo']}")

    def _back(self):
        stage = self.stack.currentIndex()
        if self.job is None and 0 < stage < 3:
            self._show_stage(stage - 1)

    def _show_stage(self, stage):
        self.stack.setCurrentIndex(stage)
        for index, marker in enumerate(self.steps):
            marker.setProperty("current", index == stage)
            marker.style().polish(marker)
        self.cancel.setVisible(stage != 3)
        self.back.setVisible(0 < stage < 3)
        register = "&Register worker" if self.draft and self.draft.address else "&Register controller"
        self.next.setText(("&Continue", "&Review registration", register, "&Done")[stage])
        self._status()
        focus = (self.role, self.certificate, self.back, self.next)[stage]
        focus.setFocus()

    def _status(self, message="", *, error=False):
        self.message.setText(message)
        self.message.setVisible(bool(message))
        self.message.setProperty("error", error)
        self.message.style().polish(self.message)

    def _run(self, work, finished, message):
        if self.job is not None:
            return
        self.job = _Job(work)
        self.on_result = finished
        self.job.signals.finished.connect(self._receive, Qt.QueuedConnection)
        self._enable_controls(False)
        self._status(message)
        C.QThreadPool.globalInstance().start(self.job)

    def _enable_controls(self, enabled):
        self.stack.setEnabled(enabled)
        self.back.setEnabled(enabled)
        self.next.setEnabled(enabled)
        self.cancel.setEnabled(not self.saving)

    @C.Slot(object, object, str)
    def _receive(self, job, result, error):
        if self.job is not job:
            return
        self.job = None
        callback, self.on_result = self.on_result, None
        self.saving = False
        self._enable_controls(True)
        self._status(error, error=bool(error))
        if not error:
            callback(result)

    def reject(self):
        if self.saving:
            return
        self.job = None
        self.on_result = None
        self._enable_controls(True)
        super().reject()
