"""Native worker management page for Kazeni Mission Control.

Shows peer registrations, explicitly fetched worker status and the local
scheduler. Periodic page updates read local files. Peer operations run off
the UI thread, and untrusted strings are rendered as plain text.
"""
from html import escape
from pathlib import Path

from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from . import peers, workers


def _plain(text, name="", wrap=True):
    widget = W.QLabel(str(text), objectName=name)
    widget.setTextFormat(Qt.PlainText)
    widget.setWordWrap(wrap)
    return widget


def _empty_panel(title, description):
    frame = W.QFrame(objectName="workerCard")
    layout = W.QVBoxLayout(frame)
    layout.setContentsMargins(18, 18, 18, 18)
    layout.addStretch(1)
    for text, name in ((title, "workerName"), (description, "workerMuted")):
        message = _plain(text, name)
        message.setAlignment(Qt.AlignCenter)
        layout.addWidget(message)
    layout.addStretch(1)
    return frame


class RegisterDialog(W.QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Register worker or client")
        self.resize(550, 320)
        form = W.QFormLayout(self)
        form.setContentsMargins(20, 20, 20, 20)
        form.setVerticalSpacing(9)
        form.setRowWrapPolicy(W.QFormLayout.WrapLongRows)
        form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
        self.name = W.QLineEdit(placeholderText="workstation-2")
        self.certificate = W.QLineEdit(placeholderText="Path to the peer's public certificate.pem")
        browse = W.QPushButton("Browse…", clicked=self.browse)
        self.fingerprint = W.QLineEdit(placeholderText="From kazeni peers identity")
        self.address = W.QLineEdit(placeholderText="Leave blank for an inbound client")
        self.port = W.QSpinBox(minimum=1, maximum=65535, value=peers.PORT)
        self.scopes = {}
        boxes = W.QHBoxLayout()
        for scope in peers.SCOPES:
            box = W.QCheckBox(scope, checked=scope == "status", toolTip=workers.SCOPE_HELP[scope])
            box.setEnabled(scope != "status")
            self.scopes[scope] = box
            boxes.addWidget(box)
        cert = W.QHBoxLayout()
        cert.addWidget(self.certificate, 1)
        cert.addWidget(browse)
        form.addRow("&Name", self.name)
        certificate = _plain("&Certificate", wrap=False)
        certificate.setBuddy(self.certificate)
        form.addRow(certificate, cert)
        form.addRow("&Fingerprint", self.fingerprint)
        form.addRow("Tailscale IPv&4", self.address)
        form.addRow("&Port", self.port)
        form.addRow("Client scopes", boxes)
        form.addRow(_plain("Compare the fingerprint with the peer out of band. Client scopes control "
                           "what inbound clients can do. Each worker grants access on its own host.", "fleetDim"))
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.Ok | W.QDialogButtonBox.Cancel)
        buttons.button(W.QDialogButtonBox.Ok).setText("Register")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def browse(self):
        path, _ = W.QFileDialog.getOpenFileName(self, "Peer certificate", str(Path.home()),
                                                "PEM certificate (*.pem *.crt)")
        if path:
            self.certificate.setText(path)

    def values(self):
        return dict(name=self.name.text().strip(), certificate=self.certificate.text().strip(),
                    fingerprint=self.fingerprint.text().strip(),
                    address=self.address.text().strip() or None, port=self.port.value(),
                    scopes=[scope for scope, box in self.scopes.items() if box.isChecked()])


class WorkerReview(W.QDialog):
    def __init__(self, parent, row, status, task=None):
        super().__init__(parent)
        launch = task is None
        self.setWindowTitle("Launch on worker" if launch else "Cancel remote session")
        form = W.QFormLayout(self)
        form.setContentsMargins(20, 20, 20, 20)
        form.setVerticalSpacing(9)
        form.setRowWrapPolicy(W.QFormLayout.WrapLongRows)
        form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
        form.addRow("Worker", _plain(row["name"] + " · " + row["address"]))
        form.addRow("SHA-256", _plain(row["fingerprint"], wrap=False))
        form.addRow("Project", _plain(status["repo"]))
        commit = status["commit"] if launch else task["commit"]
        revision = _plain(commit or "Unavailable", wrap=False)
        revision.setTextInteractionFlags(Qt.TextSelectableByMouse)
        form.addRow("Commit", revision)
        if launch:
            self.mode = W.QComboBox()
            for mode, title in workers.REMOTE_MODES.items():
                self.mode.addItem(title, mode)
            form.addRow("Session &type", self.mode)
            form.addRow("Lease", _plain("15 minutes"))
            form.addRow(_plain("The worker opens its own checkout at this commit.", "fleetDim"))
        else:
            form.addRow("Session", _plain(task["id"]))
            form.addRow("Last reported state", _plain(task["state"]))
            form.addRow(_plain("Request that the worker stop this session.", "fleetDim"))
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.Close)
        action = buttons.addButton("Launch VM" if launch else "Cancel session", W.QDialogButtonBox.AcceptRole)
        action.setAutoDefault(False)
        buttons.button(W.QDialogButtonBox.Close).setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)


