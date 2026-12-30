"""Review model grants and check registered inference workers from Mission Control."""
import time

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from . import device, gpu, model_install, model_routing, peers, providers, scheduler, shared_model, workers
from .dispatch_panel import confirm
from .mission_ui import Job, button, column, label, row


STYLE = """
QFrame#modelCard {background:#182224; border:1px solid #334446; border-radius:10px}
QLabel#modelTitle {font-size:25px; font-weight:750}
QLabel#modelProject {color:#92d8bd; font-weight:650}
QLabel#modelSection {font-size:16px; font-weight:750}
QListWidget#modelPeers {background:#151f21; border:1px solid #334446; border-radius:8px;
    selection-background-color:#29423e; selection-color:#fff9ed; outline:none}
QListWidget#modelPeers:focus {border-color:#92d8bd}
QListWidget#modelPeers::item {padding:8px}
QTreeWidget#routeResults {background:#151f21; border:1px solid #334446; border-radius:8px;
    selection-background-color:#29423e; selection-color:#fff9ed; outline:none}
QTreeWidget#routeResults:focus {border-color:#92d8bd}
QTreeWidget#routeResults::item {padding:5px 0}
QPlainTextEdit#modelPin {font-family:monospace; color:#c0cfcb; font-size:12px; font-weight:500;
    background:#151f21; border:1px solid #334446; border-radius:8px; padding:3px}
QPlainTextEdit#modelPin:focus {border-color:#92d8bd}
"""


def _form():
    form = W.QFormLayout()
    form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
    form.setRowWrapPolicy(W.QFormLayout.WrapLongRows)
    form.setVerticalSpacing(9)
    return form


def _pin():
    field = W.QPlainTextEdit(readOnly=True, objectName="modelPin")
    field.setAccessibleName("Certificate fingerprint, SHA-256")
    field.setWordWrapMode(G.QTextOption.WrapAnywhere)
    field.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    field.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    field.setFixedHeight(48)
    return field


