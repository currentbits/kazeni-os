"""Guided owner approval for one project's compute pool."""
from functools import partial

from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from . import agent_dispatch, compute_pool, providers, worker_health
from .mission_ui import Job, button, column, label, row


def _enable(mission, policy):
    # Recheck remote terms before consuming the exact pending review. The
    # enable API checks HEAD and registrations again under its approval lock.
    expected = compute_pool._destinations(policy)
    current = compute_pool._probe(mission, expected, policy["commit"]) if expected else []
    if len(current) != len(expected):
        raise ValueError("The reviewed workers did not report all required terms.")
    for sample, reviewed in zip(current, policy["workers"]):
        name = reviewed["worker"]
        if sample["stale"]:
            raise ValueError(f"{name} returned a stale capacity sample.")
        if not sample["compatible"]:
            raise ValueError(f"{name} cannot be approved: {sample['reason']}")
        if compute_pool._terms(sample) != reviewed:
            raise ValueError(f"{name} reported changed worker or model terms.")
    return compute_pool.enable(mission, policy["review"])


def _describe(mission, policy):
    lines = [f"Project\n{str(mission.repo)!r}", f"Full commit\n{policy['commit']}"]
    local = policy["local"]
    destinations = policy["workers"]
    if local:
        lines.append("Placement\n" + ("Try this computer first, then approved workers when busy."
                                         if destinations else "Run on this computer only."))
        lines.append("This computer\n" + _model_terms(local))
    else:
        lines.append("Remote capacity previews only. Submission requires an approved controller model.")
    for index, worker in enumerate(destinations, 1):
        host, port, loopback = worker["endpoint"]
        lines.append(f"Worker preference {index} · {worker['worker']}\n"
                     f"Address  {host} (port {port})"
                     f"{' · Loopback allowed' if loopback else ''}\n"
                     f"Certificate SHA-256  {worker['fingerprint']}\n"
                     f"Grant SHA-256  {worker['grant_sha256']}\n"
                     f"Pool protocol  {worker['pool_version']}\n"
                     f"{_model_terms(worker)}\n"
                     f"Concurrent agents  {worker['max_agents']}")
    return "\n\n".join(lines)


def _model_terms(terms):
    return (f"Provider  {terms['provider']}\nModel  {terms['model']!r}\n"
            f"Model destination  {terms['model_destination']}\n"
            f"Turn limit  {terms['max_turns']}\nLease  {terms['lease']} seconds")


