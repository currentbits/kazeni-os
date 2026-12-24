"""Review a pinned sequence, then monitor its detached coordinator locally."""
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from . import remote_workflow as workflow, workers
from .ci import revision
from .dispatch_panel import confirm, table
from .mission_ui import Job, button, column, label, row


class Stage(W.QWidget):
    def __init__(self, targets, index):
        super().__init__()
        layout = column(self)
        self.worker = W.QComboBox()
        self.worker.addItems(list(targets))
        self.worker.setAccessibleName("Stage worker")
        if targets:
            self.worker.setCurrentIndex(index % len(targets))
        self.title = W.QLineEdit(placeholderText="Stage title (optional)", maxLength=120)
        self.prompt = W.QPlainTextEdit(placeholderText="Describe the task for this worker…")
        self.prompt.setAccessibleName("Task")
        layout.addLayout(row(self.worker, self.title))
        layout.addWidget(self.prompt, 1)

    def data(self):
        return dict(worker=self.worker.currentText(), prompt=self.prompt.toPlainText().strip(),
                    title=self.title.text().strip())


class WorkflowDialog(W.QDialog):
    def __init__(self, parent, mission):
        super().__init__(parent)
        self.mission, self.job, self.open_dispatch = mission, None, None
        self.targets = {r["name"]: (r["fingerprint"], r["endpoint"])
                        for r in workers.registrations(mission) if r["kind"] == "worker"}
        try:
            self.commit = revision(mission.repo, "HEAD")
        except (ValueError, OSError):
            self.commit = ""
        self.setWindowTitle("Remote workflows")
        self.resize(820, 570)
        self.setStyleSheet("""
            QListWidget, QTreeWidget, QPlainTextEdit {background:#101719; border:1px solid #2d3e40;
                border-radius:9px; padding:6px; selection-background-color:#294743}
            QTreeWidget::item, QListWidget::item {padding:9px; border-radius:5px}
            QTreeWidget::item:selected, QListWidget::item:selected {background:#253d3b; color:#c1efdb}
            QHeaderView::section {background:#101719; color:#92aaa9; border:none; padding:7px}
        """)
        layout = column(self, 22)
        layout.addLayout(row(label("Remote workflows", "heading"), None,
                             label(f"{mission.repo.name}   ·   {self.commit[:10]}", "muted")))
        self.tabs = W.QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.note = label("", "muted", True)
        self.done_button = button("Close", self.reject)
        layout.addLayout(row(self.note, None, self.done_button))
        self.compose()
        self.history()
        self.tabs.currentChanged.connect(lambda _: self.poll())
        for b in self.findChildren(W.QPushButton):
            b.setAutoDefault(False)
        self.timer = C.QTimer(self, interval=2000)
        self.timer.timeout.connect(self.poll)

    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def compose(self):
        page = W.QWidget()
        self.tabs.addTab(page, "New workflow")
        layout = column(page, 12)
        self.title = W.QLineEdit(placeholderText="Workflow name (optional)", maxLength=120)
        self.wait = W.QSpinBox(minimum=1, maximum=360, value=30, suffix=" min")
        layout.addLayout(row(self.title, label("Wait per stage", "muted"), self.wait))
        self.entries = W.QListWidget()
        self.entries.setMaximumWidth(195)
        self.entries.setAccessibleName("Stage order")
        self.pages = W.QStackedWidget()
        self.entries.currentRowChanged.connect(self.pages.setCurrentIndex)
        layout.addLayout(row(self.entries, self.pages), 1)
        self.add = button("+ Stage", self.add_stage)
        self.remove = button("Remove", self.remove_stage)
        self.hint = label("", "muted", True)
        layout.addLayout(row(self.add, self.remove, self.hint))
        self.automatic = W.QCheckBox("Allow automatic transfer of all future cumulative patches")
        self.automatic.toggled.connect(self.update_form)
        layout.addWidget(self.automatic)
        self.recoverable = W.QCheckBox("Restart this run's coordinator automatically if it stops")
        self.recoverable.setToolTip("Needs automatic recovery to be allowed for this project in Runs. "
                                    "Uncertain or held stages are never resent.")
        layout.addWidget(self.recoverable)
        self.policy = label("", "muted", True)
        self.check = button("Check workers", self.check_workers)
        self.submit = button("Review…", self.review, "primary")
        layout.addLayout(row(self.policy, self.check, self.submit))
        for _ in range(workflow.MIN_STAGES):
            self.add_stage()
        self.entries.setCurrentRow(0)

    def add_stage(self):
        stage = Stage(self.targets, self.pages.count())
        self.pages.addWidget(stage)
        self.entries.addItem("")
        self.entries.setCurrentRow(self.pages.count() - 1)
        stage.worker.currentTextChanged.connect(self.update_form)
        stage.prompt.textChanged.connect(self.update_form)
        self.update_form()

    def remove_stage(self):
        index = self.entries.currentRow()
        if index < 0:
            return
        stage = self.pages.widget(index)
        self.pages.removeWidget(stage)
        self.entries.takeItem(index)
        stage.deleteLater()
        self.pages.setCurrentIndex(self.entries.currentRow())
        self.update_form()

    def stages(self):
        return [self.pages.widget(i).data() for i in range(self.pages.count())]

    def update_form(self):
        stages = self.stages()
        self.remove.setEnabled(len(stages) > workflow.MIN_STAGES)
        self.add.setEnabled(len(stages) < workflow.MAX_STAGES)
        for i, stage in enumerate(stages):
            self.entries.item(i).setText(f"{i + 1:02}    {stage['worker'] or 'Choose worker'}")
        hint = ""
        if not self.commit:
            hint = "Commit your project first."
        elif len(self.targets) < 2:
            hint = "Set up at least two workers in Workers."
        elif any(a["worker"] == b["worker"] for a, b in zip(stages, stages[1:])):
            hint = "Consecutive stages need different workers."
        elif not all(s["prompt"] for s in stages):
            hint = "Enter a task for each stage."
        self.hint.setText(hint or "Each stage builds on the previous patch.")
        self.policy.setText("Each patch goes to the next worker without further review."
                            if self.automatic.isChecked() else "Hold before sending any patch to the next worker.")
        self.check.setEnabled(not hint)
        self.submit.setEnabled(not hint)
        self.note.clear()

    def check_workers(self):
        stages = self.stages()

        def report(rows):
            self.note.setText("  ·  ".join(f"{r['worker']} — " + (r["reason"] or r["note"] or "Ready") for r in rows))

        self.start(lambda: workflow.check(self.mission, stages, self.commit, expected=self.targets), report)

    def review(self):
        stages, wait = self.stages(), self.wait.value()
        automatic, name = self.automatic.isChecked(), self.title.text().strip()
        recoverable = self.recoverable.isChecked()
        dialog = W.QDialog(self)
        dialog.setWindowTitle("Review workflow")
        dialog.resize(710, 510)
        layout = column(dialog, 20)
        layout.addWidget(label(name or "Review workflow", "heading"))
        detail = [f"Base  {self.commit}\nWait up to {wait} min per stage"
                  + ("\nAutomatic coordinator recovery on" if recoverable else "")]
        for i, stage in enumerate(stages, 1):
            worker = stage["worker"]
            detail.append(f"{i}   {worker}   {stage['title']}\n{self.targets[worker][0]}\n\n{stage['prompt']}")
        layout.addWidget(W.QPlainTextEdit(plainText="\n\n".join(detail), readOnly=True), 1)
        layout.addWidget(label(self.policy.text(), "muted", True))
        back = button("Go back", dialog.reject)
        back.setDefault(True)
        layout.addLayout(row(None, back, button("Start workflow" if automatic else "Start first stage",
                                               dialog.accept, "primary")))
        accepted = dialog.exec()
        dialog.deleteLater()
        if not accepted:
            return

        def launch():
            if revision(self.mission.repo, "HEAD") != self.commit:
                raise ValueError("The project changed. Reopen Remote workflows to review the new commit.")
            return workflow.launch(self.mission, stages, commit=self.commit, title=name, wait=wait * 60,
                                   expected=self.targets, automatic_transfer=automatic,
                                   automatic_recovery=recoverable)

        def launched(run):
            self.automatic.setChecked(False)
            self.recoverable.setChecked(False)
            self.title.clear()
            for i in range(self.pages.count()):
                self.pages.widget(i).prompt.clear()
                self.pages.widget(i).title.clear()
            self.tabs.setCurrentIndex(1)
            self.refresh(run["id"])

        self.start(launch, launched)

    def history(self):
        page = W.QWidget()
        self.tabs.addTab(page, "Runs")
        layout = column(page, 12)
        self.runs = W.QComboBox()
        self.runs.setAccessibleName("Workflow run")
        self.runs.currentIndexChanged.connect(self.show_run)
        layout.addWidget(self.runs)
        self.summary = label("", "muted", True)
        layout.addWidget(self.summary)
        self.steps = table(["Stage", "Worker", "State", "Details"])
        self.steps.itemSelectionChanged.connect(self.update_open)
        layout.addWidget(self.steps, 1)
        self.stop = button("Cancel run", self.stop_run)
        self.resume = button("Resume", self.resume_run)
        self.open_agent = button("Open dispatch", self.open_stage)
        self.transfer = button("Allow transfers…", self.change_transfer, "primary")
        self.run_recovery = button("Auto-recover", self.change_run_recovery)
        layout.addLayout(row(self.stop, self.resume, self.run_recovery, None, self.open_agent, self.transfer))
        self.mission_recovery = W.QCheckBox("Allow automatic recovery of stranded runs in this project")
        self.mission_recovery.setToolTip("Mission Control restarts a stopped coordinator for runs that opted in, "
                                         "with backoff and a retry limit. Held transfers, cancellations and "
                                         "uncertain deliveries keep their usual rules.")
        self.mission_recovery.setChecked(workflow.recovery_settings(self.mission)["enabled"])
        self.mission_recovery.toggled.connect(self.change_mission_recovery)
        layout.addWidget(self.mission_recovery)
        self.snapshot = {}
        self.refresh()

    def poll(self):
        if not self.job and self.tabs.currentIndex() == 1:
            self.refresh()

    def refresh(self, focus=None):
        runs = {r["id"]: r for r in workflow.workflows(self.mission)}
        if runs != self.snapshot or focus:
            focus = focus or self.runs.currentData()
            self.snapshot = runs
            with C.QSignalBlocker(self.runs):
                self.runs.clear()
                for key, run in runs.items():
                    self.runs.addItem(f"{run['title'] or key[:10]}   ·   {run['state']}   ·   {run['commit'][:10]}", key)
                if focus in runs:
                    self.runs.setCurrentIndex(self.runs.findData(focus))
            self.show_run()
        elif not runs:
            self.show_run()
        self.update_resume()

    def current(self):
        return self.snapshot.get(self.runs.currentData(), {})

    def update_resume(self):
        run = self.current()
        self.resume.setEnabled(run.get("state") == "running" and not workflow.coordinating(self.mission, run["id"]))

    def show_run(self):
        run = self.current()
        index = self.steps.indexOfTopLevelItem(self.steps.currentItem())
        with C.QSignalBlocker(self.steps):
            self.steps.clear()
        active = run.get("state") in ("running", "held") and not run.get("cancel_requested")
        self.stop.setEnabled(active)
        self.transfer.setEnabled(active)
        self.transfer.setText("Hold transfers" if run.get("automatic_transfer") else "Allow transfers…")
        self.run_recovery.setEnabled(run.get("state") in ("running", "held"))
        self.run_recovery.setText("Stop auto-recovery" if run.get("automatic_recovery") else "Auto-recover")
        self.update_resume()
        self.open_agent.setEnabled(False)
        if not run:
            self.summary.setText("Start a workflow to track its stages here.")
            return
        progress = run["progress"]
        policy = "Automatic transfers allowed" if run["automatic_transfer"] else "Transfers on hold"
        if run["cancel_requested"]:
            policy = "Cancellation requested"
        recovery = "Auto-recovery on" if run.get("automatic_recovery") else "Auto-recovery off"
        note = (run.get("recovery") or {}).get("note") if run.get("automatic_recovery") else ""
        if run.get("automatic_recovery") and not self.mission_recovery.isChecked():
            recovery += " (not allowed for this project)"
        self.summary.setText(f"{progress['finished']} of {progress['total']} finished   ·   {policy}   ·   {recovery}"
                             + (f"\n{note}" if note else ""))
        for stage in run["stages"]:
            W.QTreeWidgetItem(self.steps, [str(stage["index"] + 1), stage["worker"], stage["state"],
                                           stage["error"] or stage["title"]])
        self.steps.setCurrentItem(self.steps.topLevelItem(index if 0 <= index < len(run["stages"])
                                                        else (run["current"] or 0)))

    def update_open(self):
        item = self.steps.currentItem()
        self.open_agent.setEnabled(bool(item and self.current()["stages"][self.steps.indexOfTopLevelItem(item)]["dispatch"]))

    def open_stage(self):
        self.open_dispatch = self.current()["stages"][self.steps.indexOfTopLevelItem(self.steps.currentItem())]["dispatch"]
        self.accept()

    def change_transfer(self):
        run = self.current()
        enable = not run["automatic_transfer"]
        workers_in_order = "\n".join(f"{s['index'] + 1}. {s['worker']}   ·   {s['fingerprint']}"
                                    for s in run["stages"])
        if enable and not confirm(self, "Allow automatic transfers?",
                                  f"{workers_in_order}\n\nSend each future cumulative patch to the next worker "
                                  "without further review? You can hold later transfers at any time.", "Allow transfers"):
            return
        self.start(lambda: workflow.set_transfer(self.mission, run["id"], enable))

    def change_run_recovery(self):
        run = self.current()
        self.start(lambda: workflow.set_recovery(self.mission, run["id"], not run.get("automatic_recovery")))

    def change_mission_recovery(self, enabled):
        try:
            workflow.set_recovery_setting(self.mission, enabled)
        except (OSError, ValueError) as exc:
            self.note.setText(workers.display_text(exc, 300))
        self.show_run()

    def resume_run(self):
        key = self.current()["id"]
        self.start(lambda: workflow.start(self.mission, key))

    def stop_run(self):
        key = self.current()["id"]
        if confirm(self, "Cancel workflow?", "Stop the active stage and skip all remaining stages?", "Cancel run"):
            self.start(lambda: workflow.cancel(self.mission, key))

    def start(self, work, callback=None):
        if self.job:
            return
        self.tabs.setEnabled(False)
        self.done_button.setEnabled(False)
        self.note.setText("Checking workers…" if self.tabs.currentIndex() == 0 else "Updating workflow…")
        self.job = Job(None, work)
        self.callback = callback
        self.job.signals.done.connect(self.completed, Qt.QueuedConnection)
        C.QThreadPool.globalInstance().start(self.job)

    @C.Slot(object, object, object)
    def completed(self, _, result, error):
        self.job = None
        self.tabs.setEnabled(True)
        self.done_button.setEnabled(True)
        self.note.clear()
        self.refresh()
        if error is not None:
            self.note.setText(workers.display_text(error, 300))
        elif self.callback:
            self.callback(result)

    def reject(self):
        if self.job is None:
            super().reject()
