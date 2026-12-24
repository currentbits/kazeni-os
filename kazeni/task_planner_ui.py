"""Native task planning dialog for Mission Control and Studio."""
from functools import partial
from threading import Event

from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from . import agent_workflows as workflows, providers, task_planner


PROVIDERS = {"local": "Local API", "openai": "OpenAI", "anthropic": "Anthropic"}


class _Signals(C.QObject):
    ready = C.Signal(object, object, str)


class _Request(C.QRunnable):
    def __init__(self, work):
        super().__init__()
        self.work = work
        self.cancelled = Event()
        self.signals = _Signals()

    def run(self):
        if self.cancelled.is_set():
            return
        work, self.work = self.work, None
        try:
            result, error = work(), ""
        except (providers.ProviderError, ValueError) as exc:
            result, error = None, str(exc)
        except Exception:
            result, error = None, "Could not create the model draft."
        finally:
            del work
        if not self.cancelled.is_set():
            self.signals.ready.emit(self.cancelled, result, error)


class Planner(W.QDialog):
    """Return a validated draft in ``workflow`` on acceptance."""

    def __init__(self, parent, mission):
        super().__init__(parent, windowTitle="Plan a task")
        self.mission = mission
        self.workflow = None
        self.pending = None
        self.resize(580, 420)

        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(10)
        layout.addWidget(W.QLabel("Plan a task", objectName="heading"))
        self.inputs = W.QWidget()
        form = W.QFormLayout(self.inputs)
        form.setContentsMargins(0, 0, 0, 0)
        form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
        self.goal = W.QPlainTextEdit(
            placeholderText="Describe the change and how to verify it. Use a list for separate tasks.",
            accessibleName="Task goal", minimumHeight=96, objectName="code",
        )
        self.limit = W.QSpinBox(minimum=workflows.MIN_TURNS, maximum=workflows.MAX_TURNS,
                                value=workflows.DEFAULT_TURNS)
        self.minutes = W.QSpinBox(minimum=workflows.MIN_MINUTES, maximum=workflows.MAX_MINUTES,
                                  value=workflows.DEFAULT_MINUTES, suffix=" min")
        self.method = W.QComboBox()
        self.method.addItem("Offline split", False)
        self.method.addItem("Model-assisted", True)
        form.addRow("&Goal", self.goal)
        form.addRow("Total model &turns", self.limit)
        form.addRow("Shared &deadline", self.minutes)
        form.addRow("Planning &method", self.method)

        self.connection = W.QWidget()
        self.connection_form = W.QFormLayout(self.connection)
        self.connection_form.setContentsMargins(0, 0, 0, 0)
        self.connection_form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
        self.provider = W.QComboBox()
        for provider, title in PROVIDERS.items():
            self.provider.addItem(title, provider)
        self.model = W.QLineEdit(placeholderText="Enter the API model ID", maxLength=256)
        self.endpoint = W.QLineEdit(providers.DEFAULT_ENDPOINT)
        self.key = W.QLineEdit(echoMode=W.QLineEdit.Password, maxLength=4096,
                               inputMethodHints=Qt.ImhSensitiveData | Qt.ImhNoPredictiveText | Qt.ImhNoAutoUppercase)
        self.key.setClearButtonEnabled(True)
        self.connection_form.addRow("&Provider", self.provider)
        self.connection_form.addRow("Model &ID", self.model)
        self.connection_form.addRow("Base &URL", self.endpoint)
        self.connection_form.addRow("API &key", self.key)
        form.addRow(self.connection)
        layout.addWidget(self.inputs, 1)

        self.disclosure = W.QLabel(objectName="muted", wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self.disclosure)
        self.status = W.QLabel(wordWrap=True, textFormat=Qt.PlainText, accessibleName="Status")
        self.status.hide()
        layout.addWidget(self.status)
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.Cancel)
        self.generate = W.QPushButton(objectName="primary")
        buttons.addButton(self.generate, W.QDialogButtonBox.AcceptRole)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        for button in buttons.buttons():
            button.setAutoDefault(False)
        layout.addWidget(buttons)
        self.method.currentIndexChanged.connect(self.configure)
        self.provider.currentIndexChanged.connect(self.configure)
        self.configure()
        self.goal.setFocus()

    def configure(self):
        assisted = self.method.currentData()
        provider = self.provider.currentData()
        self.key.clear()
        self.connection.setVisible(assisted)
        self.connection_form.setRowVisible(self.endpoint, provider == "local")
        self.connection_form.setRowVisible(self.key, provider != "local")
        if not assisted:
            text = "Split the goal locally. Review and edit the assignments in Agent workflows."
        elif provider == "local":
            text = "Send the goal to your loopback model server. The server may forward requests."
        else:
            text = (f"Send the goal to {PROVIDERS[provider]}. The API key authenticates this request. "
                    "Provider usage may incur charges.")
        self.disclosure.setText(text)
        self.generate.setText("Request model draft" if assisted else "Create offline draft")
        self.status.hide()

    def accept(self):
        if self.pending is not None:
            return
        goal = self.goal.toPlainText()
        limits = dict(limit=self.limit.value(), minutes=self.minutes.value())
        try:
            if not self.method.currentData():
                self._ready(task_planner.offline_plan(goal, **limits), "")
                return
            goal = task_planner.validate_goal(goal)
            provider = self.provider.currentData()
            model = self.model.text().strip()
            key = self.key.text() if provider != "local" else ""
            endpoint = self.endpoint.text().strip() if provider == "local" else providers.DEFAULT_ENDPOINT
            providers.validate(provider, model, key=key, endpoint=endpoint)
        except ValueError as exc:
            self._ready(None, str(exc))
            return
        job = _Request(partial(task_planner.model_plan, self.mission._owner, goal,
                               provider=provider, model=model, key=key, endpoint=endpoint, **limits))
        job.signals.ready.connect(self._model_ready, Qt.QueuedConnection)
        self.pending = job.cancelled
        self.key.clear()
        self.inputs.setEnabled(False)
        self.generate.setEnabled(False)
        self.status.setText("Waiting for the model. Closing discards the reply. The request may still incur charges.")
        self.status.show()
        C.QThreadPool.globalInstance().start(job)

    @C.Slot(object, object, str)
    def _model_ready(self, request, workflow, error):
        if request is self.pending:
            self._ready(workflow, error)

    def _ready(self, workflow, error):
        self.pending = None
        self.inputs.setEnabled(True)
        self.generate.setEnabled(True)
        if workflow is None:
            self.status.setText(error or "Could not create a workflow draft.")
            self.status.show()
            return
        self.workflow = workflow
        super().accept()

    def done(self, result):
        if self.pending is not None:
            self.pending.set()
            self.pending = None
        self.key.clear()
        super().done(result)
