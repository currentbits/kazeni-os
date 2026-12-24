"""Owner-only schedule review and management for Mission Control."""
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from . import agent_workflows, background, device, providers, schedules

STYLE = """
QFrame#schedule-list {background:#151f21; border:1px solid #293638; border-radius:10px}
QListWidget#schedule-items {background:transparent; border:none; outline:none}
QListWidget#schedule-items::item {border-radius:7px; padding:9px 10px; margin:1px}
QListWidget#schedule-items::item:selected {color:#ffd0ad; background:#2c3a3b}
QListWidget#schedule-items::item:hover {background:#263437}
QScrollArea#schedule-scroll, QWidget#schedule-form {background:#131a1c}
QLabel#section-title {color:#f7f2e7; font-weight:750; font-size:17px}
QLabel#schedule-status {color:#92d8bd; font-size:13px}
QLabel#schedule-status[error="true"] {color:#f28e86}
QLabel#project-name {color:#ffb17a}
QDateTimeEdit {background:#1c2729; border:1px solid #334043; border-radius:8px;
               padding:8px 10px; selection-background-color:#485c5d}
QCheckBox {spacing:10px}
QCheckBox::indicator {width:17px; height:17px}
QFrame#schedule-scope {background:#292520; border:1px solid #604b39; border-radius:9px}
QFrame#schedule-scope QLabel {background:transparent}
QPlainTextEdit#workflow-preview {background:#10181a; color:#d5e0dc;
                                border:1px solid #334043; border-radius:8px; padding:9px}
"""


def _local_time(timestamp):
    return C.QDateTime.fromSecsSinceEpoch(timestamp).toLocalTime().toString("MMM d, yyyy · HH:mm t")


def _workflow_text(workflow):
    text = [f"{workflow['limit']} total turns · {workflow['minutes']} minute shared deadline"]
    for index, (assignment, needs) in enumerate(zip(workflow["children"], workflow["needs"]), 1):
        dependency = ("After " + ", ".join(str(source + 1) for source in needs)
                      if needs else "Starts from HEAD")
        text.append(f"Assignment {index} · {dependency}\n{assignment}")
    text.append("Lead review\n" + workflow["prompt"])
    return "\n\n".join(text)


def _cadence(interval):
    if interval is None:
        return "Run once"
    hours = interval / 3600
    return f"Every {hours:g} {'hour' if hours == 1 else 'hours'}"


def _state(record):
    if record["outcome"] == "launching":
        return "Launching"
    if record["next_at"] is None:
        return {"started": "Sent", "skipped": "Skipped", "failed": "Launch failed"}.get(
            record["outcome"], "Complete")
    return "Paused" if record["paused"] else "Scheduled"