class PoolSetupDialog(W.QDialog):
    enabled = C.Signal(object)

    def __init__(self, parent, mission):
        super().__init__(parent)
        self.mission = mission
        self.job = self.policy = None
        self.setWindowTitle("Set up compute pool")
        self.resize(550, 630)
        layout = column(self, 14, 8)
        self.pages = W.QStackedWidget()
        layout.addWidget(self.pages, 1)

        scroll = W.QScrollArea(widgetResizable=True, frameShape=W.QFrame.NoFrame)
        form = W.QWidget(objectName="main")
        fields = column(form, 8, 8)
        scroll.setWidget(form)
        self.pages.addWidget(scroll)
        fields.addWidget(label("Placement", "heading"))
        self.mode = W.QComboBox()
        self.mode.setAccessibleName("Placement")
        self.mode.addItem("Local only", "local")
        self.mode.addItem("Use approved workers when busy", "remote")
        self.mode.addItem("Preview approved workers only", "preview")
        fields.addWidget(self.mode)

        self.worker_group = W.QWidget()
        ordered = column(self.worker_group, gap=5)
        ordered.addWidget(label("Choose workers in preference order. The worker owner must grant "
                                "access to this project and commit.", "muted", wrap=True))
        self.choices = W.QComboBox()
        self.choices.setAccessibleName("Registered worker")
        self.choices.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.add = button("Add worker", self.add_worker)
        ordered.addLayout(row(self.choices, self.add))
        self.selected = W.QListWidget()
        self.selected.setStyleSheet("""
            QListWidget { background:#0e1517; color:#cfe0da; border:1px solid #334043; border-radius:8px }
            QListWidget:focus { border-color:#9caca8 }
            QListWidget::item { padding:3px 8px }
            QListWidget::item:selected { background:#234038; color:#b8f3da }
        """)
        self.selected.setAccessibleName("Worker preference order")
        self.selected.setFixedHeight(100)
        ordered.addWidget(self.selected)
        self.up = button("Move up", partial(self.move_worker, -1))
        self.down = button("Move down", partial(self.move_worker, 1))
        self.remove = button("Remove", self.remove_worker)
        ordered.addLayout(row(self.up, self.down, self.remove, None))
        self.registration_note = label("", "muted", wrap=True)
        ordered.addWidget(self.registration_note)
        fields.addWidget(self.worker_group)

        self.model_group = W.QWidget()
        models = W.QFormLayout(self.model_group)
        models.setRowWrapPolicy(W.QFormLayout.WrapLongRows)
        self.provider = W.QComboBox()
        for name, value in (("Local API", "local"), ("On-device", "device"),
                            ("OpenAI", "openai"), ("Anthropic", "anthropic")):
            self.provider.addItem(name, value)
        models.addRow("&Controller provider", self.provider)
        self.model = W.QLineEdit(placeholderText="Exact model identifier")
        models.addRow("&Model", self.model)
        self.endpoint = W.QLineEdit(providers.DEFAULT_ENDPOINT)
        models.addRow("&Local API endpoint", self.endpoint)
        self.turns = W.QSpinBox(minimum=1, maximum=agent_dispatch.MAX_TURNS, value=16)
        models.addRow("&Maximum model turns", self.turns)
        self.lease = W.QSpinBox(minimum=agent_dispatch.MIN_LEASE, maximum=agent_dispatch.MAX_LEASE,
                                value=3600, suffix=" seconds")
        models.addRow("&Lease", self.lease)
        fields.addWidget(self.model_group)
        fields.addStretch()

        review_page = W.QWidget()
        review_layout = column(review_page, gap=7)
        review_layout.addWidget(label("Review pool approval", "heading"))
        review_layout.addWidget(label(
            "Review checks project identity and worker capacity. A later submission can send "
            "the prompt and committed project content to a selected worker and its model provider. "
            "Uncommitted files stay here. Loopback model addresses refer to the computer running the model. "
            "Cloud providers may charge for use.", "muted", wrap=True))
        self.details = W.QPlainTextEdit(objectName="code", readOnly=True, tabChangesFocus=True)
        self.details.setAccessibleName("Exact project, commit, worker and model terms")
        review_layout.addWidget(self.details, 1)
        self.pages.addWidget(review_page)

        self.note = label("", "muted", wrap=True)
        self.note.setTextFormat(Qt.PlainText)
        layout.addWidget(self.note)
        self.close_button = button("Close", self.reject)
        self.back = button("Edit setup", self.edit_setup)
        self.review_button = button("Review setup", self.review, "primary")
        self.enable_button = button("Enable pool", self.enable, "primary")
        layout.addLayout(row(None, self.close_button, self.back, self.review_button, self.enable_button))
        for control in self.findChildren(W.QPushButton):
            control.setAutoDefault(False)

        self.mode.currentIndexChanged.connect(self.update_controls)
        self.provider.currentIndexChanged.connect(self.update_controls)
        self.choices.currentIndexChanged.connect(self.update_controls)
        self.selected.currentRowChanged.connect(self.update_controls)
        self.model.textChanged.connect(self.update_controls)
        self.start("load", "Reading registered workers and project approval…", self.load)

    def load(self):
        registered = worker_health.registrations(self.mission)
        try:
            policy = compute_pool.status(self.mission)
        except (OSError, ValueError, LookupError) as exc:
            return registered, {}, str(exc)
        return registered, policy, ""

    def update_controls(self, *_):
        idle = self.job is None
        editing = self.pages.currentIndex() == 0
        remote = self.mode.currentData() != "local"
        capacity_only = self.mode.currentData() == "preview"
        provider = self.provider.currentData()
        self.worker_group.setVisible(remote)
        self.model_group.setVisible(not capacity_only)
        self.model_group.layout().setRowVisible(self.model, provider != "device")
        self.model_group.layout().setRowVisible(self.endpoint, provider == "local")
        count = self.selected.count()
        position = self.selected.currentRow()
        self.add.setEnabled(count < compute_pool.MAX_WORKERS and self.choices.currentIndex() >= 0
                            and not self.selected.findItems(self.choices.currentText(), Qt.MatchExactly))
        self.up.setEnabled(position > 0)
        self.down.setEnabled(0 <= position < count - 1)
        self.remove.setEnabled(position >= 0)
        self.pages.setEnabled(idle)
        self.back.setVisible(not editing)
        self.review_button.setVisible(editing)
        self.enable_button.setVisible(not editing)
        self.close_button.setEnabled(idle)
        self.back.setEnabled(idle)
        self.review_button.setEnabled(idle and (not remote or count > 0) and
                                      (capacity_only or provider == "device" or bool(self.model.text().strip())))
        self.enable_button.setEnabled(idle and self.policy is not None)

    def add_worker(self):
        self.selected.addItem(self.choices.currentText())
        self.selected.setCurrentRow(self.selected.count() - 1)
        self.update_controls()

    def move_worker(self, offset):
        index = self.selected.currentRow()
        item = self.selected.takeItem(index)
        self.selected.insertItem(index + offset, item)
        self.selected.setCurrentRow(index + offset)

    def remove_worker(self):
        self.selected.takeItem(self.selected.currentRow())
        self.update_controls()

    def start(self, action, message, work):
        self.note.setText(message)
        self.job = Job(action, work)
        self.job.signals.done.connect(self.completed, Qt.QueuedConnection)
        self.update_controls()
        C.QThreadPool.globalInstance().start(self.job)

    def review(self):
        if not self.review_button.isEnabled() or self.pages.currentIndex() != 0:
            return
        names = [] if self.mode.currentData() == "local" else [
            self.selected.item(index).text() for index in range(self.selected.count())
        ]
        provider = self.provider.currentData()
        model = self.model.text().strip()
        if provider == "device":
            from .agent import device

            model = device.MODEL
        self.start("review", "Checking the commit and selected worker grants…", partial(
            compute_pool.review, self.mission, names,
            local_model=None if self.mode.currentData() == "preview" else model, provider=provider,
            endpoint=self.endpoint.text().strip() if provider == "local" else providers.DEFAULT_ENDPOINT,
            max_turns=self.turns.value(), lease=self.lease.value()))

    def edit_setup(self):
        self.policy = None
        self.pages.setCurrentIndex(0)
        self.note.clear()
        self.update_controls()
        self.mode.setFocus()

    def enable(self):
        if self.enable_button.isEnabled() and self.pages.currentIndex() == 1:
            self.start("enable", "Verifying the reviewed terms and enabling the pool…",
                       partial(_enable, self.mission, self.policy))

    def reject(self):
        if self.job is None:
            super().reject()

    @C.Slot(object, object, object)
    def completed(self, action, result, error):
        self.job = None
        self.note.clear()
        if error is not None:
            if action == "enable":
                self.edit_setup()
            guidance = {
                "load": "Close setup and reopen it to retry reading registrations.",
                "review": "Check the model terms or ask the worker owner to verify the matching checkout and grant.",
                "enable": "Review the setup again before enabling.",
            }[action]
            self.note.setText(f"{error}\n{guidance}")
        elif action == "load":
            registered, active, problem = result
            self.choices.addItems(sorted(registered))
            self.registration_note.setText(
                "Register a worker in Mission Control before selecting remote placement." if not registered else
                "Preference order breaks ties after resource fit and free slots.")
            local = active.get("local")
            chosen = [worker["worker"] for worker in active.get("workers", []) if worker["worker"] in registered]
            if chosen:
                self.selected.addItems(chosen)
                self.selected.setCurrentRow(0)
                self.mode.setCurrentIndex(self.mode.findData("remote" if local else "preview"))
            if local:
                self.provider.setCurrentIndex(self.provider.findData(local["provider"]))
                self.model.setText(local["model"])
                if local["provider"] == "local":
                    self.endpoint.setText(local["model_destination"])
                self.turns.setValue(local["max_turns"])
                self.lease.setValue(local["lease"])
            self.note.setText(problem)
        elif action == "review":
            self.policy = result
            self.details.setPlainText(_describe(self.mission, result))
            self.pages.setCurrentIndex(1)
        elif action == "enable":
            self.enabled.emit(result)
            self.accept()
            return
        self.update_controls()
        if self.policy is not None:
            self.details.setFocus()
