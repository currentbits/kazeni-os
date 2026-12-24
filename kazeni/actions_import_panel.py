"""Preview a translated GitHub Actions workflow and let the owner save it."""
import subprocess

from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from . import actions_import
from .ci import git, revision
from .mission_ui import Job, button, column, label, row


def committed_workflows(repo, ref):
    """List the workflow files in .github/workflows/ at a revision."""
    entries = git(repo, "ls-tree", "-z", revision(repo, ref), "--", ".github/workflows/").split(b"\0")
    names = [entry.partition(b"\t")[2].decode("utf-8", "replace").rpartition("/")[2]
             for entry in entries if entry.startswith((b"100644 blob ", b"100755 blob "))]
    return [name for name in names if name.endswith((".yml", ".yaml"))]


class ImportDialog(W.QDialog):
    def __init__(self, parent, repo, ref):
        super().__init__(parent)
        self.repo = repo
        self.translation = None
        self.saved = ""
        self.job = None
        self.named = ""
        self.setWindowTitle("Import a GitHub Actions workflow")
        self.resize(940, 660)
        layout = column(self, 22)
        layout.addWidget(label("Import a GitHub Actions workflow", "heading"))
        layout.addWidget(label("Kazeni translates the committed file. Nothing runs, and nothing is saved until you "
                               "choose Save.", "muted", True))
        self.files = W.QComboBox(minimumWidth=240)
        self.files.setAccessibleName("GitHub Actions workflow")
        self.ref = W.QLineEdit(ref or "HEAD", maxLength=256)
        self.ref.setAccessibleName("Git ref")
        self.ref.setToolTip("Local branch, tag or commit")
        self.ref.editingFinished.connect(self.refresh)
        self.partial = W.QCheckBox("Replace parts that cannot be translated with steps that fail")
        layout.addLayout(row(self.files, self.ref))
        layout.addWidget(self.partial)
        self.status = label("", "muted", True)
        layout.addWidget(self.status)
        self.tabs = W.QTabWidget()
        self.report = W.QPlainTextEdit(objectName="code", readOnly=True)
        self.yaml = W.QPlainTextEdit(objectName="code", readOnly=True)
        for view, title in ((self.report, "Report"), (self.yaml, "Kazeni workflow")):
            view.setLineWrapMode(W.QPlainTextEdit.NoWrap)
            self.tabs.addTab(view, title)
        layout.addWidget(self.tabs, 1)
        self.name = W.QLineEdit(maxLength=110)
        self.name.setAccessibleName("New file in .kazeni/workflows/")
        self.save_button = button("Save", self.save, "primary")
        self.save_button.setAutoDefault(False)
        close = button("Close", self.reject)
        close.setAutoDefault(False)
        layout.addLayout(row(label(".kazeni/workflows/", "muted"), self.name, None, close, self.save_button))
        self.files.currentIndexChanged.connect(self.translate)
        self.partial.toggled.connect(self.translate)
        self.refresh()

    def refresh(self):
        chosen = self.files.currentText()
        try:
            names = committed_workflows(self.repo, self.ref.text().strip())
            problem = "" if names else "There are no workflows in .github/workflows/ at this ref."
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            names, problem = [], str(exc)
        self.files.blockSignals(True)
        self.files.clear()
        self.files.addItems(names)
        self.files.setCurrentIndex(max(0, self.files.findText(chosen)) if names else -1)
        self.files.blockSignals(False)
        self.translate()
        if problem:
            self.status.setText(problem)

    def translate(self):
        """Translate off the event thread, because an unusual file can take seconds."""
        self.job = self.translation = None
        self.save_button.setEnabled(False)
        self.report.clear()
        self.yaml.clear()
        self.status.clear()
        filename = self.files.currentText()
        if filename != self.named:  # Keep a name that the owner typed for the same workflow.
            self.named = filename
            self.name.setText(filename)
        if filename:
            self.status.setText("Translating…")
            ref, partial = self.ref.text().strip(), self.partial.isChecked()
            self.job = Job(object(), lambda: actions_import.import_committed(self.repo, filename, ref,
                                                                                         partial=partial))
            self.job.signals.done.connect(self.translated, Qt.QueuedConnection)
            C.QThreadPool.globalInstance().start(self.job)

    @C.Slot(object, object, object)
    def translated(self, key, result, error):
        if self.job is None or key is not self.job.key:
            return  # The owner has chosen something else since.
        self.job, self.translation = None, result
        self.status.setText(error or "")
        text = self.translation and self.translation["yaml"]
        self.save_button.setEnabled(bool(text))
        if self.translation:
            self.report.setPlainText(actions_import.describe(self.translation))
            self.yaml.setPlainText(text or "")
            self.status.setText(
                "Every part that affects the result was translated. Read the differences before you save."
                if self.translation["complete"] else
                "Incomplete. The affected steps and jobs will fail on purpose." if text else
                "Some parts that affect the result cannot be translated. The report lists them.")

    def save(self):
        try:
            path = actions_import.save(self.repo, self.name.text().strip(), self.translation["yaml"])
        except (OSError, ValueError) as exc:
            self.status.setText(str(exc))
            return
        self.saved = path.rpartition("/")[2]
        self.accept()