class ScheduleDialog(W.QDialog):
    """Review pinned workflows and create, pause, resume or delete schedules."""

    def __init__(self, parent, mission):
        from .mission_ui import STYLE as BASE_STYLE, button, column, label, row

        super().__init__(parent)
        self.mission = mission
        self.store = schedules.Schedules(mission)
        self.templates = agent_workflows.Templates(mission)
        self.background_projects = background.Projects()
        self.background_job = None
        self.background_enabled = False
        self.current = None
        self.records = {}
        self.setWindowTitle("Kazeni · Schedules")
        self.setStyleSheet(BASE_STYLE + STYLE)
        self.setMinimumSize(420, 400)
        screen = self.screen().availableGeometry()
        self.resize(min(910, screen.width() - 32), min(840, screen.height() - 48))

        outer = column(self, 20, 12)
        project = label(self.fontMetrics().elidedText(mission.repo.name, Qt.ElideMiddle, 145),
                        "project-name")
        project.setToolTip(str(mission.repo))
        top = row(label("Schedules", "heading"), None, project)
        self.reload_button = button("Reload", self.reload)
        top.addWidget(self.reload_button)
        outer.addLayout(top)
        self.background_status = label("", "muted", True)
        self.background_button = button("Enable background scheduling", self.toggle_background)
        self.background_button.setAutoDefault(False)
        outer.addLayout(row(self.background_status, None, self.background_button))

        self.split = W.QBoxLayout(W.QBoxLayout.LeftToRight, spacing=14)
        outer.addLayout(self.split, 1)
        self.sidebar = W.QFrame(objectName="schedule-list")
        sidebar = column(self.sidebar, 9, 8)
        self.items = W.QListWidget(objectName="schedule-items")
        self.items.setAccessibleName("Saved schedules")
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sidebar.addWidget(self.items, 1)
        self.empty = label("No saved schedules", "muted", True)
        self.empty.setAlignment(Qt.AlignCenter)
        sidebar.addWidget(self.empty, 1)
        self.new_button = button("New schedule", self.new)
        sidebar.addWidget(self.new_button)
        self.split.addWidget(self.sidebar)
        self.scroll = W.QScrollArea(objectName="schedule-scroll", widgetResizable=True,
                                    frameShape=W.QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.split.addWidget(self.scroll, 1)
        form = W.QWidget(objectName="schedule-form")
        self.scroll.setWidget(form)
        content = column(form, 0, 10)
        content.setContentsMargins(0, 0, 4, 4)

        self.heading = label("New schedule", "section-title", True)
        content.addWidget(self.heading)
        self.summary = label("", "muted", True)
        self.summary.setTextInteractionFlags(Qt.TextSelectableByMouse)
        content.addWidget(self.summary)

        self.fields = W.QWidget()
        form_layout = W.QFormLayout(self.fields)
        form_layout.setContentsMargins(0, 0, 0, 0)
        form_layout.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
        form_layout.setRowWrapPolicy(W.QFormLayout.WrapLongRows)
        form_layout.setHorizontalSpacing(12)
        form_layout.setVerticalSpacing(8)
        self.name = W.QLineEdit(maxLength=80, placeholderText="e.g. Weekly integration review")
        self.template = W.QComboBox()
        self.template.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.template.setMinimumContentsLength(12)
        self.first = W.QDateTimeEdit(calendarPopup=True, displayFormat="ddd, MMM d yyyy  HH:mm")
        self.first.setTimeZone(C.QTimeZone.systemTimeZone())
        self.interval = W.QSpinBox(minimum=1, maximum=720, suffix=" h", value=24)
        self.cadence = W.QComboBox()
        self.cadence.addItem("Run once", False)
        self.cadence.addItem("Repeat at a fixed interval", True)
        self.provider = W.QComboBox()
        if device.available():
            self.provider.addItem(f"On device · {device.MODEL}", "device")
        self.provider.addItem("Local API", "local")
        self.model = W.QLineEdit(maxLength=256, placeholderText="Model ID from your local server")
        self.endpoint = W.QLineEdit(providers.DEFAULT_ENDPOINT, maxLength=512)
        form_layout.addRow("&Name", self.name)
        form_layout.addRow("&Workflow", self.template)
        form_layout.addRow("&First run (local)", self.first)
        form_layout.addRow("&Cadence", self.cadence)
        form_layout.addRow("&Repeat every", self.interval)
        form_layout.addRow("&Provider", self.provider)
        form_layout.addRow("&Model ID", self.model)
        form_layout.addRow("Local &URL", self.endpoint)
        self.form_layout = form_layout
        content.addWidget(self.fields)

        self.preview_heading = label("Workflow to review", "section-title", True)
        content.addWidget(self.preview_heading)
        self.preview = W.QPlainTextEdit(objectName="workflow-preview", readOnly=True)
        self.preview.setAccessibleName("Workflow assignments, dependencies and limits")
        self.preview.setMinimumHeight(155)
        content.addWidget(self.preview, 1)

        self.scope = W.QFrame(objectName="schedule-scope")
        scope = column(self.scope, 10, 6)
        self.scope_text = label("", "muted", True)
        scope.addWidget(self.scope_text)
        self.authorized = W.QCheckBox("&Authorize unattended launches")
        scope.addWidget(self.authorized)
        outer.addWidget(self.scope)

        self.status = label("", "schedule-status", True)
        self.status.setAccessibleName("Schedule status")
        outer.addWidget(self.status)
        self.create_button = button("Create schedule", self.create_schedule, "primary")
        self.pause_button = button("Pause", self.toggle_pause)
        self.delete_button = button("Delete", self.delete_schedule)
        self.close_button = button("Close", self.reject)
        outer.addLayout(row(self.delete_button, self.pause_button, None, self.close_button, self.create_button))
        for control in (self.create_button, self.pause_button, self.delete_button, self.close_button):
            control.setAutoDefault(False)

        self.items.currentItemChanged.connect(self._select)
        for signal in (self.name.textChanged, self.template.currentIndexChanged,
                       self.first.dateTimeChanged, self.cadence.currentIndexChanged, self.interval.valueChanged,
                       self.provider.currentIndexChanged, self.model.textChanged, self.endpoint.textChanged):
            signal.connect(self._changed)
        self.authorized.toggled.connect(self._actions)
        self.reload(quiet=True)
        self.new(quiet=True)
        self.timer = C.QTimer(self, interval=5000)
        self.timer.timeout.connect(self._refresh_status)
        self.timer.start()

    def _render_background(self):
        if self.background_job is not None:
            return
        self.background_enabled = self.background_projects.registered(
            self.mission.repo, self.mission._owner.tasks.parent,
        )
        if self.background_enabled:
            self.background_status.setText("Background scheduling enabled for this project.")
            self.background_button.setText("Disable background scheduling")
        else:
            self.background_status.setText("Mission Control checks schedules while this project is open.")
            self.background_button.setText("Enable background scheduling")

    def toggle_background(self):
        from .mission_ui import Job

        if self.background_job is not None:
            return
        disabling = self.background_enabled
        if not disabling:
            choice = W.QMessageBox.question(
                self, "Enable background scheduling",
                "Let the systemd user service check this project’s approved schedules when Mission "
                "Control is closed? Scheduling after logout requires systemd linger for your account.",
                W.QMessageBox.Yes | W.QMessageBox.No, W.QMessageBox.No,
            )
            if choice != W.QMessageBox.Yes:
                return

        def change():
            if disabling:
                self.background_projects.disable_project(self.mission.repo, self.mission._owner.tasks.parent)
            else:
                background.install(self.background_projects)
                self.background_projects.enable(self.mission)

        self.background_button.setEnabled(False)
        self.background_job = Job(None, change)
        self.background_job.signals.done.connect(self._background_changed, Qt.QueuedConnection)
        C.QThreadPool.globalInstance().start(self.background_job)

    @C.Slot(object, object, object)
    def _background_changed(self, _, result, error):
        self.background_job = None
        self.background_button.setEnabled(True)
        if error:
            self._message(error, True)
        else:
            self._message()
        try:
            self._render_background()
        except (OSError, ValueError) as exc:
            self._message(str(exc), True)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, "split"):
            return
        compact = event.size().width() < 680
        self.split.setDirection(W.QBoxLayout.TopToBottom if compact else W.QBoxLayout.LeftToRight)
        self.sidebar.setMinimumWidth(0 if compact else 205)
        self.sidebar.setMaximumWidth(16777215 if compact else 245)
        self.sidebar.setMaximumHeight(126 if compact else 16777215)

    def _message(self, text="", error=False):
        self.status.setText(text)
        self.status.setVisible(bool(text))
        self.status.setProperty("error", error)
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)

    def _fill_templates(self):
        selected = self.template.currentData()
        with C.QSignalBlocker(self.template):
            self.template.clear()
            self.template.addItem("Choose a saved workflow", None)
            for entry in self.templates.list():
                self.template.addItem(entry["template"]["title"], entry)
            if selected:
                for index in range(1, self.template.count()):
                    if self.template.itemData(index)["id"] == selected["id"]:
                        self.template.setCurrentIndex(index)
                        break
        if selected != self.template.currentData():
            self.authorized.setChecked(False)

    def _fill_items(self):
        records = {record["id"]: record for record in self.store.list()}
        if records == self.records:
            return False
        self.records = records
        self.items.setVisible(bool(records))
        self.empty.setVisible(not records)
        scrollbar = self.items.verticalScrollBar()
        position = scrollbar.value()
        with C.QSignalBlocker(self.items):
            self.items.clear()
            for item_id, record in self.records.items():
                item = W.QListWidgetItem(record["name"] + "\n" + _state(record))
                item.setData(Qt.UserRole, item_id)
                item.setToolTip(record["name"] + " · " + _state(record))
                self.items.addItem(item)
                if self.current == item_id:
                    self.items.setCurrentItem(item)
            scrollbar.setValue(position)
        if self.current not in self.records:
            self.current = None
        return True

    def reload(self, quiet=False):
        try:
            self._render_background()
            self._fill_items()
            self._fill_templates()
            if self.templates.problems:
                self._message("Some saved workflow templates could not be read.", True)
            elif not quiet:
                self._message("Schedules and saved workflows reloaded.")
        except (OSError, ValueError) as exc:
            self._message(str(exc), True)
        self._render()

    def _refresh_status(self):
        try:
            self._render_background()
            if self._fill_items():
                self._render()
        except (OSError, ValueError) as exc:
            self._message(str(exc), True)

    def new(self, quiet=False):
        self.current = None
        with C.QSignalBlocker(self.items):
            self.items.setCurrentRow(-1)
        now = C.QDateTime.currentDateTime()
        self.first.setDateTime(now.addSecs(3600))
        self.first.setMinimumDateTime(now)
        self.first.setMaximumDateTime(now.addDays(366))
        self.name.clear()
        self.template.setCurrentIndex(0)
        self.cadence.setCurrentIndex(0)
        self.interval.setValue(24)
        self.model.clear()
        self.endpoint.setText(providers.DEFAULT_ENDPOINT)
        self.authorized.setChecked(False)
        self._render()
        if not quiet:
            self._message()
            self.name.setFocus()

    def _select(self, selected):
        if selected is not None:
            self.current = selected.data(Qt.UserRole)
            self._message()
            self._render()
            self.scroll.verticalScrollBar().setValue(0)

    def _changed(self):
        self.authorized.setChecked(False)
        self._render()

    def _render(self):
        existing = self.records.get(self.current)
        self.items.setVisible(bool(self.records))
        self.empty.setVisible(not self.records)
        self.fields.setVisible(existing is None)
        self.authorized.setVisible(existing is None)
        self.scope.setVisible(existing is None)
        if existing:
            workflow = existing["workflow"]
            connection = existing["connection"]
            model = connection["model"]
            destination = ("On device" if connection["provider"] == "device"
                           else connection["endpoint"])
            metadata = [_state(existing) + " · " + _cadence(existing["interval_seconds"]),
                        f"{model} · {destination}",
                        "First run  " + _local_time(existing["first_at"])]
            if existing["next_at"] is not None and not existing["paused"]:
                metadata.append("Next run  " + _local_time(existing["next_at"]))
            if existing["last_at"] is not None:
                metadata.append("Last occurrence  " + _local_time(existing["last_at"]))
            if detail := existing["detail"]:
                metadata.append(schedules.DETAILS[detail])
            if existing["task_id"] and existing["outcome"] == "started":
                metadata.append("Fleet  " + existing["task_id"])
            self.heading.setText(existing["name"])
            self.summary.setText("\n".join(metadata))
            self.preview_heading.setText("Pinned workflow · " + workflow["title"])
            self.pause_button.setText("Resume" if existing["paused"] else "Pause")
        else:
            template = self.template.currentData()
            workflow = template["template"] if template else None
            self.heading.setText("New schedule")
            self.summary.setText("" if self.template.count() > 1 else
                                 "Save a template in Agent workflows, then reload this dialog.")
            self.preview_heading.setText("Workflow to review")
            uses_api = self.provider.currentData() == "local"
            self.form_layout.setRowVisible(self.model, uses_api)
            self.form_layout.setRowVisible(self.endpoint, uses_api)
            self.form_layout.setRowVisible(self.interval, bool(self.cadence.currentData()))
            disclosure = ("The selected server receives prompts and guest output and can forward them."
                          if uses_api else "The selected model runs on this computer.")
            self.scope_text.setText(
                "Launch the pinned workflow in isolated VMs from this project’s latest committed "
                "HEAD. Launches omit API keys and workspace notes. " + disclosure
            )
        self.summary.setVisible(bool(self.summary.text()))
        preview = _workflow_text(workflow) if workflow else "Choose a saved workflow to review its assignments."
        if self.preview.toPlainText() != preview:
            self.preview.setPlainText(preview)
        self._actions()

    def _actions(self):
        existing = self.records.get(self.current)
        self.create_button.setVisible(existing is None)
        self.delete_button.setVisible(existing is not None)
        self.pause_button.setVisible(existing is not None)
        self.pause_button.setEnabled(existing is not None and existing["next_at"] is not None)
        self.create_button.setEnabled(bool(self.name.text().strip() and self.template.currentData()
                                           and self.authorized.isChecked()
                                           and (self.provider.currentData() == "device"
                                                or self.model.text().strip())))

    def create_schedule(self):
        template = self.template.currentData()
        if template is None:
            return
        provider = self.provider.currentData()
        try:
            record = self.store.create(
                self.name.text(), template["id"], template["stamp"],
                first_at=self.first.dateTime().toSecsSinceEpoch(),
                interval_seconds=self.interval.value() * 3600 if self.cadence.currentData() else None,
                provider=provider, model=device.MODEL if provider == "device" else self.model.text(),
                endpoint=self.endpoint.text().strip() if provider == "local" else None,
                authorized=self.authorized.isChecked(),
            )
        except (OSError, ValueError) as exc:
            if isinstance(exc, schedules.Conflict):
                self.reload(quiet=True)
                self.authorized.setChecked(False)
            self._message(str(exc), True)
            return
        self.current = record["id"]
        self.reload(quiet=True)
        self._message("Schedule saved.")

    def toggle_pause(self):
        record = self.records.get(self.current)
        if not record:
            return
        try:
            changed = self.store.set_paused(record["id"], record["revision"], not record["paused"])
        except (OSError, ValueError) as exc:
            self.reload(quiet=True)
            self._message(str(exc), True)
            return
        self.reload(quiet=True)
        self._message("Schedule paused." if changed["paused"] else "Schedule resumed.")

    def delete_schedule(self):
        record = self.records.get(self.current)
        if not record:
            return
        choice = W.QMessageBox.question(self, "Delete schedule",
                                       "Delete this schedule and its future occurrences?",
                                       W.QMessageBox.Yes | W.QMessageBox.No, W.QMessageBox.No)
        if choice != W.QMessageBox.Yes:
            return
        try:
            self.store.delete(record["id"], record["revision"])
        except (OSError, ValueError) as exc:
            self.reload(quiet=True)
            self._message(str(exc), True)
            return
        self.reload(quiet=True)
        self.new(quiet=True)
        self._message("Schedule deleted.")
