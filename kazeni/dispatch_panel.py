"""Owner-reviewed remote agent routing. Opening this view reads local state only."""
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from . import agent_dispatch as agents, gpu, remote_fleet, remote_handoff, workers
from .ci import revision
from .mission_ui import Job, button, column, label, row
from .review import ReviewPane


def table(headings):
    view = W.QTreeWidget(rootIsDecorated=False, alternatingRowColors=False, uniformRowHeights=True)
    view.setHeaderLabels(headings)
    view.setAccessibleName(headings[0])
    view.setSelectionMode(W.QAbstractItemView.SingleSelection)
    view.header().setSectionResizeMode(W.QHeaderView.ResizeToContents)
    view.header().setStretchLastSection(True)
    return view


def confirm(parent, title, description, action):
    box = W.QMessageBox(W.QMessageBox.Question, title, "", parent=parent)
    box.setTextFormat(Qt.PlainText)
    box.setText(description)
    cancel = box.addButton(W.QMessageBox.Cancel)
    accept = box.addButton(action, W.QMessageBox.AcceptRole)
    box.setDefaultButton(cancel)
    box.setEscapeButton(cancel)
    box.exec()
    return box.clickedButton() is accept


class DispatchDialog(W.QDialog):
    def __init__(self, parent, mission):
        super().__init__(parent)
        self.mission, self.job = mission, None
        self.setWindowTitle("Dispatch agent")
        self.resize(820, 630)
        self.setStyleSheet("""
            QTreeWidget, QPlainTextEdit#brief {background:#101719; border:1px solid #2d3e40;
                border-radius:9px; padding:6px; selection-background-color:#294743}
            QTreeWidget::item {padding:7px; border-radius:4px}
            QTreeWidget::item:selected {background:#253d3b; color:#c1efdb}
            QTreeWidget::indicator:unchecked {border:1px solid #6b8281; border-radius:3px; background:#152124}
            QHeaderView::section {background:#101719; color:#92aaa9; border:none; padding:7px; font-size:12px}
            QLabel#project {color:#92d8bd; font-size:13px; font-weight:650}
        """)
        layout = column(self, 22)
        project = label(self.fontMetrics().elidedText(mission.repo.name, Qt.ElideMiddle, 300), "project")
        self.workflows = button("Workflows…", self.open_workflows)
        layout.addLayout(row(label("Remote agents", "heading"), project, None, self.workflows))
        self.tabs = W.QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.note = label("", "muted", True)
        self.done_button = button("Close", self.reject)
        layout.addLayout(row(self.note, None, self.done_button))
        self.targets = {r["name"]: (r["fingerprint"], r["endpoint"])
                        for r in workers.registrations(mission) if r["kind"] == "worker"}
        self.compose()
        self.history()
        self.fleet_history()
        self.worker()
        for b in self.findChildren(W.QPushButton):
            b.setAutoDefault(False)

    def page(self, name):
        page = W.QWidget()
        self.tabs.addTab(page, name)
        return column(page, gap=10)

    def compose(self):
        layout = self.page("New task")
        if not self.targets:
            layout.addStretch()
            layout.addWidget(label("Connect your first worker", "heading"), 0, Qt.AlignCenter)
            layout.addWidget(label("Register a worker under Workers, then ask its owner to grant this "
                                   "project access to a model and the reviewed commit.", "muted", True))
            layout.addWidget(button("Open Workers", self.open_workers, "primary"), 0, Qt.AlignCenter)
            layout.addStretch()
            return
        try:
            self.commit = revision(self.mission.repo, "HEAD")
        except ValueError:
            layout.addWidget(label("Commit your project before dispatching a task.", "muted"))
            return
        self.gpu = W.QComboBox()
        self.gpu.setAccessibleName("Worker GPU policy")
        for caption, value in zip(("Any hardware", "Prefer GPU", "Require GPU", "Reserve GPU"), gpu.POLICIES):
            self.gpu.addItem(caption, value)
        self.gpu.setToolTip("Select the worker host. Guest GPU passthrough and model acceleration are not guaranteed.")
        self.vram = W.QSpinBox(minimum=0, maximum=gpu.MAX_MIB, singleStep=1024, suffix=" MiB")
        self.vram.setAccessibleName("Minimum VRAM on one GPU in MiB")
        self.vram.setSpecialValueText("Any VRAM")
        self.vram.setPrefix("Min ")
        self.vram.hide()
        self.gpu.currentIndexChanged.connect(lambda: self.vram.setVisible(self.gpu.currentData() in ("require", "reserve")))
        layout.addLayout(row(label("WORKER POOL", "caption"), None, self.gpu, self.vram,
                             button("Check capacity", self.probe)))
        self.pool = table(["Worker", "Address", "Agent slots", "Worker model or status"])
        layout.addWidget(self.pool, 3)
        for name, (pin, endpoint) in self.targets.items():
            item = W.QTreeWidgetItem([name, f"{endpoint[0]}:{endpoint[1]}", "—", "Unchecked"])
            item.setCheckState(0, Qt.Unchecked)
            item.setToolTip(0, "SHA-256  " + pin)
            self.pool.addTopLevelItem(item)
        self.pool.itemChanged.connect(self.update_submit)
        self.pages = W.QStackedWidget()
        self.assignment = W.QComboBox()
        self.assignment.setAccessibleName("Current assignment")
        self.assignment.currentIndexChanged.connect(self.pages.setCurrentIndex)
        self.add = button("+ Add task", self.add_assignment)
        self.remove = button("Remove", self.remove_assignment)
        self.wait = W.QSpinBox(minimum=1, maximum=360, value=30, suffix=" min")
        self.wait.setAccessibleName("Maximum time to place waiting assignments")
        self.wait_label = label("Place within", "muted")
        layout.addLayout(row(self.assignment, self.add, self.remove, None, self.wait_label, self.wait))
        layout.addWidget(self.pages, 2)
        self.submit = button("Review task…", self.submit_task, "primary")
        self.guidance = label("", "muted", True)
        footer = row(self.guidance, self.submit)
        footer.setStretch(0, 1)
        layout.addLayout(footer)
        self.add_assignment()
        self.brief = self.pages.widget(0)

    def add_assignment(self):
        count = self.pages.count()
        if count >= remote_fleet.MAX_ASSIGNMENTS:
            return
        field = W.QPlainTextEdit(objectName="brief", placeholderText="What should this agent change and verify?")
        field.setAccessibleName(f"Assignment {count + 1}")
        field.setMinimumHeight(78)
        field.textChanged.connect(self.update_submit)
        self.pages.addWidget(field)
        self.assignment.addItem(f"Task {count + 1}")
        self.assignment.setCurrentIndex(count)
        self.update_submit()
        field.setFocus()

    def remove_assignment(self, *, force=False):
        if self.pages.count() < 2:
            return
        field = self.pages.currentWidget()
        if (not force and field.toPlainText().strip()
                and not confirm(self, "Remove assignment", "Discard this assignment draft?", "Discard")):
            return
        self.pages.removeWidget(field)
        field.deleteLater()
        self.assignment.removeItem(self.assignment.currentIndex())
        self.pages.setCurrentIndex(self.assignment.currentIndex())
        for i in range(self.pages.count()):
            self.assignment.setItemText(i, f"Task {i + 1}")
            self.pages.widget(i).setAccessibleName(f"Assignment {i + 1}")
        self.brief = self.pages.widget(0)
        self.update_submit()

    def prompts(self):
        return [self.pages.widget(i).toPlainText().strip() for i in range(self.pages.count())]

    def open_workflows(self):
        self.accept()
        self.parent().show_remote_workflow()

    def open_workers(self):
        self.accept()
        self.parent().show_workers()

    def selection(self):
        return [name for i, name in enumerate(self.targets)
                if self.pool.topLevelItem(i).checkState(0) == Qt.Checked]

    def update_submit(self):
        prompts = self.prompts()
        fleet = len(prompts) > 1
        self.add.setEnabled(len(prompts) < remote_fleet.MAX_ASSIGNMENTS)
        for widget in (self.remove, self.wait, self.wait_label):
            widget.setVisible(fleet)
        self.submit.setText(f"Review {len(prompts)} tasks…" if fleet else "Review task…")
        self.guidance.setText(f"{self.commit[:12]}   ·   " + (
            f"{sum(bool(p) for p in prompts)} of {len(prompts)} tasks ready. Each exports a separate patch." if fleet else
            "One selected worker receives the task and uses its own model."))
        self.guidance.setToolTip(self.commit)
        self.submit.setEnabled(bool(self.selection() and all(prompts)))

    def probe(self):
        names = self.selection() or list(self.targets)
        self.start("Checking capacity…", lambda: agents.capacity(self.mission, names, expected=self.targets),
                   self.show_capacity)

    def show_capacity(self, reports):
        for report in reports:
            name = report["worker"]
            item = self.pool.topLevelItem(list(self.targets).index(name))
            item.setText(2, str(report["available"]) if report["ok"] else "—")
            text = report.get("reason") or report.get("model") or "Unavailable"
            if report["ok"] and not report.get("reason") and self.commit not in report.get("commits", []):
                text = "Commit not granted"
            if report["ok"] and not report.get("reason"):
                slots = report.get("gpu_free")
                free = f" · {slots['count']} free" if slots is not None else ""
                text = gpu.describe(report.get("gpu")) + free + " · " + text
            item.setText(3, workers.display_text(text, 80))
            item.setToolTip(3, workers.display_text(text))
        self.note.setText("Capacity checked. Availability is checked again on dispatch.")

    def submit_task(self):
        names, prompts = self.selection(), self.prompts()
        fleet, wait = len(prompts) > 1, self.wait.value() * 60
        if not names or not all(prompts):
            return
        if fleet and len(names) > remote_fleet.MAX_WORKERS:
            self.note.setText(f"Choose up to {remote_fleet.MAX_WORKERS} workers for this fleet.")
            return
        policy = self.gpu.currentData()
        minimum = self.vram.value() if policy in ("require", "reserve") else 0
        placement = dict(gpu_policy=policy, min_vram_mib=minimum) if policy != "any" else {}
        expected = {name: self.targets[name] for name in names}
        lines = [f"{name}   {endpoint[0]}:{endpoint[1]}\n{pin}" for name, (pin, endpoint) in expected.items()]
        review = W.QDialog(self)
        review.setWindowTitle("Review remote fleet" if fleet else "Review remote task")
        review.resize(700, 500)
        layout = column(review, 20)
        heading = f"Schedule {len(prompts)} independent tasks?" if fleet else "Send to one available worker?"
        layout.addWidget(label(heading, "heading"))
        layout.addWidget(label("The selected worker and its model will see this task. "
                               "Review the commit, worker addresses and certificate fingerprints.", "muted", True))
        hardware = self.gpu.currentText() + (f" · {minimum} MiB on one GPU" if minimum else "")
        layout.addWidget(label(f"{self.commit}   ·   {hardware}", "project", True))
        if policy == "reserve":
            layout.addWidget(label("Each session holds one host GPU slot until its VM closes. "
                                   "This coordinates Kazeni reservations only.", "muted", True))
        preview = W.QPlainTextEdit(readOnly=True, objectName="code")
        preview.setPlainText("\n\n".join(lines))
        layout.addWidget(preview, 1)
        if fleet:
            layout.addWidget(label(f"Allow {wait // 60} min for placement. Tasks continue after you close "
                                   "Mission Control. Each worker uses its own model.", "muted", True))
        tasks = W.QTabWidget()
        tasks.setTabBarAutoHide(True)
        for i, prompt in enumerate(prompts):
            body = W.QPlainTextEdit(readOnly=True, objectName="brief")
            body.setPlainText(prompt)
            tasks.addTab(body, f"Task {i + 1}")
        layout.addWidget(tasks, 2)
        send = button("Schedule fleet" if fleet else "Dispatch agent", review.accept, "primary")
        send.setAutoDefault(False)
        cancel = button("Back", review.reject)
        cancel.setDefault(True)
        layout.addLayout(row(None, cancel, send))
        accepted = review.exec()
        review.deleteLater()
        if not accepted:
            return

        def submit():
            if revision(self.mission.repo, "HEAD") != self.commit:
                raise ValueError("The project changed. Reopen Dispatch agent to review the new commit.")
            if fleet:
                assignments = [dict(title=f"Task {i + 1}", commit=self.commit, prompt=text)
                               for i, text in enumerate(prompts)]
                return remote_fleet.launch(self.mission, assignments, names, expected=expected,
                                           title=f"Fleet · {self.commit[:12]}", wait=wait, **placement)
            try:
                return agents.dispatch(self.mission, names, commit=self.commit, prompt=prompts[0], expected=expected, **placement)
            except agents.Ambiguous as exc:
                return exc.record

        self.start("Contacting selected workers…", submit, self.submitted)

    def submitted(self, record):
        while self.pages.count() > 1:
            self.remove_assignment(force=True)
        self.brief.clear()
        if "assignments" in record:
            self.tabs.setCurrentWidget(self.fleets_page)
            self.load_fleets(record["id"])
            self.note.setText("Fleet scheduled. The coordinator continues after you close this window.")
            return
        self.tabs.setCurrentIndex(1)
        self.reload(record["id"])
        if record["state"] in ("unknown", "submitting"):
            self.note.setText("Delivery uncertain. Check status before trying again.")
        else:
            self.note.setText(f"Sent to {record['worker']}. Refresh to check progress.")

    def history(self):
        layout = self.page("Dispatched")
        self.runs = table(["Worker", "State", "Commit", "Dispatch"])
        self.runs.currentItemChanged.connect(self.update_actions)
        layout.addWidget(self.runs, 1)
        self.detail = label("", "muted", True)
        self.detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.detail)
        self.stop = button("Cancel task…", self.cancel)
        self.refresh = button("Refresh status", self.status)
        self.patch = button("Review patch", self.review_patch, "primary")
        self.chat = button("Conversation", self.conversation)
        self.handoff = button("Hand off…", self.prepare_handoff)
        layout.addLayout(row(self.stop, None, self.refresh, self.chat, self.handoff, self.patch))
        self.reload()

    def reload(self, focus=None):
        self.runs.clear()
        for record in agents.records(self.mission):
            item = W.QTreeWidgetItem([record["worker"], record["state"], record["commit"][:12], record["id"]])
            item.setData(0, Qt.UserRole, record)
            self.runs.addTopLevelItem(item)
            if record["id"] == focus:
                self.runs.setCurrentItem(item)
        if not self.runs.currentItem() and self.runs.topLevelItemCount():
            self.runs.setCurrentItem(self.runs.topLevelItem(0))
        self.update_actions()

    def selected(self):
        item = self.runs.currentItem()
        return item.data(0, Qt.UserRole) if item else {}

    def update_actions(self):
        item = self.selected()
        state = item.get("state")
        self.refresh.setEnabled(bool(item))
        self.refresh.setText("Reconcile" if state in ("unknown", "submitting") else "Refresh status")
        self.handoff.setEnabled(state == "finished" and bool((item.get("patch") or {}).get("size")))
        self.chat.setEnabled(item.get("chat") is True)
        self.stop.setEnabled(state in ("queued", "running"))
        self.patch.setEnabled(state == "finished")
        if not item:
            self.detail.setText("Tasks sent from this project will appear here.")
        elif state in ("unknown", "submitting"):
            self.detail.setText("Delivery uncertain. Refresh status before sending the assignment again.")
        else:
            self.detail.setText(item["commit"] + "   ·   " + (workers.display_text(item.get("error")) or state))

    def conversation(self):
        from .remote_chat_dialog import RemoteChatDialog
        key = self.selected().get("id")
        if key and self.selected().get("chat") is True:
            dialog = RemoteChatDialog(self, self.mission, key)
            dialog.exec()
            dialog.deleteLater()

    def focus_dispatch(self, key):
        self.tabs.setCurrentIndex(1)
        self.reload(key)
        if self.selected().get("id") != key:
            self.runs.setCurrentItem(None)
            self.note.setText("This dispatch is no longer available.")

    def status(self):
        item = self.selected()
        key, handoff = item["id"], item.get("handoff")
        self.start("Checking the worker…",
                   lambda: remote_handoff.status(self.mission, handoff) if handoff else agents.status(self.mission, key),
                   lambda _: self.reload(key))

    def cancel(self):
        entry = self.selected()
        key = entry["id"]
        if confirm(self, "Cancel remote agent", f"Stop task {key} on {entry['worker']}?", "Stop task"):
            handoff = entry.get("handoff")
            self.start("Requesting cancellation…",
                       lambda: remote_handoff.cancel(self.mission, handoff) if handoff else agents.cancel(self.mission, key),
                       lambda _: self.reload(key))

    def prepare_handoff(self):
        key = self.selected()["id"]

        def fetch():
            record = remote_handoff.fetch(self.mission, key)
            if record["state"] != "review":
                return dict(record=record)
            return remote_handoff.review(self.mission, record["id"])

        self.start("Checking the source patch…", fetch, self.review_handoff)

    def review_handoff(self, review):
        from .handoff_dialog import HandoffDialog
        record = review["record"]
        if record["state"] == "review":
            dialog = HandoffDialog(self, self.mission, review, self.targets)
            accepted = dialog.exec()
            record = dialog.result_record
            dialog.deleteLater()
            if not accepted or record is None:
                return
        self.focus_dispatch(record["dispatch"])
        if self.selected() and record["state"] in ("unknown", "submitting"):
            self.note.setText("Delivery uncertain. Reconcile this dispatch before trying again.")

    def review_patch(self):
        key = self.selected()["id"]
        self.start("Retrieving patch…", lambda: agents.patch(self.mission, key), self.show_patch)

    def show_patch(self, data):
        dialog = W.QDialog(self)
        dialog.setWindowTitle("Review remote patch")
        dialog.resize(940, 640)
        pane = ReviewPane()
        pane.set_patch(data, "This agent exported no changes.")
        column(dialog, 16).addWidget(pane)
        dialog.exec()
        dialog.deleteLater()

    def fleet_history(self):
        layout = self.page("Fleets")
        self.fleets_page = layout.parentWidget()
        self.fleet_picker = W.QComboBox()
        self.fleet_picker.setAccessibleName("Remote fleet")
        self.fleet_picker.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.fleet_picker.currentIndexChanged.connect(self.render_fleet)
        self.fleet_status = label("", "project")
        controls = row(self.fleet_picker, self.fleet_status)
        controls.setStretch(0, 1)
        layout.addLayout(controls)
        self.assignments = table(["Assignment", "State", "Worker", "Commit", "Dispatch"])
        self.assignments.currentItemChanged.connect(self.fleet_actions)
        self.assignments.itemActivated.connect(self.open_assignment)
        layout.addWidget(self.assignments, 1)
        self.assignment_info = label("", "muted", True)
        layout.addWidget(self.assignment_info)
        self.stop_fleet = button("Cancel fleet…", lambda: self.cancel_fleet(True))
        self.stop_one = button("Cancel task…", lambda: self.cancel_fleet(False))
        self.resume_fleet = button("Resume scheduling", self.resume)
        self.open_agent = button("Open agent", self.open_assignment, "primary")
        layout.addLayout(row(self.stop_fleet, self.stop_one, None, self.resume_fleet, self.open_agent))
        self.poll = C.QTimer(self, interval=2500)
        self.poll.timeout.connect(self.poll_fleets)
        self.tabs.currentChanged.connect(self.poll_fleets)
        self.load_fleets()

    def poll_fleets(self):
        if self.tabs.currentWidget() != self.fleets_page:
            self.poll.stop()
            return
        if not self.job:
            try:
                self.load_fleets(self.fleet_picker.currentData())
            except (OSError, ValueError, LookupError) as exc:
                self.note.setText(workers.display_text(str(exc)))
        if not self.poll.isActive():
            self.poll.start()

    def load_fleets(self, focus=None):
        rows = remote_fleet.fleets(self.mission)
        if focus is None or rows != getattr(self, "fleet_rows", None):
            self.fleet_rows = rows
            with C.QSignalBlocker(self.fleet_picker):
                self.fleet_picker.clear()
                for fleet in rows:
                    title = fleet["title"] or "Remote fleet"
                    self.fleet_picker.addItem(f"{title}   ·   {fleet['id'][:10]}", fleet["id"])
                self.fleet_picker.setCurrentIndex(max(0, self.fleet_picker.findData(focus)))
        self.render_fleet()

    def render_fleet(self):
        i = self.fleet_picker.currentIndex()
        fleet = self.fleet_rows[i] if i >= 0 else None
        active = bool(fleet and fleet["state"] == "running")
        self.stop_fleet.setEnabled(active and not fleet["cancel_requested"])
        self.resume_fleet.setVisible(active and not remote_fleet.coordinating(self.mission, fleet["id"]))
        if fleet == getattr(self, "_last_fleet", False):
            return
        self._last_fleet = fleet
        index = max(0, self.assignments.indexOfTopLevelItem(self.assignments.currentItem()))
        self.assignments.clear()
        if fleet:
            stats = fleet["progress"]
            self.fleet_status.setText(f"{fleet['state'].capitalize()}   ·   {stats['finished']} of "
                                      f"{stats['total']} finished   ·   {stats['waiting']} waiting")
            self.fleet_picker.setToolTip(fleet["id"])
            for job in fleet["assignments"]:
                text = job.get("title") or f"Task {job['index'] + 1}"
                state = "Stopping" if job.get("cancel_requested") and job["state"] not in remote_fleet.TERMINAL else job["state"].capitalize()
                item = W.QTreeWidgetItem([text[:32], state, job.get("worker") or "—", job["commit"][:12],
                                          (job.get("dispatch") or "—")[:12]])
                item.setToolTip(0, text)
                item.setData(0, Qt.UserRole, job)
                self.assignments.addTopLevelItem(item)
            self.assignments.setCurrentItem(self.assignments.topLevelItem(min(index, stats["total"] - 1)))
        else:
            self.fleet_status.setText("No fleets yet")
        self.fleet_actions()

    def assignment_data(self):
        item = self.assignments.currentItem()
        return item.data(0, Qt.UserRole) if item else {}

    def fleet_actions(self):
        job = self.assignment_data()
        self.stop_one.setEnabled(bool(job and job["state"] not in remote_fleet.TERMINAL
                                     and not job.get("cancel_requested")))
        self.open_agent.setEnabled(bool(job.get("dispatch")))
        if job:
            text = workers.display_text(job.get("error")) or job["commit"]
        else:
            text = "Choose Add task in New task to schedule two to six independent assignments."
        self.assignment_info.setText(text)

    def open_assignment(self):
        key = self.assignment_data().get("dispatch")
        if key:
            self.focus_dispatch(key)

    def resume(self):
        key = self.fleet_picker.currentData()
        self.start("Starting the coordinator…", lambda: remote_fleet.start(self.mission, key),
                   lambda _: self.load_fleets(key))

    def cancel_fleet(self, all_tasks):
        key = self.fleet_picker.currentData()
        job = self.assignment_data()
        index = None if all_tasks else job["index"]
        scope = "all unfinished tasks" if all_tasks else f"task {index + 1}"
        if confirm(self, "Cancel remote work", f"Request cancellation of {scope} in fleet {key}?", "Cancel work"):
            self.start("Requesting cancellation…", lambda: remote_fleet.cancel(self.mission, key, index),
                       lambda _: self.load_fleets(key))

    def worker(self):
        layout = self.page("This worker")
        self.state = label("", "heading")
        self.toggle = button("", self.change_acceptance)
        layout.addLayout(row(self.state, None, self.toggle))
        layout.addWidget(label("This controls new remote agent requests for this project. "
                               "Existing tasks continue. Each client still needs an agent grant.", "muted", True))
        self.incoming = table(["Client", "State", "Commit", "Dispatch"])
        layout.addWidget(self.incoming, 1)
        layout.addLayout(row(None, button("Refresh local records", self.local_state)))
        self.local_state()

    def local_state(self):
        self.accepting = agents.accepting(self.mission)
        self.state.setText("Accepting remote agents" if self.accepting else "Remote agents paused")
        self.toggle.setText("Pause intake" if self.accepting else "Resume intake")
        self.incoming.clear()
        for entry in agents.inbound(self.mission):
            item = W.QTreeWidgetItem([(entry.get("origin") or "")[:12], entry["state"],
                                      (entry.get("commit") or "")[:12], entry["dispatch"]])
            item.setToolTip(0, entry.get("origin") or "")
            self.incoming.addTopLevelItem(item)

    def change_acceptance(self):
        desired = not self.accepting
        action = "Resume intake" if desired else "Pause intake"
        if confirm(self, action, f"{action} for remote agents on {self.mission.repo.name}?", action):
            self.start("Saving…", lambda: agents.set_accepting(self.mission, desired), lambda _: self.local_state())

    def start(self, message, work, callback):
        if self.job:
            return
        self.tabs.setEnabled(False)
        self.workflows.setEnabled(False)
        self.done_button.setDisabled(True)
        self.note.setText(message)
        self.job = Job(None, work)
        self.callback = callback
        self.job.signals.done.connect(self.completed, Qt.QueuedConnection)
        C.QThreadPool.globalInstance().start(self.job)

    @C.Slot(object, object, object)
    def completed(self, _, result, error):
        self.job = None
        self.tabs.setEnabled(True)
        self.workflows.setEnabled(True)
        self.done_button.setEnabled(True)
        self.note.clear()
        try:
            if error is not None:
                self.reload(self.selected().get("id"))
                self.note.setText(workers.display_text(error, 300))
            else:
                self.callback(result)
        except (ValueError, KeyError, OSError, LookupError) as exc:
            self.note.setText(workers.display_text(str(exc), 300))

    def reject(self):
        if self.job is None:
            super().reject()