class ModelManager(W.QDialog):
    """Return a reviewed shared-model connection for the usual local launch form."""

    def __init__(self, parent, mission):
        super().__init__(parent)
        self.mission = mission
        self.job = self.selection = self.checked_peer = None
        self.inbound, self.outbound = {}, {}
        self.route_destinations, self.comparison = {}, None
        self.setWindowTitle("Shared models")
        self.setStyleSheet(STYLE)
        self.resize(820, 530)

        layout = column(self, 22)
        project = label(self.fontMetrics().elidedText(mission.repo.name, Qt.ElideMiddle, 220), "modelProject")
        project.setToolTip(str(mission.repo))
        layout.addLayout(row(label("Shared models", "modelTitle"), project, None))
        self.tabs = W.QTabWidget()
        layout.addWidget(self.tabs, 1)
        self._sharing_page()
        self._worker_page()
        self._route_page()
        self.registry_note = label("", "muted", True)
        layout.addWidget(self.registry_note)
        self.registry_note.hide()
        self.reload_button = button("Reload registrations", self.reload)
        layout.addLayout(row(self.reload_button, None, button("Close", self.reject)))
        for control in self.findChildren(W.QPushButton):
            control.setAutoDefault(False)
        self.reload()
        self.local_peers.setFocus()

    def _page(self, title, peer_label):
        page = W.QWidget()
        self.tabs.addTab(page, title)
        layout = W.QHBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        sidebar = W.QVBoxLayout()
        sidebar.addWidget(label(peer_label, "modelSection"))
        listing = W.QListWidget(objectName="modelPeers", uniformItemSizes=True)
        listing.setAccessibleName(peer_label)
        listing.setMinimumWidth(142)
        listing.setMaximumWidth(205)
        sidebar.addWidget(listing, 1)
        layout.addLayout(sidebar)
        card = W.QFrame(objectName="modelCard")
        details = column(card, 15, 11)
        layout.addWidget(card, 1)
        return listing, details

    def _sharing_page(self):
        self.local_peers, details = self._page("Share from this computer", "Inbound controllers")
        self.local_title = label("", "modelSection", True)
        self.local_pin = _pin()
        self.local_endpoint = W.QLineEdit()
        self.local_endpoint.setPlaceholderText(providers.DEFAULT_ENDPOINT)
        self.local_model = W.QComboBox(editable=True, insertPolicy=W.QComboBox.NoInsert)
        self.local_model.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.local_model.lineEdit().setMaxLength(512)
        self.local_model.lineEdit().setPlaceholderText("Enter the server’s model ID")
        self.local_limit = W.QSpinBox(minimum=1, maximum=shared_model.MAX_REQUESTS)
        self.local_status = label("", "muted", True)
        self.local_result = label("", "muted", True)
        self.local_check = button("Check local server", self.check_local)
        self.remove_grant = button("Revoke grant…", self.revoke_grant)
        self.save_grant = button("Review grant…", self.review_grant, "primary")

        details.addWidget(self.local_title)
        details.addWidget(self.local_status)
        form = _form()
        form.addRow("&Fingerprint (SHA-256)", self.local_pin)
        form.addRow("Loopback &URL", self.local_endpoint)
        form.addRow("&Model ID", self.local_model)
        form.addRow("&Concurrent requests", self.local_limit)
        details.addLayout(form)
        details.addLayout(row(self.local_check, None))
        details.addWidget(self.local_result)
        details.addStretch()
        details.addLayout(row(None, self.remove_grant, self.save_grant))

        self.local_peers.currentItemChanged.connect(self.show_grant)
        self.local_endpoint.textChanged.connect(self.reset_local_check)
        self.local_model.currentTextChanged.connect(self.update_buttons)
        self.local_limit.valueChanged.connect(self.update_buttons)

    def _worker_page(self):
        self.remote_peers, details = self._page("Use a worker model", "Registered workers")
        self.remote_title = label("", "modelSection", True)
        self.remote_address = label("", wrap=True)
        self.remote_pin = _pin()
        self.remote_model = label("—", wrap=True)
        self.remote_model.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        self.remote_limit = label("—", wrap=True)
        self.remote_result = label("", "muted", True)
        self.remote_check = button("Check worker grant", self.check_remote)
        self.launch = button("Set up coding agent…", self.accept, "primary")

        details.addWidget(self.remote_title)
        form = _form()
        form.addRow("Peer address", self.remote_address)
        form.addRow("&Fingerprint (SHA-256)", self.remote_pin)
        form.addRow("Granted model", self.remote_model)
        form.addRow("Concurrent requests", self.remote_limit)
        details.addLayout(form)
        details.addLayout(row(self.remote_check, None))
        details.addWidget(self.remote_result)
        details.addStretch()
        details.addWidget(label("The VM stays on this computer. The worker receives prompts and tool "
                                "output, which can include code.", "muted", True))
        details.addLayout(row(None, self.launch))
        self.remote_peers.currentItemChanged.connect(self.show_worker)

    def _route_page(self):
        self.route_peers, details = self._page("Compare workers", "Include workers")
        self.route_model = W.QLineEdit(maxLength=512, placeholderText="Exact model ID")
        self.route_gpu = W.QComboBox()
        for title, policy in zip(("Any hardware", "Prefer available GPU", "Require available GPU"),
                                 model_routing.GPU_POLICIES):
            self.route_gpu.addItem(title, policy)
        self.route_vram = W.QSpinBox(minimum=0, maximum=gpu.MAX_MIB, suffix=" MiB")
        self.route_vram.setSpecialValueText("Any VRAM")
        self.route_vram.setEnabled(False)
        form = _form()
        form.addRow("&Model ID", self.route_model)
        form.addRow("&Hardware", self.route_gpu)
        form.addRow("&Minimum VRAM", self.route_vram)
        details.addLayout(form)

        self.route_check = button("Compare selected workers", self.check_routes)
        details.addLayout(row(self.route_check, None))
        self.route_note = label("", "muted", True)
        details.addWidget(self.route_note)
        self.route_results = W.QTreeWidget(objectName="routeResults", rootIsDecorated=False,
                                            uniformRowHeights=True, alternatingRowColors=True)
        self.route_results.setAccessibleName("Shared model routing results")
        self.route_results.setHeaderLabels(("Worker", "Free requests", "Response", "Status"))
        self.route_results.header().setSectionResizeMode(W.QHeaderView.ResizeToContents)
        self.route_results.header().setSectionResizeMode(0, W.QHeaderView.Stretch)
        details.addWidget(self.route_results, 1)
        self.route_detail = label("", "muted", True)
        details.addWidget(self.route_detail)
        self.route_launch = button("Review worker…", self.review_route, "primary")
        details.addLayout(row(None, self.route_launch))
        self.route_timer = C.QTimer(self, singleShot=True)
        self.route_timer.timeout.connect(self.refresh_routes)

        self.route_model.textChanged.connect(self.reset_routes)
        self.route_peers.itemChanged.connect(self.reset_routes)
        self.route_gpu.currentIndexChanged.connect(self.reset_routes)
        self.route_vram.valueChanged.connect(self.reset_routes)
        self.route_results.currentItemChanged.connect(self.show_route)

    @staticmethod
    def _name(listing):
        item = listing.currentItem()
        return item.data(Qt.UserRole) if item else None

    def reload(self):
        if self.job is not None:
            return
        previous_workers = self._selected_workers()
        try:
            self.inbound = shared_model.inbound_models(self.mission)
            self.outbound = {entry["name"]: entry for entry in workers.registrations(self.mission)
                             if entry["kind"] == "worker"}
            self.route_destinations = shared_model.routing_destinations(self.mission)
        except (OSError, ValueError, LookupError) as exc:
            self.inbound, self.outbound = {}, {}
            self.route_destinations = {}
            self.registry_note.setText(workers.display_text(str(exc), 300))
            self.registry_note.show()
        else:
            self.registry_note.hide()
        grants = {name: name + ("  ·  Granted" if grant else "")
                  for name, (_, grant) in self.inbound.items()}
        worker_names = {name: name for name in self.outbound}
        for listing, names in ((self.local_peers, grants), (self.remote_peers, worker_names)):
            previous = self._name(listing)
            with C.QSignalBlocker(listing):
                listing.clear()
                for name, title in names.items():
                    item = W.QListWidgetItem(title, listing)
                    item.setData(Qt.UserRole, name)
                    item.setToolTip(title)
                listing.setCurrentRow(list(names).index(previous) if previous in names else 0)
        self.show_grant()
        self.show_worker()
        with C.QSignalBlocker(self.route_peers):
            self.route_peers.clear()
            for name, destination in self.route_destinations.items():
                item = W.QListWidgetItem(name, self.route_peers)
                item.setData(Qt.UserRole, name)
                item.setToolTip(f"{destination[1][0]}:{destination[1][1]}\nSHA-256  {destination[0]}")
                item.setCheckState(Qt.Checked if previous_workers.get(name) == destination else Qt.Unchecked)
        self.reset_routes()

    def show_grant(self):
        name = self._name(self.local_peers)
        binding, grant = self.inbound.get(name, (None, None))
        self.local_title.setText(name or "Local model server")
        self.local_pin.setPlainText(binding[0] if binding else "")
        if grant:
            model = workers.display_text(grant["model"], 256)
            self.local_status.setText(f"Sharing {model} with up to {grant['max_requests']} concurrent requests.")
        elif name:
            self.local_status.setText("This controller has no inference grant.")
        else:
            self.local_status.setText("Register an inbound controller in Workers before granting access.")
        values = grant or dict(endpoint=providers.DEFAULT_ENDPOINT, model="", max_requests=1)
        self.local_endpoint.setText(values["endpoint"])
        self.local_model.clear()
        self.local_model.setEditText(values["model"])
        self.local_limit.setValue(values["max_requests"])
        self.local_result.clear()
        self.update_buttons()

    def show_worker(self):
        entry = self._worker()
        self.checked_peer = None
        self.remote_title.setText(entry["name"] if entry else "No registered workers")
        self.remote_address.setText(entry["address"] if entry else "—")
        self.remote_pin.setPlainText(entry["fingerprint"] if entry else "")
        self.remote_model.setText("—")
        self.remote_limit.setText("—")
        self.remote_result.setText("Register an inference worker in Workers." if not entry else
                                   "Check this worker for the model it grants to this controller.")
        self.update_buttons()

    def _worker(self):
        return self.outbound.get(self._name(self.remote_peers))

    def _draft(self):
        return dict(model=self.local_model.currentText().strip(), endpoint=self.local_endpoint.text().strip(),
                    max_requests=self.local_limit.value())

    def update_buttons(self):
        idle = self.job is None
        name = self._name(self.local_peers)
        _, grant = self.inbound.get(name, (None, None))
        draft = self._draft()
        self.local_check.setEnabled(idle and bool(draft["endpoint"]))
        self.save_grant.setEnabled(idle and bool(name and draft["model"] and draft["endpoint"]) and draft != grant)
        self.remove_grant.setEnabled(idle and bool(grant))
        self.remote_check.setEnabled(idle and self._worker() is not None)
        self.launch.setEnabled(idle and self.checked_peer is not None)
        self.reload_button.setEnabled(idle)
        self.route_peers.setEnabled(idle)
        self.route_model.setEnabled(idle)
        self.route_gpu.setEnabled(idle)
        self.route_vram.setEnabled(idle and self.route_gpu.currentData() == "require")
        self.route_check.setEnabled(idle and bool(self.route_model.text().strip()) and
                                    1 <= len(self._selected_workers()) <= model_routing.MAX_WORKERS)
        candidate = self._route_candidate()
        self.route_launch.setEnabled(idle and bool(candidate and candidate["state"] == "available" and
                                                    model_routing.is_fresh(candidate)))

    def _selected_workers(self):
        names = [item.data(Qt.UserRole) for item in self.route_peers.findItems("*", Qt.MatchWildcard)
                 if item.checkState() == Qt.Checked]
        return {name: self.route_destinations[name] for name in names if name in self.route_destinations}

    def _route_candidate(self):
        item = self.route_results.currentItem()
        if item is not None:
            return item.data(0, Qt.UserRole)
        return None

    def reset_routes(self):
        self.comparison = None
        self.route_timer.stop()
        self.route_results.clear()
        count = len(self._selected_workers())
        if not self.route_destinations:
            text = "Register inference workers in Workers to compare them."
        elif count > model_routing.MAX_WORKERS:
            text = f"Include up to {model_routing.MAX_WORKERS} workers."
        else:
            text = "Choose workers and enter an exact model ID. The comparison sends only metadata requests."
        self.route_note.setText(text)
        self.route_detail.clear()
        self.update_buttons()

    def check_routes(self):
        if not self.route_check.isEnabled():
            return
        self.reset_routes()
        mission = self.mission
        destinations, model = self._selected_workers(), self.route_model.text()
        policy = self.route_gpu.currentData()
        minimum = self.route_vram.value() if policy == "require" else 0
        self.route_note.setText(f"Checking {len(destinations)} pinned worker registrations…")
        self._start(("route", None, None), lambda: model_routing.compare(
            mission, destinations, model, gpu_policy=policy, min_vram_mib=minimum))

    def show_routes(self, report):
        self.comparison = report
        statuses = dict(available="Available", unavailable="Unavailable", changed="Changed",
                        busy="Busy", stale="Expired")
        for candidate in report["workers"]:
            name, free, state = candidate["name"], candidate["free_requests"], candidate["state"]
            item = W.QTreeWidgetItem((name, f"{free} / {candidate['max_requests']}" if free is not None else "—",
                                      f"{candidate['latency_ms']} ms" if free is not None else "—",
                                      statuses.get(state, "Ineligible")))
            item.setData(0, Qt.UserRole, candidate)
            item.setToolTip(3, candidate["reason"])
            self.route_results.addTopLevelItem(item)
        self.route_results.setCurrentItem(self.route_results.topLevelItem(0))
        self.refresh_routes()

    def refresh_routes(self):
        if self.comparison is None:
            return
        now = time.time()
        recommended, expirations = None, []
        for index in range(self.route_results.topLevelItemCount()):
            item = self.route_results.topLevelItem(index)
            candidate = item.data(0, Qt.UserRole)
            if candidate["state"] != "available":
                continue
            if model_routing.is_fresh(candidate, now=now):
                item.setText(3, "Available" if recommended else "Recommended")
                recommended = recommended or candidate["name"]
                expirations.append(candidate["checked_at"] + model_routing.MAX_AGE)
            else:
                item.setText(3, "Expired")
                item.setToolTip(3, model_routing.MESSAGES["stale"])
        if recommended:
            preference = "GPU preference, " if self.comparison["gpu_policy"] == "prefer" else ""
            self.route_note.setText(f"{recommended} is recommended by {preference}free requests, response time "
                                    "and worker name, in that order.")
            self.route_timer.start(max(1, int((min(expirations) - now) * 1000) + 1))
        elif self.comparison["recommended_worker"]:
            self.route_note.setText("The comparison expired. Compare selected workers again.")
        else:
            self.route_note.setText("No selected worker can serve this model under the requested conditions.")
        self.show_route()

    def show_route(self):
        candidate = self._route_candidate()
        if not candidate:
            self.route_detail.clear()
        else:
            fresh = model_routing.is_fresh(candidate)
            reason = candidate["reason"] if fresh else model_routing.MESSAGES["stale"]
            model = workers.display_text(candidate["granted_model"], 256)
            available_gpu = candidate["gpu"]
            hardware = "No available GPU" if available_gpu and not available_gpu["count"] else gpu.describe(available_gpu)
            details = [reason, model, hardware]
            self.route_detail.setText(" · ".join(detail for detail in details if detail))
        self.update_buttons()

    def review_route(self):
        if not self.route_launch.isEnabled():
            return
        candidate = self._route_candidate()
        name, model = candidate["name"], self.comparison["model"]
        fingerprint, (address, port, _), _ = candidate["destination"]
        message = (f"Use {name} for {workers.display_text(model, 256)}?\n\n"
                   f"Peer address  {address}:{port}\nSHA-256  {fingerprint}\n\n"
                   "The VM stays on this computer. The worker receives prompts and tool output, "
                   "which can include code.")
        if confirm(self, "Review shared model worker", message, "Set up coding agent"):
            try:
                self.selection = model_routing.approve(self.mission, self.comparison, name, expected_model=model)
            except (OSError, LookupError, ValueError) as exc:
                self.reset_routes()
                self.route_note.setText(workers.display_text(str(exc), 300))
                return
            self.selection["route"] = self.comparison
            super().accept()

    def reset_local_check(self):
        model = self.local_model.currentText()
        self.local_model.clear()
        self.local_model.setEditText(model)
        self.local_result.clear()
        self.update_buttons()

    def review_grant(self):
        name = self._name(self.local_peers)
        if not self.save_grant.isEnabled():
            return
        binding, current = self.inbound[name]
        draft = self._draft()
        try:
            shared_model.validate(draft["model"], name)
            draft["endpoint"] = providers._local_url(draft["endpoint"])
            if draft == current:
                self.local_result.setText("These settings are already saved.")
                return
            action = "Update grant" if current else "Grant access"
            model = workers.display_text(draft["model"], 256)
            message = (f"Allow {name} to request inference with {model}.\n\n"
                       f"SHA-256  {binding[0]}\n"
                       f"Endpoint  {draft['endpoint']}\n"
                       f"Concurrent requests  {draft['max_requests']}")
            if confirm(self, action, message, action):
                shared_model.grant(self.mission, name, **draft, expected=binding)
                self.reload()
                self.local_result.setText("Inference grant saved.")
        except PermissionError as exc:
            self.reload()
            self.local_result.setText(str(exc))
        except (OSError, ValueError, LookupError) as exc:
            self.local_result.setText(workers.display_text(str(exc), 300))

    def revoke_grant(self):
        name = self._name(self.local_peers)
        if not self.remove_grant.isEnabled():
            return
        binding, grant = self.inbound[name]
        model = workers.display_text(grant["model"], 256)
        if confirm(self, "Revoke inference grant", f"Remove {name}’s access to {model}?\n\n"
                   f"SHA-256  {binding[0]}\n"
                   "The model server may finish a request it already received.", "Revoke grant"):
            try:
                shared_model.revoke(self.mission, name, expected=binding)
            except (OSError, LookupError, ValueError) as exc:
                message = workers.display_text(str(exc), 300)
            else:
                message = "Inference grant revoked."
            self.reload()
            self.local_result.setText(message)

    def check_local(self):
        if not self.local_check.isEnabled():
            return
        endpoint = self.local_endpoint.text().strip()
        self.local_result.setText("Checking the local model list…")
        self._start(("local", self._name(self.local_peers), endpoint),
                    lambda: providers.local_models(endpoint))

    def check_remote(self):
        if not self.remote_check.isEnabled():
            return
        entry = self._worker()
        name, destination = entry["name"], (entry["fingerprint"], entry["endpoint"])
        mission = self.mission
        self.show_worker()
        self.remote_result.setText("Checking the selected worker’s grant…")
        self._start(("remote", name, destination),
                    lambda: shared_model.inspect(mission, name, expected_peer=destination))

    def _start(self, key, work):
        self.job = Job(key, work)
        self.job.signals.done.connect(self._checked, Qt.QueuedConnection)
        C.QThreadPool.globalInstance().start(self.job)
        self.update_buttons()

    @C.Slot(object, object, object)
    def _checked(self, key, result, error):
        self.job = None
        kind, name, target = key
        if kind == "route":
            if error is not None:
                self.route_note.setText(workers.display_text(error, 300))
            else:
                self.show_routes(result)
        elif kind == "local" and name == self._name(self.local_peers) and target == self.local_endpoint.text().strip():
            if error is not None:
                self.local_result.setText(workers.display_text(error, 300))
            else:
                selected = self.local_model.currentText().strip()
                self.local_model.clear()
                self.local_model.addItems(result)
                self.local_model.setEditText(selected or (result[0] if len(result) == 1 else ""))
                if selected:
                    model = workers.display_text(selected, 256)
                    text = (f"The local server lists {model}." if selected in result else
                            f"The local model list omits {model}.")
                else:
                    text = (f"The local server lists {len(result)} models." if result else
                            "The local server reported an empty model list.")
                self.local_result.setText(text)
        elif kind == "remote" and name == self._name(self.remote_peers):
            if error is not None:
                self.remote_result.setText(workers.display_text(error, 300))
            elif result is None:
                self.remote_result.setText("This worker has no inference grant for this controller.")
            else:
                self.checked_peer = (name, target, result["model"])
                self.remote_model.setText(workers.display_text(result["model"], 256))
                self.remote_limit.setText(str(result["max_requests"]))
                self.remote_result.setText("Grant confirmed by the pinned worker.")
        self.update_buttons()

    def accept(self):
        if not self.launch.isEnabled() or self.checked_peer is None:
            return
        name, destination, model = self.checked_peer
        try:
            if peers.destination(self.mission, name) != destination:
                raise PermissionError
        except (OSError, ValueError, LookupError):
            self.reload()
            self.remote_result.setText("The worker registration changed. Check its grant again.")
            return
        self.selection = dict(provider="peer", model=model, endpoint=name, expected_peer=destination)
        super().accept()


