"""Guided, owner-confirmed setup for one agent in the current Git project."""

import os
import shutil
import subprocess

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from . import agent, device, providers, vault, vm
from .controller import ROOT, git_env
from .model_picker import HOSTED, MODELS

STAGES = ("Host", "Model", "Task", "Review")
PROVIDERS = {"device": "On device", "local": "Local API", **HOSTED}
SAMPLES = {
    "Map the project": (
        "Inspect the top-level files and README. Summarize the project structure and point to "
        "the main entry points. Leave the checkout unchanged."
    ),
    "Find the test commands": (
        "Read the project documentation and test configuration. Report which commands a developer "
        "should run to test the project, and identify any prerequisites. Leave the checkout unchanged."
    ),
}
DISCLOSURE = {
    "device": "The on-device model reads the task and guest command results on this host.",
    "local": "The local server receives the task and guest command results, which can include code. "
             "The server can forward requests.",
    "openai": "OpenAI receives the task and guest command results, which can include code. "
              "API usage can incur charges.",
    "anthropic": "Anthropic receives the task and guest command results, which can include code. "
                 "API usage can incur charges.",
}
STYLE = """
QDialog#firstAgent { background:#131a1c }
QWidget#firstAgentPage, QScrollArea#firstAgentScroll { background:#131a1c; border:0 }
QWidget#firstAgentHeader { background:#28231f; border:1px solid #49372b; border-radius:12px }
QLabel#firstAgentTitle { font-size:25px; font-weight:800 }
QLabel#firstAgentStep { color:#99aaab; font-size:13px; font-weight:650 }
QLabel#firstAgentStep[current="true"] { color:#ffb586 }
QWidget#firstAgentCard { background:#192325; border:1px solid #293739; border-radius:8px }
QLabel#firstAgentGood { color:#92d8bd }
QLabel#firstAgentProblem { color:#f8a69e }
QCheckBox#wizardConsent { spacing:9px; color:#f7f2e7 }
QPlainTextEdit#firstAgentText {
    background:#0e1517; color:#f7f2e7; border:1px solid #334043; border-radius:8px; padding:9px
}
QPlainTextEdit#firstAgentText:focus { border-color:#9caca8 }
"""


def _label(text="", name="", *, wrap=True):
    return W.QLabel(text, objectName=name, wordWrap=wrap, textFormat=Qt.PlainText)


def _column(widget, margin=0, spacing=10):
    layout = W.QVBoxLayout(widget)
    layout.setContentsMargins(margin, margin, margin, margin)
    layout.setSpacing(spacing)
    return layout


def _button(text, slot, name=""):
    button = W.QPushButton(text, objectName=name, autoDefault=False)
    button.clicked.connect(slot)
    return button


