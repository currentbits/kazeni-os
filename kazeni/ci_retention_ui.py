"""Owner controls for reviewing and saving a project's CI retention policy."""
from PySide6 import QtCore as C, QtWidgets as W

from . import ci_retention
from .mission_ui import button, column, label, row


class CIRetentionDialog(W.QDialog):
    def __init__(self, parent, engine):
        super().__init__(parent, windowTitle="CI retention")
        self.engine = engine
        self.saved = False
        self.reviewed = None
        self.resize(610, 445)

        layout = column(self, 22)
        layout.addWidget(label("CI retention", "heading"))
        project = label(str(engine.owner.repo), "muted", True)
        project.setTextFormat(C.Qt.PlainText)
        layout.addWidget(project)
        layout.addWidget(label("Free disk space by removing output files from older completed local CI runs. "
                               "Run history, dependency inputs and peer-dispatched results stay available.",
                               "muted", True))

        self.enabled = W.QCheckBox("Automatically remove eligible CI outputs")
        layout.addWidget(self.enabled)
        form = W.QFormLayout()
        self.days = W.QSpinBox(minimum=1, maximum=ci_retention.MAX_DAYS, suffix=" days")
        self.keep = W.QSpinBox(minimum=1, maximum=ci_retention.MAX_KEEP)
        form.addRow("Minimum age after completion", self.days)
        form.addRow("Recent completed runs to keep", self.keep)
        self.logs = W.QCheckBox("Logs")
        self.artifacts = W.QCheckBox("Artifacts")
        form.addRow("Outputs to remove", row(self.logs, self.artifacts, None))
        layout.addLayout(form)

        self.notice = label("", "muted", True)
        self.notice.setTextFormat(C.Qt.PlainText)
        layout.addWidget(self.notice)
        self.report = W.QPlainTextEdit(objectName="code", readOnly=True)
        self.report.setAccessibleName("CI retention preview")
        layout.addWidget(self.report, 1)

        self.preview_button = button("Preview cleanup", self._preview)
        self.save_button = button("Save settings", self._save, "primary")
        layout.addLayout(row(None, self.preview_button, button("Cancel", self.reject), self.save_button))

        try:
            self.previous = ci_retention.settings(engine)
        except (OSError, ValueError) as exc:
            self.previous = None
            self.notice.setText(str(exc))
            for control in (self.enabled, self.days, self.keep, self.logs, self.artifacts,
                            self.preview_button, self.save_button):
                control.setEnabled(False)
            return
        self.enabled.setChecked(self.previous.enabled)
        self.days.setValue(self.previous.days)
        self.keep.setValue(self.previous.keep)
        self.logs.setChecked(self.previous.logs)
        self.artifacts.setChecked(self.previous.artifacts)
        self.days.valueChanged.connect(self._changed)
        self.keep.valueChanged.connect(self._changed)
        for checkbox in (self.enabled, self.logs, self.artifacts):
            checkbox.toggled.connect(self._changed)
        self._changed()

    def _policy(self):
        return ci_retention.Policy(self.enabled.isChecked(), self.days.value(), self.keep.value(),
                                   self.logs.isChecked(), self.artifacts.isChecked())

    def _changed(self):
        self.reviewed = None
        self.report.clear()
        self.preview_button.setEnabled(self.logs.isChecked() or self.artifacts.isChecked())
        self.notice.setText("Preview disk savings before enabling automatic cleanup. "
                            "Cleanup permanently removes eligible files on later maintenance passes.")
        self._update_save()

    def _update_save(self):
        try:
            policy = self._policy()
        except ValueError:
            self.save_button.setEnabled(False)
        else:
            self.save_button.setEnabled(policy != self.previous and (not policy.enabled or policy == self.reviewed))

    def _preview(self):
        self.report.clear()
        self.reviewed = None
        try:
            policy = self._policy()
            result = ci_retention.preview(self.engine, policy)
        except (OSError, ValueError) as exc:
            self.notice.setText(str(exc))
        else:
            self.reviewed = policy
            if result.files:
                size = C.QLocale().formattedDataSize
                self.notice.setText(f"Estimated disk savings of {size(result.estimated_bytes)} "
                                    f"from {result.files} files across {result.run_count} completed runs.")
                self.report.setPlainText("\n".join(
                    f"{item.run_id}  ·  {item.files} files  ·  {size(item.estimated_bytes)}"
                    for item in result.runs))
            else:
                self.notice.setText("No outputs match these settings today.")
        self._update_save()

    def _save(self):
        try:
            policy = self._policy()
            if policy.enabled and policy != self.reviewed:
                raise ValueError("Preview cleanup before enabling this policy.")
            ci_retention.save_settings(self.engine, policy, previous=self.previous)
        except (OSError, ValueError) as exc:
            self.notice.setText(str(exc))
        else:
            self.saved = True
            self.accept()
