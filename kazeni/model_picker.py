"""Owner-side provider overrides for fleet assignments."""
import os
import subprocess

from PySide6 import QtWidgets as W
from PySide6.QtCore import Qt

from . import agent, device, providers, vault


MODELS = {
    "device": [device.MODEL],
    "local": [],
    "openai": ["gpt-6.2-sol", "gpt-6.3-astra", "gpt-6-luna"],
    "anthropic": ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"],
}
HOSTED = {"openai": "OpenAI", "anthropic": "Anthropic"}


def _label(text="", *, muted=False):
    return W.QLabel(text, textFormat=Qt.PlainText, wordWrap=True,
                    objectName="muted" if muted else "")


class _ChildModel(W.QWidget):
    def __init__(self, assignment, override, width):
        super().__init__()
        self.default_endpoint = os.environ.get("KAZENI_MODEL_URL", providers.DEFAULT_ENDPOINT)
        override = override or {}

        self.provider = W.QComboBox()
        self.provider.addItem("Use lead’s model", None)
        if device.available() or override.get("provider") == "device":
            self.provider.addItem("On device", "device")
        self.provider.addItem("Local API", "local")
        for provider, title in HOSTED.items():
            self.provider.addItem(title, provider)
        self.model = W.QComboBox()
        self.model.setInsertPolicy(W.QComboBox.NoInsert)
        self.model.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.model.setMinimumContentsLength(12)
        self.endpoint = W.QLineEdit(override.get("endpoint", self.default_endpoint)
                                    if override.get("provider") == "local" else self.default_endpoint)
        self.key = W.QLineEdit(echoMode=W.QLineEdit.Password, maxLength=4096)
        self.key.setClearButtonEnabled(True)
        self.key.setInputMethodHints(Qt.ImhSensitiveData | Qt.ImhNoPredictiveText | Qt.ImhNoAutoUppercase)
        self.disclosure = _label(muted=True)

        layout = W.QVBoxLayout(self)
        excerpt = " ".join(assignment.split())
        if excerpt:
            caption = _label(muted=True)
            caption.setWordWrap(False)
            caption.ensurePolished()
            caption.setText(caption.fontMetrics().elidedText(excerpt, Qt.ElideRight, width - 72))
            layout.addWidget(caption)
        self.form = W.QFormLayout()
        self.form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
        self.form.addRow("&Provider", self.provider)
        self.form.addRow("&Model ID", self.model)
        self.form.addRow("Base &URL", self.endpoint)
        self.form.addRow("API &key", self.key)
        layout.addLayout(self.form)
        layout.addWidget(self.disclosure)
        layout.addStretch()

        self.provider.setCurrentIndex(max(0, self.provider.findData(override.get("provider"))))
        self.configure()
        if self.model.isEditable() and "model" in override:
            self.model.setEditText(override["model"])
        if self.provider.currentData() in HOSTED:
            self.key.setText(override.get("key", ""))
        self.provider.currentIndexChanged.connect(self.configure)

    def configure(self):
        provider = self.provider.currentData()
        self.key.setText("")
        self.form.setRowVisible(self.model, provider is not None)
        self.form.setRowVisible(self.endpoint, provider == "local")
        self.form.setRowVisible(self.key, provider in HOSTED)
        self.model.setEditable(provider in ("local", *HOSTED))
        self.model.clear()
        self.model.addItems(MODELS.get(provider, []))
        if self.model.isEditable():
            self.model.lineEdit().setMaxLength(256)
            self.model.lineEdit().setPlaceholderText("Enter the API model ID")
        if provider in HOSTED:
            self.key.setPlaceholderText("Env or Kazeni vault if empty")
            self.key.setToolTip(f"If empty, uses {provider.upper()}_API_KEY, then the Kazeni vault.")
            text = (f"{HOSTED[provider]} receives the assignment and guest output, "
                    "which can include code. API usage can incur charges.")
        elif provider == "local":
            text = ("Your local server receives the assignment and guest output, which can "
                    "include code. A local server can forward requests.")
        elif provider == "device":
            text = "The model runs on this computer. Inference data stays on this host."
        else:
            text = "Uses the provider, model and connection you choose for the lead."
        self.disclosure.setText(text)

    def reset(self):
        self.provider.setCurrentIndex(0)
        self.endpoint.setText(self.default_endpoint)

    def settings(self, state_dir):
        provider = self.provider.currentData()
        if provider is None:
            return None
        key = ""
        if provider in HOSTED:
            key = self.key.text() or os.environ.get(provider.upper() + "_API_KEY", "")
            if not key:
                try:
                    key = vault.lookup(provider, state_dir)
                except (ValueError, OSError, subprocess.SubprocessError):
                    raise ValueError(f"Could not read the {HOSTED[provider]} key from the Kazeni vault.") from None
        endpoint = self.endpoint.text().strip() if provider == "local" else providers.DEFAULT_ENDPOINT
        settings = dict(provider=provider, model=self.model.currentText().strip(), key=key, endpoint=endpoint)
        agent.validate("Fleet assignment", **settings)
        return settings


class ModelPicker(W.QDialog):
    """Return one connection override or None per assignment on acceptance."""

    def __init__(self, parent, children, overrides, *, state_dir=None):
        super().__init__(parent)
        self.setWindowTitle("Agent models")
        self.state_dir = state_dir
        self.overrides = [None] * len(children)
        width = min(540, self.screen().availableGeometry().width() - 24)
        self.setFixedWidth(width)

        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSizeConstraints(W.QLayout.SetDefaultConstraint, W.QLayout.SetFixedSize)
        self.tabs = W.QTabWidget()
        self.tabs.tabBar().setStyleSheet("QTabBar::tab {padding:6px 12px}")
        self.panes = []
        for index, (assignment, override) in enumerate(zip(children, overrides, strict=True)):
            pane = _ChildModel(assignment, override, width)
            self.tabs.addTab(pane, f"Child &{index + 1}")
            self.panes.append(pane)
        layout.addWidget(self.tabs)
        self.problem = _label()
        self.problem.setStyleSheet("color:#f28e86")
        self.problem.hide()
        layout.addWidget(self.problem)
        for pane in self.panes:
            pane.provider.currentIndexChanged.connect(self.problem.hide)

        buttons = W.QDialogButtonBox(W.QDialogButtonBox.Reset | W.QDialogButtonBox.Cancel)
        reset = buttons.button(W.QDialogButtonBox.Reset)
        reset.setText("Reset all")
        reset.clicked.connect(self.reset)
        apply = W.QPushButton("Apply", objectName="primary")
        buttons.addButton(apply, W.QDialogButtonBox.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        apply.setDefault(True)
        self.panes[0].provider.setFocus()

    def reset(self):
        for pane in self.panes:
            pane.reset()
        self.problem.hide()

    def accept(self):
        overrides = []
        for index, pane in enumerate(self.panes):
            try:
                overrides.append(pane.settings(self.state_dir))
            except ValueError as exc:
                self.tabs.setCurrentIndex(index)
                self.problem.setText(f"Child {index + 1}. {exc}")
                self.problem.show()
                return
        self.overrides = overrides
        super().accept()

    def done(self, result):
        for pane in self.panes:
            pane.key.setText("")
        super().done(result)
