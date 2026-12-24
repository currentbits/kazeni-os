"""Read-only, cursor-based Studio activity in Kazeni Connect."""
from collections import Counter, deque

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from . import studio_api, workers

KINDS = {"session": "Session", "dispatch": "Dispatch", "ci": "CI"}
HISTORY_LIMIT = 1024
POLL_MS = 1000


def _detail(item):
    if item.get("removed"):
        return "Left the monitored set"
    if item["kind"] == "session":
        parts = [
            f"Agent: {item['agent_state']}" if item.get("agent_state") else "",
            f"Outcome: {item['outcome']}" if item.get("outcome") else "",
            "Approval requested" if item.get("approval") else "",
            "Question pending" if item.get("question") else "",
            "Waiting" if item.get("waiting") else "",
        ]
        return " · ".join(filter(None, parts)) or "Session status"
    if item["kind"] == "ci":
        return " · ".join(f"{count} {state}" for state, count in sorted(item.get("jobs", {}).items())) or "No job counts"
    return "Saved worker dispatch status"


class _PageResult(C.QObject):
    # A pending worker may outlive the panel. Qt drops delivery to a deleted receiver.
    finished = C.Signal(object, object, object, object)


class ActivityPanel(W.QWidget):

    def __init__(self, parent, mission):
        super().__init__(parent)
        self.mission = mission
        self._source = None
        self._service = None
        self._cursor = None
        self._history = deque(maxlen=HISTORY_LIMIT)
        self._latest = {}
        self._generation = object()
        self._busy = False
        self._failed = False
        self._closed = False
        self._received = False
        self._replaying = False

        self.setStyleSheet("""
            QLabel#activityHeading {font-size: 19px; font-weight: 750; color: #f7f2e7}
            QLabel#activityStatus, QLabel#activityHint {color: #a9b8b8}
            QFrame#activityCard {background: #172224; border: 1px solid #304244; border-radius: 8px}
            QLabel#activityCount {font-size: 22px; font-weight: 750; color: #92d8bd}
            QTreeWidget {background: #121b1d; color: #f7f2e7; alternate-background-color: #182224;
                         border: 1px solid #304244; border-radius: 6px}
            QHeaderView::section {background: #202b2d; color: #d3dddb; border: 0; padding: 6px}
            QTreeWidget::item {padding: 4px 2px}
            QTreeWidget::item:selected {background: #35514d; color: #fff9ed}
        """)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)
        heading = W.QHBoxLayout()
        title = W.QLabel("Project activity")
        title.setObjectName("activityHeading")
        self.status = W.QLabel()
        self.status.setTextFormat(C.Qt.TextFormat.PlainText)
        self.status.setObjectName("activityStatus")
        heading.addWidget(title)
        heading.addStretch()
        heading.addWidget(self.status)
        layout.addLayout(heading)

        controls = W.QHBoxLayout()
        self.sources = W.QComboBox()
        self.sources.setAccessibleName("Activity source")
        self.sources.setMinimumContentsLength(14)
        self.sources.setSizeAdjustPolicy(W.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.connect_button = W.QPushButton("Open feed")
        self.connect_button.clicked.connect(self._open_source)
        self.pause = W.QPushButton("Pause")
        self.pause.setCheckable(True)
        self.pause.toggled.connect(self._pause_changed)
        self.follow = W.QCheckBox("Follow latest")
        self.follow.setChecked(True)
        self.follow.toggled.connect(self._follow_changed)
        self.filter = W.QComboBox()
        self.filter.setAccessibleName("Event kind")
        self.filter.addItem("All kinds", None)
        for key, name in KINDS.items():
            self.filter.addItem(name, key)
        self.filter.currentIndexChanged.connect(self._render)
        for widget in (self.sources, self.connect_button, self.pause, self.follow):
            controls.addWidget(widget)
        controls.addStretch()
        controls.addWidget(self.filter)
        layout.addLayout(controls)

        cards = W.QHBoxLayout()
        self.counts = {}
        for key, name in (*KINDS.items(), ("attention", "Needs attention")):
            card = W.QFrame()
            card.setObjectName("activityCard")
            card_layout = W.QVBoxLayout(card)
            card_layout.setContentsMargins(12, 6, 12, 7)
            card_layout.setSpacing(0)
            count = W.QLabel("—")
            count.setObjectName("activityCount")
            count.setAccessibleName(f"{name} count")
            self.counts[key] = count
            card_layout.addWidget(W.QLabel(name if key == "attention" else f"{name} records"))
            card_layout.addWidget(count)
            cards.addWidget(card, 1)
        layout.addLayout(cards)

        self.history = W.QTreeWidget()
        self.history.setAccessibleName("Activity history")
        self.history.setHeaderLabels(["Sequence", "Kind", "Record", "Status", "Details"])
        self.history.setRootIsDecorated(False)
        self.history.setAlternatingRowColors(True)
        self.history.setUniformRowHeights(True)
        for column, width in enumerate((78, 88, 125, 112)):
            self.history.setColumnWidth(column, width)
        layout.addWidget(self.history, 1)
        self.hint = W.QLabel()
        self.hint.setObjectName("activityHint")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)

        self.timer = C.QTimer(self)
        self.timer.setInterval(POLL_MS)
        self.timer.timeout.connect(self._poll)
        self._load_sources()
        self._render()
        self._status()

    def _load_sources(self):
        chosen = self.sources.currentData()
        self.sources.clear()
        self.sources.addItem("Local project", None)
        try:
            rows = workers.registrations(self.mission)
        except (OSError, ValueError):
            self.sources.setToolTip("Could not read the local worker registrations.")
            return
        self.sources.setToolTip("Select a source and open its feed.")
        for row in rows:
            if row["kind"] == "worker":
                self.sources.addItem(row["name"], row["name"])
        if (index := self.sources.findData(chosen)) >= 0:
            self.sources.setCurrentIndex(index)

    def _open_source(self):
        self._source = self.sources.currentData()
        self._generation = object()
        self._service = None
        self._failed = False
        self._reset()
        self._render()
        self._poll()

    def _reset(self):
        self._cursor = None
        self._received = False
        self._replaying = False
        self.history.clear()
        self._history.clear()
        self._latest.clear()

    def _pause_changed(self, paused):
        self.pause.setText("Resume" if paused else "Pause")
        self._poll()

    def _follow_changed(self, follow):
        if follow:
            self.history.scrollToBottom()

    def _eligible(self):
        return self.isVisible() and self.window().isActiveWindow() and not self.pause.isChecked()

    def refresh(self):
        if not self._closed:
            self._load_sources()
            self._poll()

    def showEvent(self, event):
        super().showEvent(event)
        if not self._closed:
            self.timer.start()
            self.refresh()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def shutdown(self):
        self._closed = True
        self.timer.stop()
        self._generation = object()
        self._service = None

    def _poll(self):
        self._status()
        if self._closed or self._busy or self._failed or not self._eligible():
            return
        self._busy = True
        self._status()
        generation, service, worker = self._generation, self._service, self._source
        mission, cursor = self.mission, self._cursor
        result = _PageResult()
        result.finished.connect(self._receive, C.Qt.ConnectionType.QueuedConnection)

        def read():
            try:
                if service is None:
                    pinned = studio_api.Service(mission, allow_private=True, worker=worker)
                else:
                    pinned = service
                args = {"limit": 100}
                if cursor is not None:
                    args["cursor"] = cursor
                page, _ = pinned.call("events", args)
                if (not isinstance(page, dict) or not isinstance(page.get("cursor"), str)
                        or not isinstance(page.get("items"), list)
                        or type(page.get("more")) is not bool or type(page.get("reset")) is not bool
                        or (page["more"] and page["cursor"] == cursor)
                        or any(not isinstance(item, dict) or item.get("kind") not in KINDS
                               or not isinstance(item.get("id"), str)
                               or type(item.get("sequence")) is not int for item in page["items"])):
                    raise ValueError("Invalid Studio event page")
            except Exception:
                result.finished.emit(generation, None, None, True)
            else:
                result.finished.emit(generation, pinned, page, False)

        C.QThreadPool.globalInstance().start(read)

    @C.Slot(object, object, object, object)
    def _receive(self, generation, service, page, failed):
        self._busy = False
        if self._closed:
            return
        if generation is not self._generation:
            self._poll()
            return
        if failed:
            self._failed = True
            self._service = None
            self._reset()
            self._render()
        else:
            # Keep the registration pinned even when a page completes during a pause.
            self._service = service
            if self._eligible():
                if page["reset"]:
                    self._reset()
                self._cursor = page["cursor"]
                first = not self._received
                was_replaying = self._replaying
                self._received = True
                self._replaying = page["more"]
                for item in page["items"]:
                    key = (item["kind"], item["id"])
                    if item.get("removed"):
                        self._latest.pop(key, None)
                    else:
                        self._latest[key] = item
                    self._history.append(item)
                if first or page["reset"] or page["items"] or was_replaying != self._replaying:
                    self._render()
                if page["more"]:
                    self._poll()
        self._status()

    def _status(self):
        source = self._source or "Local project"
        if self._failed:
            state = "Disconnected"
        elif not self._eligible():
            state = "Paused"
        elif not self._received:
            state = "Opening feed…"
        elif self._replaying:
            state = "Reading history…"
        else:
            state = "Live"
        self.status.setText(f"{source}  ·  {state}")

    def _render(self):
        totals = Counter(kind for kind, _ in self._latest)
        totals["attention"] = sum(bool(item.get("approval") or item.get("question") or item.get("waiting"))
                                  for item in self._latest.values())
        for key, label in self.counts.items():
            label.setText(str(totals[key]) if self._received else "—")
        scrollbar = self.history.verticalScrollBar()
        position = scrollbar.value()
        selected = self.history.currentItem()
        sequence = selected.text(0) if selected else None
        self.history.clear()
        kind = self.filter.currentData()
        for item in self._history:
            if kind is not None and item["kind"] != kind:
                continue
            state = "Removed" if item.get("removed") else str(item.get("state", "unknown")).capitalize()
            record = item["id"]
            detail = _detail(item)
            row = W.QTreeWidgetItem([str(item["sequence"]), KINDS[item["kind"]], record[:12], state, detail])
            row.setToolTip(2, record)
            row.setToolTip(4, detail)
            if state.lower() in {"failed", "error", "rejected"}:
                row.setForeground(3, G.QColor("#ffb17a"))
            elif state.lower() in {"running", "passed", "succeeded"}:
                row.setForeground(3, G.QColor("#92d8bd"))
            self.history.addTopLevelItem(row)
            if row.text(0) == sequence:
                self.history.setCurrentItem(row)
        if self.follow.isChecked():
            self.history.scrollToBottom()
        else:
            scrollbar.setValue(position)
        if self._failed:
            hint = "Could not read activity. Check the source’s registration and Studio events grant, then open the feed again."
        elif not self._received:
            hint = "Activity appears here when the feed opens."
        elif self._replaying:
            hint = "Reading retained observations. Counts may change as history loads."
        elif not self.history.topLevelItemCount():
            hint = "No matching observations." if self._history else "No activity recorded for this project yet."
        else:
            hint = "Counts reflect the latest retained observations. Select a row to review its status."
        self.hint.setText(hint)