def _host_checks(mission):
    """Inspect the prerequisites through the same paths the worker uses."""
    try:
        firmware = all(os.access(path, os.R_OK) for path in vm.find_firmware())
    except (ValueError, OSError):
        firmware = False
    try:
        subprocess.run(["git", "-C", mission.repo, "rev-parse", "--verify", "HEAD^{commit}"],
                       env=git_env(), timeout=10, check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
        commit = True
    except (OSError, subprocess.SubprocessError):
        commit = False
    return [
        ("Project commit", commit, "Make an initial Git commit in this repository."),
        ("Guest image", mission.image.is_file() and os.access(mission.image, os.R_OK),
         "Build the guest image with make iso or reopen Mission Control with a readable ISO."),
        ("KVM access", os.access("/dev/kvm", os.R_OK | os.W_OK),
         "Enable virtualization and give your login account read/write access to /dev/kvm."),
        ("QEMU", bool(shutil.which("qemu-system-x86_64", path=os.defpath)),
         "Install qemu-system-x86_64 in the system executable path."),
        ("UEFI firmware", firmware, "Install OVMF or set OVMF_CODE and OVMF_VARS before reopening."),
    ]


class _ReadSignals(C.QObject):
    finished = C.Signal(object, object)


class _Read(C.QRunnable):
    """Keep local probes and optional vault reads off the GUI thread."""

    def __init__(self, token, work):
        super().__init__()
        self.token, self.work = token, work
        self.signals = _ReadSignals()

    def run(self):
        try:
            result = self.work()
        except (ValueError, OSError, subprocess.SubprocessError, providers.ProviderError):
            # External program output and exception text may contain sensitive data.
            result = None
        self.signals.finished.emit(self.token, result)


class FirstAgent(W.QDialog):
    """Collect arguments for Mission Control's existing agent launch."""

    def __init__(self, parent, mission):
        super().__init__(parent, objectName="firstAgent")
        self.setWindowTitle("Your first agent")
        self.setStyleSheet(STYLE)
        self.mission = mission
        self.settings = {}
        self.title = ""
        self.lease = 0
        self._connection = {}
        self._ready = False
        self._lookup = 0
        self._checking_key = False
        self._scan = 0
        self._pages = []
        self._focus = []
        self.steps = []

        geometry = self.screen().availableGeometry()
        self.resize(min(640, geometry.width() - 24), min(592, geometry.height() - 48))
        layout = _column(self, 16, 11)
        header = W.QWidget(objectName="firstAgentHeader")
        head = W.QHBoxLayout(header)
        head.setContentsMargins(14, 8, 14, 8)
        head.setSpacing(12)
        kitsu = _label()
        sprite = G.QPixmap(str(ROOT / "design/assets/fox.webp"))
        if not sprite.isNull():
            kitsu.setPixmap(sprite.copy(0, 0, sprite.width() // 2, sprite.height() // 2)
                            .scaled(52, 52, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            kitsu.setAccessibleName("Kitsu")
            head.addWidget(kitsu)
        titles = W.QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(_label("Your first agent", "firstAgentTitle"))
        titles.addWidget(_label(mission.repo.name, "muted"))
        head.addLayout(titles, 1)
        layout.addWidget(header)

        path = W.QHBoxLayout()
        path.setSpacing(6)
        for stage in STAGES:
            marker = _label(stage, "firstAgentStep", wrap=False)
            path.addWidget(marker, 1)
            self.steps.append(marker)
        layout.addLayout(path)

        self.stack = W.QStackedWidget()
        layout.addWidget(self.stack, 1)
        self._host_page()
        self._model_page()
        self._task_page()
        self._review_page()

        self.problem = _label(name="firstAgentProblem")
        self.problem.setAccessibleName("Action required")
        self.problem.hide()
        layout.addWidget(self.problem)

        footer = W.QHBoxLayout()
        self.cancel = _button("Cancel", self.reject)
        self.back = _button("&Back", self._back)
        self.next = _button("&Continue", self._advance, "primary")
        self.next.setMinimumWidth(128)
        footer.addWidget(self.cancel)
        footer.addStretch()
        footer.addWidget(self.back)
        footer.addWidget(self.next)
        layout.addLayout(footer)
        self._show_stage(0)
        self._check_host()

    def _page(self, heading, intro):
        scroll = W.QScrollArea(widgetResizable=True, frameShape=W.QFrame.NoFrame,
                               objectName="firstAgentScroll")
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFocusPolicy(Qt.NoFocus)
        contents = W.QWidget(objectName="firstAgentPage")
        layout = _column(contents, 5)
        layout.addWidget(_label(heading, "heading"))
        layout.addWidget(_label(intro, "muted"))
        scroll.setWidget(contents)
        self.stack.addWidget(scroll)
        self._pages.append(scroll)
        return layout

    def _host_page(self):
        layout = self._page("Check this computer",
                            "These checks confirm the requirements for a temporary Linux desktop.")
        card = W.QWidget(objectName="firstAgentCard")
        checks = _column(card, 11, 6)
        self.host_checks = []
        for _ in range(5):
            item = _label()
            item.hide()
            self.host_checks.append(item)
            checks.addWidget(item)
        self.host_status = _label("Checking the project and VM requirements…", "muted")
        checks.addWidget(self.host_status)
        layout.addWidget(card)
        self.recheck = _button("&Check again", self._check_host)
        layout.addWidget(self.recheck, alignment=Qt.AlignLeft)
        layout.addStretch()
        self._focus.append(self.recheck)

    def _model_page(self):
        layout = self._page("Connect a model",
                            "Choose where the agent’s model runs and tell Kazeni how to reach it.")
        form = W.QFormLayout()
        form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(W.QFormLayout.WrapLongRows)
        form.setVerticalSpacing(9)
        self.provider = W.QComboBox()
        for provider, name in PROVIDERS.items():
            self.provider.addItem(name, provider)
        self.provider.setCurrentIndex(self.provider.findData("device" if device.available() else "local"))
        form.addRow("&Provider", self.provider)
        self.model = W.QComboBox()
        self.model.setInsertPolicy(W.QComboBox.NoInsert)
        self.model.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.model.setMinimumContentsLength(12)
        form.addRow("Model &ID", self.model)
        self.endpoint = W.QLineEdit(os.environ.get("KAZENI_MODEL_URL", providers.DEFAULT_ENDPOINT))
        form.addRow("Base &URL", self.endpoint)
        self.key = W.QLineEdit(echoMode=W.QLineEdit.Password, maxLength=vault.MAX_TOKEN)
        self.key.setClearButtonEnabled(True)
        self.key.setInputMethodHints(Qt.ImhSensitiveData | Qt.ImhNoPredictiveText | Qt.ImhNoAutoUppercase)
        form.addRow("API &key", self.key)
        layout.addLayout(form)

        self.discover = _button("&Find models", self._discover)
        layout.addWidget(self.discover, alignment=Qt.AlignLeft)
        self.manage_models = _button("Model &setup…", self._manage_models)
        layout.addWidget(self.manage_models, alignment=Qt.AlignLeft)
        self.connection_help = _label(name="muted")
        layout.addWidget(self.connection_help)
        self.connection_status = _label(name="firstAgentGood")
        self.connection_status.hide()
        layout.addWidget(self.connection_status)
        layout.addStretch()
        self._focus.append(self.provider)
        self.model_form = form
        self.provider.currentIndexChanged.connect(self._configure_model)
        self.endpoint.textChanged.connect(self._new_endpoint)
        self.model.editTextChanged.connect(self._invalidate_key)
        self.key.textChanged.connect(self._invalidate_key)
        self._configure_model()

    def _task_page(self):
        layout = self._page("Give the agent a task",
                            "Pick a sample or describe a small task and how to verify it.")
        samples = W.QComboBox()
        samples.addItem("Choose a sample…")
        samples.addItems(SAMPLES)
        samples.setAccessibleName("Sample tasks")
        layout.addWidget(samples)
        self.prompt = W.QPlainTextEdit(objectName="firstAgentText",
                                       placeholderText="Inspect the project and summarize what you find.")
        self.prompt.setAccessibleName("Agent task")
        self.prompt.setFixedHeight(104)
        layout.addWidget(self.prompt)
        samples.activated.connect(lambda index: self.prompt.setPlainText(SAMPLES[samples.itemText(index)])
                                  if index else None)
        form = W.QFormLayout()
        form.setRowWrapPolicy(W.QFormLayout.WrapLongRows)
        self.turns = W.QSpinBox(minimum=1, maximum=40, value=8)
        self.minutes = W.QSpinBox(minimum=1, maximum=60, value=15, suffix=" min")
        form.addRow("Maximum model &turns", self.turns)
        form.addRow("Ses&sion time limit", self.minutes)
        layout.addLayout(form)
        layout.addWidget(_label("The timer includes queueing and startup. Model retries count as turns.",
                                "muted"))
        layout.addStretch()
        self._focus.append(self.prompt)

    def _review_page(self):
        layout = self._page("Review before launch", "Check the task, budget and what the model can read.")
        card = W.QWidget(objectName="firstAgentCard")
        summary = _column(card, 11, 5)
        self.review_project = _label()
        self.review_model = _label()
        self.review_budget = _label(name="muted")
        for item in (self.review_project, self.review_model, self.review_budget):
            summary.addWidget(item)
        layout.addWidget(card)
        self.review_prompt = W.QPlainTextEdit(objectName="firstAgentText", readOnly=True)
        self.review_prompt.setAccessibleName("Task to send")
        self.review_prompt.setFixedHeight(76)
        layout.addWidget(self.review_prompt)
        self.review_disclosure = _label()
        layout.addWidget(self.review_disclosure)
        self.consent = W.QCheckBox("I approve this &launch", objectName="wizardConsent")
        self.consent.toggled.connect(self._navigation)
        layout.addWidget(self.consent)
        layout.addStretch()
        self._pages[-1].setAccessibleName("Review task and data access")
        self._focus.append(self._pages[-1])

    def _navigation(self):
        stage = self.stack.currentIndex()
        enabled = (self._ready, not self._checking_key, True, self.consent.isChecked())[stage]
        self.next.setEnabled(enabled)
        self.next.setDefault(enabled and stage != 3)

    def _show_stage(self, stage):
        self.stack.setCurrentIndex(stage)
        for index, marker in enumerate(self.steps):
            marker.setProperty("current", index == stage)
            marker.style().unpolish(marker)
            marker.style().polish(marker)
        self._pages[stage].verticalScrollBar().setValue(0)
        self.back.setVisible(stage > 0)
        self.problem.hide()
        self.next.setText("&Launch agent" if stage == 3 else "&Review" if stage == 2 else "&Continue")
        self._navigation()
        self._focus[stage].setFocus()

    def _error(self, text):
        self.problem.setText(text)
        self.problem.show()

    def _read(self, token, work, callback):
        job = _Read(token, work)
        job.signals.finished.connect(callback, Qt.QueuedConnection)
        C.QThreadPool.globalInstance().start(job)

    def _check_host(self):
        self._ready = False
        self._navigation()
        self.recheck.setEnabled(False)
        for item in self.host_checks:
            item.hide()
        self.host_status.setText("Checking the project and VM requirements…")
        self.host_status.show()
        mission = self.mission
        self._read(None, lambda: _host_checks(mission), self._host_checked)

    @C.Slot(object, object)
    def _host_checked(self, _token, checks):
        self.recheck.setEnabled(True)
        if checks is None:
            self.host_status.setText("Host checks failed. Check access to the project and run the checks again.")
        else:
            self.host_status.hide()
            for item, (name, ready, action) in zip(self.host_checks, checks, strict=True):
                item.setText(f"{name} · Ready" if ready else f"{name} · {action}")
                item.setObjectName("firstAgentGood" if ready else "firstAgentProblem")
                item.style().unpolish(item)
                item.style().polish(item)
                item.show()
            self._ready = all(ready for _, ready, _ in checks)
        self._navigation()
        if self._ready and self.stack.currentIndex() == 0:
            self.next.setFocus()

    def _configure_model(self):
        provider = self.provider.currentData()
        local = provider == "local"
        self.key.clear()
        self.model_form.setRowVisible(self.endpoint, local)
        self.model_form.setRowVisible(self.key, provider in HOSTED)
        self.discover.setVisible(local)
        self.model.clear()
        self.model.setEditable(provider != "device")
        self.model.addItems(MODELS[provider])
        if self.model.isEditable():
            self.model.clearEditText()
            self.model.lineEdit().setMaxLength(256)
            self.model.lineEdit().setPlaceholderText("Enter the API model ID")
        if provider == "device":
            text = ("Kazeni starts the model when the agent runs." if device.available() else
                    "Install the optional bundle through Model setup, or choose another provider.")
        elif local:
            text = "Start a tool-capable OpenAI-compatible server on this computer, then find or enter its model ID."
        else:
            text = (f"Enter a key for this session, or leave it empty to use {provider.upper()}_API_KEY "
                    "or the Kazeni vault. Kazeni checks the provider when the agent runs.")
            self.key.setPlaceholderText("Use environment or vault if empty")
        self.connection_help.setText(text)
        self._reset_discovery()

    def _manage_models(self):
        from .model_manager import LocalModelManager

        dialog = LocalModelManager(self)
        accepted = dialog.exec()
        selection = dialog.selection
        dialog.deleteLater()
        if accepted and selection:
            self.provider.setCurrentIndex(self.provider.findData(selection["provider"]))
            if selection["provider"] == "local":
                self.endpoint.setText(selection["endpoint"])
                self.model.setEditText(selection["model"])
        if self.provider.currentData() == "device":
            self._configure_model()

    def _invalidate_key(self):
        self._lookup += 1
        self._checking_key = False
        if self.stack.currentIndex() == 1:
            self.problem.hide()
            self._navigation()

    def _new_endpoint(self):
        previous = self.model.currentText()
        selected = self.model.findText(previous) >= 0
        if self.provider.currentData() == "local":
            self.model.clear()
            if not selected:
                self.model.setEditText(previous)
        self._reset_discovery()

    def _reset_discovery(self):
        self._invalidate_key()
        self._scan += 1
        self.discover.setEnabled(True)
        self.discover.setText("&Find models")
        self.connection_status.hide()

    def _discover(self):
        endpoint = self.endpoint.text().strip()
        try:
            providers.validate("local", "probe", endpoint=endpoint)
        except ValueError as exc:
            self._error(str(exc))
            self.endpoint.setFocus()
            return
        self.problem.hide()
        self.connection_status.hide()
        self._scan += 1
        self.discover.setDisabled(True)
        self.discover.setText("Finding models…")
        self._read(self._scan, lambda: providers.local_models(endpoint), self._found)

    @C.Slot(object, object)
    def _found(self, token, models):
        if token != self._scan:
            return
        self.discover.setEnabled(True)
        self.discover.setText("&Find models")
        if self.stack.currentIndex() != 1:
            return
        if not models:
            self._error("No models found. Start the server, check the loopback URL and try again, "
                        "or enter a model ID manually.")
            return
        previous = self.model.currentText().strip()
        self.model.clear()
        self.model.addItems(models)
        if previous:
            self.model.setEditText(previous)
        self.connection_status.setText("Found one model." if len(models) == 1 else f"Found {len(models)} models.")
        self.connection_status.show()

    def _connect_model(self):
        provider = self.provider.currentData()
        settings = dict(provider=provider, model=self.model.currentText().strip())
        if provider == "local":
            settings["endpoint"] = self.endpoint.text().strip()
        if provider not in HOSTED:
            self._finish_connection(settings)
            return
        if not settings["model"]:
            self._error("Enter the provider’s exact API model ID.")
            self.model.setFocus()
            return
        key = self.key.text() or os.environ.get(provider.upper() + "_API_KEY", "")
        if key:
            self._finish_connection(dict(settings, key=key))
            return
        state_dir = self.mission.state_dir
        self._lookup += 1
        self._checking_key = True
        self._navigation()
        self._error("Looking for a key in the Kazeni vault…")
        self._read(self._lookup, lambda: vault.lookup(provider, state_dir), self._key_found)

    @C.Slot(object, object)
    def _key_found(self, token, key):
        if token != self._lookup or self.stack.currentIndex() != 1:
            return
        self._checking_key = False
        self._navigation()
        provider = self.provider.currentData()
        if not key:
            env = provider.upper() + "_API_KEY"
            text = "Could not read the Kazeni vault. " if key is None else ""
            self._error(f"{text}Enter an API key here or set {env} before reopening Mission Control.")
            self.key.setFocus()
            return
        self._finish_connection(dict(provider=provider, model=self.model.currentText().strip(), key=key))

    def _finish_connection(self, settings):
        try:
            agent.validate("First agent", **settings)
        except ValueError as exc:
            self._error(str(exc))
            return
        self._connection = settings
        self._reset_discovery()
        self._show_stage(2)

    def _launch_settings(self):
        return dict(self._connection, prompt=self.prompt.toPlainText().strip(), limit=self.turns.value())

    def _review(self):
        settings = self._launch_settings()
        try:
            agent.validate(**settings)
        except ValueError as exc:
            self._error(str(exc))
            self.prompt.setFocus()
            return
        provider = settings["provider"]
        self.review_project.setText(f"{self.mission.repo.name} · Committed HEAD at launch")
        self.review_model.setText(f"{PROVIDERS[provider]} · {settings['model']}")
        if provider == "local":
            self.review_model.setText(f"{self.review_model.text()}\n{settings['endpoint']}")
        self.review_budget.setText(f"Up to {self.turns.value()} model turns · {self.minutes.value()} min")
        self.review_prompt.setPlainText(settings["prompt"])
        self.review_disclosure.setText(
            DISCLOSURE[provider] + " The agent can run commands in the temporary checkout. "
            "Kazeni saves task activity on this host for review."
        )
        self.consent.setChecked(False)
        self._show_stage(3)

    def _back(self):
        stage = self.stack.currentIndex()
        if stage == 1:
            self._reset_discovery()
        if stage == 2:
            self._connection.clear()
        if stage == 3:
            self.consent.setChecked(False)
        if stage:
            self._show_stage(stage - 1)

    def _advance(self):
        stage = self.stack.currentIndex()
        if stage == 0 and self._ready:
            self._show_stage(1)
        elif stage == 1 and not self._checking_key:
            self._connect_model()
        elif stage == 2:
            self._review()
        elif stage == 3:
            self.accept()

    def accept(self):
        if self.stack.currentIndex() != 3 or not self.consent.isChecked():
            return
        settings = self._launch_settings()
        try:
            agent.validate(**settings)
        except ValueError as exc:
            self._error(str(exc))
            return
        self.settings = settings
        self.title = settings["prompt"].splitlines()[0][:64]
        self.lease = self.minutes.value() * 60
        super().accept()

    def done(self, result):
        self._lookup += 1
        self._scan += 1
        self._connection.clear()
        self.key.clear()
        super().done(result)