class WorkersPanel(W.QWidget):
    """Registrations, permissions, capacity and queue for the open project."""

    status_received = C.Signal(object, object, object)
    job_finished = C.Signal(object, object, str)

    def __init__(self):
        super().__init__(objectName="workersPanel")
        self.setStyleSheet("""
            QWidget#workersPanel {background:#131a1c}
            QWidget#workersPanel QTableWidget, QWidget#workersPanel QListWidget {
                background:#151f21; alternate-background-color:#192426; border:1px solid #293638;
                border-radius:8px; padding:2px; color:#f7f2e7; selection-background-color:#29423e;
                selection-color:#fff9ed; outline:none;
            }
            QWidget#workersPanel QTableWidget:focus, QWidget#workersPanel QListWidget:focus,
            QWidget#workersPanel QPushButton:focus {border-color:#92d8bd}
            QWidget#workersPanel QPushButton#primary:focus {border:1px solid #92d8bd}
            QWidget#workersPanel QHeaderView::section {
                background:#151f21; color:#b4c6c3; border:none; border-bottom:1px solid #304244;
                padding:7px; font-size:13px; font-weight:600;
            }
            QWidget#workersPanel QLabel#workerHeading {font-size:27px; font-weight:750}
            QWidget#workersPanel QLabel#workerName {color:#f7f2e7; font-weight:700; font-size:16px}
            QWidget#workersPanel QLabel#workerMuted {color:#b4c6c3; font-size:13px}
            QWidget#workersPanel QLabel#workerPin {
                color:#b4c6c3; font-family:monospace; font-size:12px;
            }
            QWidget#workersPanel QFrame#workerCard {
                background:#151f21; border:1px solid #293638; border-radius:8px;
            }
            QWidget#workersPanel QLabel#workerSummary {color:#d5e0dc; font-size:13px}
            QWidget#workersPanel QPushButton#workerAction {padding:6px 9px}
            QWidget#workersPanel QSplitter::handle {background:#293638; margin:4px}
            QWidget#workersPanel QSplitter::handle:hover {background:#739085}
            QWidget#workersPanel QTableWidget::item {padding:0px 5px}
            QScrollBar:horizontal {background:transparent; height:7px}
            QScrollBar::handle:horizontal {background:#48605e; border-radius:3px}
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {width:0px}
            QWidget#workersPanel QListWidget::item {padding:8px}
        """)
        self.mission = None
        self.context = object()
        self.viewer = None
        self.remote = {}
        self.pending = set()
        self.busy = False
        self.status_received.connect(self.receive_status)
        self.job_finished.connect(self.finish_job)
        self.data = {"workers": [], "resources": {}, "queued": [], "active": []}
        self.key = None
        self.session_key = None
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)
        header = W.QHBoxLayout()
        header.addWidget(_plain("Workers", "workerHeading"), 1)
        self.connect_button = W.QPushButton("Kazeni Connect", enabled=False)
        self.connect_button.clicked.connect(lambda: self.window().show_connect())
        header.addWidget(self.connect_button, 0, Qt.AlignVCenter)
        self.models_button = W.QPushButton("Shared models")
        self.models_button.clicked.connect(lambda: self.window().show_models())
        header.addWidget(self.models_button, 0, Qt.AlignVCenter)
        self.dashboard_button = W.QPushButton("Fleet dashboard")
        self.dashboard_button.clicked.connect(lambda: self.window().show_fleet_dashboard())
        header.addWidget(self.dashboard_button, 0, Qt.AlignVCenter)
        self.dispatch_button = W.QPushButton("Dispatch agent…", objectName="primary")
        self.dispatch_button.setAccessibleDescription("Review and dispatch a coding agent to a worker")
        self.dispatch_button.clicked.connect(lambda: self.window().show_agent_dispatch())
        header.addWidget(self.dispatch_button, 0, Qt.AlignVCenter)
        layout.addLayout(header)
        self.tabs = W.QTabWidget()
        self.tabs.setAccessibleName("Worker management views")
        layout.addWidget(self.tabs, 1)
        peer_page = W.QWidget()
        peer_layout = W.QVBoxLayout(peer_page)
        peer_layout.setContentsMargins(0, 0, 0, 0)
        peer_layout.setSpacing(10)
        local_page = W.QWidget()
        local_layout = W.QVBoxLayout(local_page)
        local_layout.setContentsMargins(0, 0, 0, 0)
        local_layout.setSpacing(10)
        self.tabs.addTab(peer_page, "Peers")
        self.tabs.addTab(local_page, "Local capacity")

        profile_row = W.QHBoxLayout()
        profile_label = _plain("&Scheduling profile", wrap=False)
        self.profile = W.QComboBox(objectName="workerSchedulingProfile", enabled=False)
        for key, (title, help_text) in workers.SCHEDULING_PROFILES.items():
            self.profile.addItem(title, key)
            self.profile.setItemData(self.profile.count() - 1, help_text, Qt.ToolTipRole)
        self.profile.setAccessibleName("Scheduling profile")
        profile_label.setBuddy(self.profile)
        self.profile.activated.connect(self.change_profile)
        profile_row.addWidget(profile_label)
        profile_row.addWidget(self.profile)
        profile_row.addStretch()
        local_layout.addLayout(profile_row)
        capacity_card = W.QFrame(objectName="workerCard")
        capacity_layout = W.QVBoxLayout(capacity_card)
        capacity_layout.setContentsMargins(12, 10, 12, 10)
        self.capacity = _plain("", "workerSummary")
        self.capacity.setTextInteractionFlags(Qt.TextSelectableByMouse)
        capacity_layout.addWidget(self.capacity)
        local_layout.addWidget(capacity_card)
        local_layout.addWidget(_plain("Local queue", "workerName"))
        self.queue = W.QListWidget()
        self.queue.setAccessibleName("Local session queue")
        self.queue.setWordWrap(True)
        local_layout.addWidget(self.queue, 1)

        actions = W.QHBoxLayout()
        self.refresh_button = W.QPushButton("Refresh workers", clicked=self.refresh_peers, enabled=False)
        self.probe_button = W.QPushButton("Probe selected", clicked=self.probe, enabled=False)
        self.discovery_button = W.QPushButton("Discover…", enabled=False)
        self.discovery_button.clicked.connect(lambda: self.window().show_discovery())
        self.register_button = W.QPushButton("Register…", clicked=self.register, enabled=False)
        self.revoke_button = W.QPushButton("Revoke…", clicked=self.revoke, enabled=False)
        for button in (self.refresh_button, self.probe_button, self.discovery_button, self.register_button, self.revoke_button):
            button.setObjectName("workerAction")
        actions.addWidget(self.refresh_button)
        actions.addWidget(self.probe_button)
        actions.addStretch()
        actions.addWidget(self.discovery_button)
        actions.addWidget(self.register_button)
        actions.addWidget(self.revoke_button)
        peer_layout.addLayout(actions)
        self.peers_view = W.QStackedWidget()
        self.no_peers = _empty_panel("No peers registered",
                                     "Register a worker to review its capacity and run agents on it.")
        self.no_project = _empty_panel("Choose a project",
                                       "Open a project to register workers or manage its local capacity.")
        self.peers_view.addWidget(self.no_project)
        self.peers_view.addWidget(self.no_peers)
        self.peer_split = split = W.QSplitter(Qt.Horizontal)
        split.setHandleWidth(12)
        split.setChildrenCollapsible(False)
        self.table = W.QTableWidget(0, 2)
        self.table.setAccessibleName("Peer registrations")
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.setHorizontalHeaderLabels(["Peer", "Last check"])
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.table.horizontalHeader().setSectionResizeMode(0, W.QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, W.QHeaderView.ResizeToContents)
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.setSelectionBehavior(W.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(W.QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self.show_detail)
        split.addWidget(self.table)
        self.inspector_view = W.QStackedWidget()
        self.no_selection = _empty_panel("Select a peer",
                                         "Choose a registration to inspect its permissions and last check.")
        self.inspector_view.addWidget(self.no_selection)
        inspector = W.QWidget()
        inspector_layout = W.QVBoxLayout(inspector)
        inspector_layout.setContentsMargins(0, 0, 0, 0)
        inspector_layout.setSpacing(8)
        details = W.QFrame(objectName="workerCard")
        details_layout = W.QVBoxLayout(details)
        details_layout.setContentsMargins(12, 10, 12, 10)
        self.worker_name = _plain("", "workerName")
        details_layout.addWidget(self.worker_name)
        self.detail = _plain("", "workerPin")
        self.detail.setAccessibleName("Certificate pin and client permissions")
        self.detail.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        details_layout.addWidget(self.detail)
        self.remote_detail = _plain("", "workerSummary")
        self.remote_detail.setAccessibleName("Remote worker capacity and permissions")
        self.remote_detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        details_layout.addWidget(self.remote_detail)
        inspector_layout.addWidget(details)
        self.sessions = W.QTableWidget(0, 4)
        self.sessions.setAccessibleName("Remote sessions")
        self.sessions.setShowGrid(False)
        self.sessions.setAlternatingRowColors(True)
        self.sessions.verticalHeader().hide()
        self.sessions.verticalHeader().setDefaultSectionSize(36)
        self.sessions.setHorizontalHeaderLabels(["Session", "Type", "State", "Commit"])
        session_header = self.sessions.horizontalHeader()
        session_header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        session_header.setSectionResizeMode(0, W.QHeaderView.ResizeToContents)
        for column, width in ((1, 122), (3, 89)):
            session_header.setSectionResizeMode(column, W.QHeaderView.Fixed)
            self.sessions.setColumnWidth(column, width)
        session_header.setSectionResizeMode(2, W.QHeaderView.Stretch)
        self.sessions.setSelectionBehavior(W.QAbstractItemView.SelectRows)
        self.sessions.setSelectionMode(W.QAbstractItemView.SingleSelection)
        self.sessions.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
        self.sessions.itemSelectionChanged.connect(self.session_actions)
        inspector_layout.addWidget(self.sessions, 1)
        self.session_status = _plain("", "workerMuted")
        self.session_status.setAccessibleName("Selected remote session status")
        inspector_layout.addWidget(self.session_status)
        session_actions = W.QHBoxLayout()
        self.launch_button = W.QPushButton("Launch VM…", clicked=self.launch, enabled=False)
        self.open_button = W.QPushButton("Open desktop", clicked=self.open_desktop, enabled=False)
        self.cancel_button = W.QPushButton("Cancel session…", clicked=self.cancel, enabled=False)
        for button in (self.launch_button, self.open_button, self.cancel_button):
            button.setObjectName("workerAction")
            session_actions.addWidget(button)
        session_actions.addStretch()
        inspector_layout.addLayout(session_actions)
        inspector_layout.addStretch(0)
        self.inspector_view.addWidget(inspector)
        split.addWidget(self.inspector_view)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 2)
        split.setSizes([225, 450])
        self.peers_view.addWidget(split)
        peer_layout.addWidget(self.peers_view, 1)
        self.status = _plain("", "workerMuted")
        self.status.setAccessibleName("Worker status")
        layout.addWidget(self.status)
        self.update_data(self.data)

    def set_mission(self, mission):
        if mission is not self.mission:
            if self.viewer is not None:
                self.viewer.close()
            self.context = object()
            self.remote.clear()
            self.pending.clear()
            self.table.clearSelection()
            self.status.clear()
        self.mission = mission
        self.discovery_button.setEnabled(mission is not None)
        self.connect_button.setEnabled(mission is not None)
        self.models_button.setEnabled(mission is not None)
        self.register_button.setEnabled(mission is not None)
        if mission is None:
            self.update_data({"workers": [], "resources": {}, "queued": [], "active": []})
            return
        self.key = None
        self.refresh()

    def refresh(self):
        if self.mission is None:
            return
        try:
            self.update_data(workers.overview(self.mission))
        except (OSError, ValueError, PermissionError) as exc:
            self.update_data({"workers": [], "resources": {"error": str(exc)}, "queued": [], "active": []})
            self.status.setText(str(exc))

    def change_profile(self, index):
        if self.mission is None:
            return
        try:
            workers.set_profile(self.mission, self.profile.itemData(index))
        except (OSError, ValueError) as exc:
            self.status.setText(f"Could not save the scheduling profile. {exc}")
        else:
            self.status.setText(f"Scheduling profile set to {self.profile.itemText(index)}.")
        self.refresh()

    def update_data(self, data):
        selected = self.selected()
        self.data = data
        targets = {workers.target_key(row) for row in data["workers"] if row["kind"] == "worker"}
        self.remote = {key: result for key, result in self.remote.items() if key in targets}
        self.pending.intersection_update(targets)
        resources = data.get("resources", {})
        self.capacity.setText(resources.get("error") or ("\n".join(workers.capacity(resources)) if resources
                                                       else "Open a project to view local capacity."))
        index = self.profile.findData(resources.get("profile"))
        self.profile.setCurrentIndex(index)
        self.profile.setToolTip(self.profile.itemData(index, Qt.ToolTipRole) or "")
        self.profile.setEnabled(self.mission is not None and index >= 0)
        key = [(workers.target_key(row), row["kind"], row["address"], tuple(row["scopes"]), row["ci"])
               for row in data["workers"]]
        if key != self.key:
            self.key = key
            with C.QSignalBlocker(self.table):
                self.table.clearSelection()
                self.table.setRowCount(len(data["workers"]))
                for index, row in enumerate(data["workers"]):
                    for column, text in enumerate((row["name"], "")):
                        item = W.QTableWidgetItem(text)
                        if column == 0:
                            item.setToolTip(f"{row['name']}\n{row['address']}\nSHA-256 {row['fingerprint']}")
                        self.table.setItem(index, column, item)
                    if selected and workers.target_key(row) == workers.target_key(selected):
                        self.table.selectRow(index)
            self.update_checks()
        lines = [f"{item['title']}  ·  {item['state'].capitalize()}  ·  {item['id']}" for item in data["active"]]
        lines += [f"{item['title']}  ·  Queued #{position}"
                  + (f"  — {item['reason']}" if item["reason"] else "")
                  for position, item in enumerate(data["queued"], 1)]
        lines = lines or ["No sessions queued or running."]
        if lines != [self.queue.item(i).text() for i in range(self.queue.count())]:
            self.queue.clear()
            self.queue.addItems(lines)
        self.show_detail()

    def selected(self):
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows or rows[0].row() >= len(self.data["workers"]):
            return None
        return self.data["workers"][rows[0].row()]

    def show_detail(self):
        row = self.selected()
        is_worker = row is not None and row["kind"] == "worker"
        self.refresh_button.setEnabled(not self.busy and self.mission is not None and
                                       any(item["kind"] == "worker" for item in self.data["workers"]))
        self.revoke_button.setEnabled(row is not None)
        self.probe_button.setEnabled(not self.busy and self.mission is not None and is_worker)
        self.peers_view.setCurrentWidget(self.peer_split if self.data["workers"] else
                                         self.no_peers if self.mission is not None else self.no_project)
        self.inspector_view.setCurrentIndex(0 if row is None else 1)
        self.worker_name.setText(row["name"] + ("   ·   " + row["address"] if is_worker else "") if row else "")
        if row is None:
            detail = ""
        elif not is_worker:
            fingerprint = row["fingerprint"]
            detail = "\n".join([f"SHA-256  {fingerprint[:32]} {fingerprint[32:]}", *workers.permissions(row)])
        else:
            fingerprint = row["fingerprint"]
            detail = f"SHA-256  {fingerprint[:32]} {fingerprint[32:]}"
        self.detail.setText(detail)
        self.show_remote(row if is_worker else None)

    def register(self):
        mission = self.mission
        if mission is None:
            return
        dialog = RegisterDialog(self)
        accepted = dialog.exec() == W.QDialog.Accepted
        values = dialog.values() if accepted else {}
        dialog.deleteLater()
        if not accepted or self.mission is not mission:
            return
        try:
            workers.register(mission, values.pop("name"), values.pop("certificate"),
                             values.pop("fingerprint"), **values)
        except (OSError, ValueError, LookupError, PermissionError) as exc:
            W.QMessageBox.warning(self, "Registration failed", str(exc))
            return
        self.status.setText("Registered.")
        self.key = None
        self.refresh()

    def revoke(self):
        row = self.selected()
        mission = self.mission
        if row is None or mission is None:
            return
        try:
            impact = workers.revoke_impact(mission, row["name"])
        except LookupError as exc:
            self.status.setText(str(exc))
            return
        text, ok = W.QInputDialog.getText(
            self, "Revoke " + row["name"],
            "\n".join(impact) + f"\n\nType {row['name']} to confirm:")
        if not ok or self.mission is not mission:
            return
        try:
            workers.revoke(mission, row["name"], text.strip())
        except (OSError, ValueError, LookupError) as exc:
            W.QMessageBox.warning(self, "Revocation failed", str(exc))
            return
        self.status.setText(f"Revoked {row['name']}.")
        self.key = None
        self.refresh()

    def probe(self):
        row = self.selected()
        if row is not None and row["kind"] == "worker":
            self.request_status([row])

    def refresh_peers(self):
        self.request_status([row for row in self.data["workers"] if row["kind"] == "worker"])

    def request_status(self, rows):
        if self.busy or self.mission is None or not rows:
            return
        mission, context = self.mission, self.context
        self.busy = True
        self.pending = {workers.target_key(row) for row in rows}
        self.status.setText(f"Contacting {rows[0]['name']}…" if len(rows) == 1
                            else f"Contacting {len(rows)} workers…")
        self.update_checks()
        self.show_detail()

        def query():
            for row, result in workers.refresh_workers(mission, rows):
                self.status_received.emit(context, row, result)
            self.job_finished.emit(context, None, "Worker status checked.")

        C.QThreadPool.globalInstance().start(query)

    @C.Slot(object, object, object)
    def receive_status(self, context, row, result):
        key = workers.target_key(row)
        if self.context is not context or key not in self.pending:
            return
        self.pending.remove(key)
        self.remote[key] = result
        self.update_checks()
        self.show_detail()

    @C.Slot(object, object, str)
    def finish_job(self, context, row, message):
        self.busy = False
        if self.context is context:
            if row is not None:
                key = workers.target_key(row)
                if any(workers.target_key(item) == key for item in self.data["workers"]):
                    self.remote[key] = {"notice": "Refresh this worker to see its current sessions."}
            self.status.setText(message)
        self.update_checks()
        self.show_detail()

    def update_checks(self):
        for index, row in enumerate(self.data["workers"]):
            key = workers.target_key(row)
            result = self.remote.get(key)
            if row["kind"] != "worker":
                text = "Inbound only"
            elif key in self.pending:
                text = "Checking…"
            elif not result:
                text = "Not checked"
            elif "error" in result:
                text = "Unavailable"
            elif "notice" in result:
                text = "Refresh needed"
            else:
                resources = result["resources"]
                text = f"{resources['active']}/{resources['limit']} active"
            item = self.table.item(index, 1)
            item.setText(text)
            error = result.get("error") if result else None
            item.setToolTip(f"<qt>{escape(error)}</qt>" if error else "")

    def show_remote(self, row):
        key = workers.target_key(row) if row is not None else None
        result = self.remote.get(key, {})
        current = "resources" in result
        pending = key in self.pending
        self.remote_detail.setVisible(row is not None)
        for button in (self.launch_button, self.open_button, self.cancel_button):
            button.setVisible(row is not None)
        if current:
            scope = result["scopes"]
            access = (f"Worker grants  {', '.join(sorted(scope)) or 'none'}" if scope is not None
                      else "Grants are checked by the worker.")
            tasks = result["tasks"]
            waiting = sum(task["state"] in workers.QUEUED for task in tasks)
            sessions = f"{len(tasks)} recent sessions · {waiting} queued" if tasks else "No remote sessions."
            title = result["repo"] + (" · Refreshing…" if pending else "")
            info = result["resources"]
            slots = f"{info['active']}/{info['limit']} VM slots active"
            memory = f"{info['available_mib'] / 1024:.1f} GiB available"
            cpu = f"{info['reserved_cpus']}/{info['cpus']} threads reserved"
            availability = info.get("reason") or ""
            if info.get("available"):
                availability = f"Ready to launch {info['available']} more Linux VM" + ("s" if info["available"] != 1 else "")
            summary = "\n".join(filter(None, [f"{title}   ·   {sessions}", f"{slots}   ·   {memory}",
                                                cpu, availability, access]))
        elif pending:
            summary = "Checking worker status…"
        else:
            summary = result.get("error") or result.get("notice") or "Probe selected to check capacity and sessions."
        self.remote_detail.setText(summary)
        tasks = result["tasks"] if current else []
        session_key = (key, tasks)
        if session_key != self.session_key:
            previous = self.selected_task() if self.session_key and key == self.session_key[0] else None
            self.session_key = session_key
            with C.QSignalBlocker(self.sessions):
                self.sessions.clearSelection()
                self.sessions.setRowCount(len(tasks))
                for index, task in enumerate(tasks):
                    mode = workers.REMOTE_MODES.get(task["mode"], task["mode"])
                    state = task["state"]
                    if task["waiting"]:
                        state += " · " + task["waiting"]
                    for column, value in enumerate((task["id"][:8], mode, state, task["commit"][:8])):
                        item = W.QTableWidgetItem(value)
                        if column in (0, 3):
                            item.setToolTip(task["id"] if column == 0 else task["commit"])
                        elif column == 2:
                            item.setToolTip(f"<qt>{escape(state)}</qt>")
                        else:
                            item.setToolTip(f"<qt>{escape(mode)}</qt>")
                        self.sessions.setItem(index, column, item)
                    if previous is not None and task["id"] == previous["id"]:
                        self.sessions.selectRow(index)
        self.sessions.setVisible(bool(tasks))
        self.session_actions()

    def selected_task(self):
        selected = self.sessions.selectionModel().selectedRows()
        if selected and self.session_key:
            return self.session_key[1][selected[0].row()]
        return None

    def session_actions(self):
        row = self.selected()
        status = self.remote.get(workers.target_key(row), {}) if row else {}
        task = self.selected_task()
        waiting = task.get("waiting") if task else ""
        self.session_status.setText(f"{task['state'].capitalize()} · {waiting}" if waiting else "")
        self.session_status.setVisible(bool(waiting))
        ready = self.mission is not None and not self.busy and "resources" in status
        manageable = ready and workers.allows(status, "manage")
        desktop = task is not None and task["mode"] in workers.REMOTE_MODES
        coding = desktop and task["mode"] == "coding" and task["standalone"]
        self.launch_button.setEnabled(manageable and bool(status.get("commit")))
        self.open_button.setEnabled(ready and coding and task["state"] == "running"
                                    and workers.allows(status, "view"))
        self.cancel_button.setEnabled(manageable and desktop and task["standalone"]
                                      and task["state"] in workers.REMOTE_CANCELLABLE)

    def launch(self):
        if self.launch_button.isEnabled():
            self.review_remote()

    def cancel(self):
        if self.cancel_button.isEnabled():
            self.review_remote(self.selected_task())

    def review_remote(self, task=None):
        mission, context, row = self.mission, self.context, self.selected()
        key = workers.target_key(row)
        status = self.remote[key]
        review = WorkerReview(self, row, status, task)
        accepted = review.exec() == W.QDialog.Accepted
        mode = review.mode.currentData() if accepted and task is None else None
        review.deleteLater()
        if not accepted:
            return
        if self.context is not context or self.remote.get(key) is not status or self.busy:
            self.status.setText("The selected worker changed. Refresh before continuing.")
            return
        self.busy = True
        self.status.setText(f"Sending request to {row['name']}…")
        self.show_detail()

        def send():
            try:
                if task is None:
                    session = workers.launch_remote(mission, row, mode, status["commit"])
                    message = f"{row['name']} accepted session {session}. Refresh to follow its state."
                else:
                    workers.cancel_remote(mission, row, task["id"])
                    message = f"{row['name']} accepted cancellation of {task['id']}. Refresh to check its state."
            except workers.WorkerRefused as exc:
                message = f"{row['name']} refused the request. {workers.display_text(str(exc))}"
            except (LookupError, PermissionError) as exc:
                message = f"Could not send request to {row['name']}. {workers.display_text(str(exc))}"
            except (OSError, ValueError) as exc:
                reason = workers.display_text(str(exc))
                message = f"{row['name']} did not confirm the request. {reason} Refresh its status before trying again."
            self.job_finished.emit(context, row, message)

        C.QThreadPool.globalInstance().start(send)

    def open_desktop(self):
        if not self.open_button.isEnabled():
            return
        from .peer_desktop import PeerDesktopDialog

        row, task = self.selected(), self.selected_task()
        try:
            dialog = PeerDesktopDialog(self, self.mission, row["name"], task["id"],
                                       expected_fingerprint=row["fingerprint"], expected_address=row["endpoint"])
        except (OSError, ValueError, LookupError) as exc:
            self.status.setText(workers.display_text(str(exc)))
            return
        self.viewer = dialog
        try:
            dialog.exec()
        finally:
            self.viewer = None
            dialog.deleteLater()