def _gib(mib):
    return f"{mib / 1024:.1f} GiB"


def model_headroom():
    """Budget one new Linux guest while retaining desktop and live memory headroom."""
    total = scheduler.total_mib()
    available = scheduler.available_mib()
    group = scheduler.cgroup()
    limit = group["memory_mib"] if group else None
    if limit is not None:
        total = min(total, limit)
    budget = min(total - scheduler.DESKTOP_MIB, available - scheduler.HEADROOM_MIB)
    return available, max(0, budget - scheduler.VM_MIB)


class LocalModelManager(W.QDialog):
    """Review model setup and return launch defaults through selection."""

    def __init__(self, parent, mission=None):
        super().__init__(parent, windowTitle="Model setup")
        self.mission, self.selection, self.job = mission, None, None
        self.resize(760, 500)
        layout = column(self, 22)
        layout.addWidget(label("Model setup", "modelTitle"))
        self.setStyleSheet(STYLE)
        self.tabs = W.QTabWidget()
        layout.addWidget(self.tabs, 1)
        self._device_page()
        self._api_page()
        self._shared_page()
        self.result = label("", "muted", True)
        layout.addWidget(self.result)
        layout.addLayout(row(None, button("Close", self.reject)))
        for control in self.findChildren(W.QPushButton):
            control.setAutoDefault(False)
        self.refresh()

    def _tab(self, title):
        page = W.QWidget()
        self.tabs.addTab(page, title)
        return column(page, 14)

    def _device_page(self):
        layout = self._tab("On device")
        self.resources = label("", "muted", True)
        self.recommendation = label("", wrap=True)
        layout.addWidget(self.resources)
        layout.addWidget(self.recommendation)
        layout.addWidget(label(f"{device.MODEL} Q8 · {_gib(model_install.DOWNLOAD_BYTES / 2**20)} download "
                               f"· {_gib(scheduler.MODEL_MIB)} estimated RAM · Linux x86-64 CPU",
                               "modelSection", True))
        layout.addWidget(label("The bundled runtime uses the CPU and runs offline after installation. "
                               "Choose Local API for a separately managed model or GPU runtime.", wrap=True))
        self.state = label("", "muted", True)
        layout.addWidget(self.state)
        self.install_button = button("Install…", self.install_bundle)
        self.verify_button = button("Verify…", self.verify_bundle)
        self.remove_button = button("Remove…", self.remove_bundle)
        self.device_button = button("Use on-device model", self.use_device, "primary")
        self.refresh_button = button("Refresh estimates", self.refresh)
        layout.addLayout(row(self.install_button, self.verify_button, self.remove_button, None))
        layout.addStretch()
        layout.addLayout(row(self.refresh_button, None, self.device_button))

    def _api_page(self):
        layout = self._tab("Local API")
        layout.addWidget(label("Connect an OpenAI-compatible server on this computer. The server receives "
                               "the task and guest output and can forward requests.", wrap=True))
        layout.addWidget(label("Larger downloads are managed by your server. As a starting estimate, "
                               "a 7–8B model at 4-bit quantization may need 4–6 GiB of download space "
                               "and 6–10 GiB of RAM or VRAM. Check the server’s backend and context settings.",
                               "muted", True))
        self.endpoint = W.QLineEdit(providers.DEFAULT_ENDPOINT, maxLength=512)
        self.models = W.QComboBox()
        self.models.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.models.setMinimumContentsLength(18)
        form = _form()
        form.addRow("&Loopback URL", self.endpoint)
        form.addRow("&Model", self.models)
        layout.addLayout(form)
        self.api_check = button("Find models", self.check_api)
        self.api_button = button("Use local API model", self.use_api, "primary")
        layout.addLayout(row(self.api_check, None, self.api_button))
        layout.addStretch()
        self.endpoint.textChanged.connect(self.clear_api)
        self.models.currentIndexChanged.connect(self.update_controls)

    def _shared_page(self):
        layout = self._tab("Shared models")
        layout.addWidget(label("Use an inference grant from an approved worker. The task VM stays on "
                               "this computer and the worker receives prompts and tool output, which can include code.",
                               wrap=True))
        layout.addWidget(label("Dispatching the task to a worker moves the VM, checkout and execution to "
                               "that worker.", "muted", True))
        self.shared_button = button("Review approved workers…", self.open_shared)
        layout.addWidget(self.shared_button, alignment=Qt.AlignLeft)
        if self.mission is None:
            layout.addWidget(label("Open model setup from a project in Mission Control to review grants.",
                                   "muted", True))
        layout.addStretch()

    def refresh(self):
        available, budget = model_headroom()
        hardware = gpu.local()
        vram = hardware["vram_mib"]
        gpu_text = (f"{hardware['count']} accessible GPU(s), largest reported VRAM {_gib(vram)}"
                    if vram else f"{hardware['count']} accessible GPU(s), dedicated VRAM unknown")
        self.resources.setText(
            f"{_gib(available)} RAM available now. Estimated model budget {_gib(budget)} after desktop "
            f"headroom and a {_gib(scheduler.VM_MIB)} Linux VM. {gpu_text}.")
        if not model_install.supported():
            advice = "Use Local API or an approved shared model on this host."
        elif budget >= scheduler.MODEL_MIB:
            advice = "The compact CPU model fits the current memory estimate."
        else:
            advice = "Keep the available RAM for the desktop and VM. Consider an approved shared model."
        if hardware["count"]:
            if vram and vram >= 10 * 1024:
                advice += " A 7–8B model is an option if your Local API server supports this GPU and has enough free VRAM."
            else:
                advice += " Check the Local API server’s GPU backend and free VRAM before choosing a larger model."
        elif budget >= 10 * 1024:
            advice += " A larger CPU model is an option through Local API."
        self.recommendation.setText(advice)

        self.managed, self.storage_ok = False, True
        try:
            model_install.installed()
            self.managed = True
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            self.storage_ok = False
            self.state.setText(workers.display_text(str(exc), 300))
        self.ready = device.available()
        if self.managed:
            self.state.setText("Installed for your account." if self.ready else "Installed bundle needs repair.")
        elif self.storage_ok:
            self.state.setText("Existing checkout bundle found. Install to manage a per-user copy."
                               if self.ready else "On-device model is available to install."
                               if model_install.supported() else "Bundled runtime is unavailable on this platform.")
        self.install_button.setText("Update or repair…" if self.managed else "Install…")
        self.update_controls()

    def update_controls(self):
        idle = self.job is None
        self.install_button.setEnabled(idle and self.storage_ok and model_install.supported())
        self.verify_button.setEnabled(idle and (self.ready or self.managed))
        self.remove_button.setEnabled(idle and self.managed)
        self.device_button.setEnabled(idle and self.ready)
        self.refresh_button.setEnabled(idle)
        self.endpoint.setEnabled(idle)
        self.models.setEnabled(idle)
        self.api_check.setEnabled(idle and bool(self.endpoint.text().strip()))
        self.api_button.setEnabled(idle and self.models.currentIndex() >= 0)
        self.shared_button.setEnabled(idle and self.mission is not None)

    def install_bundle(self):
        action = "Update or repair" if self.managed else "Install"
        description = (f"{action} {device.MODEL} Q8 and the pinned CPU runtime in\n"
                       f"{model_install.directory()}\n\n"
                       f"Verified files can be reused. Missing files require up to "
                       f"{_gib(model_install.DOWNLOAD_BYTES / 2**20)} from GitHub and Hugging Face. "
                       "Keep free disk space for the staged download and extracted runtime.")
        if confirm(self, f"{action} on-device model", description, action):
            self._start("install", lambda: model_install.install(legacy=device.DIRECTORY),
                        "Preparing and verifying the pinned bundle…")

    def verify_bundle(self):
        if confirm(self, "Verify on-device model", "Read the local model and runtime files and verify their integrity.",
                   "Verify"):
            self._start("verify", device.verify, "Checking the local bundle…")

    def remove_bundle(self):
        if confirm(self, "Remove on-device model",
                   f"Remove the Kazeni-managed bundle at\n{model_install.directory()}?\n\n"
                   "A separate checkout bundle may still be available.", "Remove"):
            self._start("remove", model_install.remove, "Removing the managed bundle…")

    def clear_api(self):
        self.models.clear()
        self.result.clear()
        self.update_controls()

    def check_api(self):
        self.models.clear()
        endpoint = self.endpoint.text().strip()
        self._start("api", lambda: providers.local_models(endpoint), "Checking the loopback model list…")

    def _start(self, key, work, status):
        if self.job is not None:
            return
        self.result.setText(status)
        self.job = Job(key, work)
        self.job.signals.done.connect(self._finished, Qt.QueuedConnection)
        C.QThreadPool.globalInstance().start(self.job)
        self.update_controls()

    @C.Slot(object, object, object)
    def _finished(self, key, result, error):
        self.job = None
        if error is not None:
            message = workers.display_text(error, 300)
        elif key == "api":
            self.models.addItems(result)
            message = f"Found {len(result)} models." if result else "The server reported an empty model list."
        else:
            message = {"install": "Pinned CPU bundle installed and verified.",
                       "verify": "Local model and runtime verified.",
                       "remove": "Managed bundle removed."}[key]
        self.result.setText(message)
        self.refresh()

    def use_device(self):
        self._choose(dict(provider="device", model=device.MODEL, endpoint=""))

    def use_api(self):
        endpoint = providers._local_url(self.endpoint.text().strip())
        self._choose(dict(provider="local", model=self.models.currentText(), endpoint=endpoint))

    def _choose(self, selection):
        self.selection = selection
        self.accept()

    def open_shared(self):
        dialog = ModelManager(self, self.mission)
        dialog.tabs.setCurrentIndex(1)
        dialog.remote_peers.setFocus()
        accepted = dialog.exec()
        selection = dialog.selection
        dialog.deleteLater()
        if accepted and selection:
            self._choose(selection)

    def reject(self):
        if self.job is None:
            super().reject()

    def closeEvent(self, event):
        if self.job is None:
            super().closeEvent(event)
        else:
            event.ignore()
