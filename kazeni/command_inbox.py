"""Owner-local approvals and question routing for the Agent Command Centre."""

import re
from collections import Counter

from PySide6 import QtCore as C, QtWidgets as W

from . import studio_api


class _DecisionSignals(C.QObject):
    finished = C.Signal(str)


class _Decision(C.QRunnable):
    def __init__(self, service, arguments):
        super().__init__()
        self.service = service
        self.arguments = arguments
        self.signals = _DecisionSignals()

    def run(self):
        message = ""
        try:
            self.service.call("package_decide", self.arguments)
        except Exception as exc:
            _, message = studio_api.error(exc)
        self.signals.finished.emit(message)


def _label(name="", text=""):
    label = W.QLabel(text)
    label.setObjectName(name)
    label.setTextFormat(C.Qt.TextFormat.PlainText)
    return label


class InboxPanel(W.QWidget):
    open_session = C.Signal(str)
    review_delegation = C.Signal(str)
    changed = C.Signal()

    def __init__(self, parent, service):
        super().__init__(parent)
        self._service = service
        self._closed = False
        self._rows = ()
        self._handled = set()
        self._review = None
        self._pending = None

        self.setStyleSheet("""
            QLabel#inboxTitle {font-size: 22px; font-weight: bold; color: #f7f2e7}
            QLabel#inboxKind {color: #ffb17a; font-weight: bold}
            QLabel#inboxSummary, QLabel#inboxBody {color: #b7c8c8}
            QLabel#inboxStatus {color: #ffbf9b}
            QLabel#inboxEmptyMark {font-size: 30px; color: #92d8bd}
            QFrame#inboxCard, QListWidget#inboxQueue {
                background: #192325; border: 1px solid #304244; border-radius: 12px
            }
            QListWidget#inboxQueue {padding: 5px}
            QListWidget#inboxQueue::item {padding: 6px 9px; border-radius: 6px}
            QListWidget#inboxQueue::item:selected {background: #314442; color: #f7f2e7}
            QPushButton#inboxConfirm {background: #ffb17a; color: #211b17; font-weight: bold}
            QPushButton#inboxConfirm:focus {border: 2px solid #f7f2e7}
            QPushButton#inboxConfirm:disabled {background: #364341; color: #a9b8b8}
        """)

        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 12)
        layout.setSpacing(10)
        header = W.QHBoxLayout()
        header.addWidget(_label("inboxTitle", "Approvals inbox"))
        header.addStretch()
        self.summary = _label("inboxSummary")
        header.addWidget(self.summary)
        layout.addLayout(header)

        self.pages = W.QStackedWidget()
        layout.addWidget(self.pages, 1)
        empty = W.QFrame(objectName="inboxCard")
        empty_layout = W.QVBoxLayout(empty)
        empty_layout.addStretch()
        for name, value in (
            ("inboxEmptyMark", "✓"),
            ("inboxTitle", "You’re all caught up"),
            ("inboxBody", "Package requests, agent questions and delegations will appear here."),
        ):
            label = _label(name, value)
            label.setWordWrap(True)
            label.setAlignment(C.Qt.AlignmentFlag.AlignCenter)
            empty_layout.addWidget(label)
        empty_layout.addStretch()
        self.pages.addWidget(empty)

        content = W.QWidget()
        columns = W.QHBoxLayout(content)
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(10)
        self.queue = W.QListWidget(objectName="inboxQueue")
        self.queue.setAccessibleName("Pending approvals and agent questions")
        self.queue.setMaximumWidth(260)
        self.queue.setMinimumWidth(185)
        columns.addWidget(self.queue, 2)
        card = W.QFrame(objectName="inboxCard")
        columns.addWidget(card, 3)
        self.pages.addWidget(content)

        details = W.QVBoxLayout(card)
        details.setContentsMargins(15, 15, 15, 15)
        self.kind = _label("inboxKind")
        self.title = _label("inboxTitle")
        self.body = _label("inboxBody")
        self.body.setWordWrap(True)
        self.identity = _label("inboxBody")
        self.identity.setWordWrap(True)
        self.identity.setTextInteractionFlags(C.Qt.TextInteractionFlag.TextSelectableByMouse)
        for label in (self.kind, self.title, self.body, self.identity):
            details.addWidget(label)
        details.addStretch()

        self.review_text = _label("inboxKind")
        self.review_text.setWordWrap(True)
        details.addWidget(self.review_text)
        actions = W.QHBoxLayout()
        self.inspect = W.QPushButton("Open session")
        self.approve = W.QPushButton("Review approval")
        self.deny = W.QPushButton("Review denial")
        self.cancel = W.QPushButton("Back")
        self.confirm = W.QPushButton(objectName="inboxConfirm")
        self.confirm.setAutoDefault(False)
        for button in (self.inspect, self.approve, self.deny, self.cancel, self.confirm):
            actions.addWidget(button)
        actions.addStretch()
        details.addLayout(actions)

        self.status = _label("inboxStatus")
        self.status.setWordWrap(True)
        self.status.hide()
        layout.addWidget(self.status)
        self.queue.currentItemChanged.connect(self._selection_changed)
        self.inspect.clicked.connect(self._open_selected)
        self.approve.clicked.connect(lambda: self._start_review(True))
        self.deny.clicked.connect(lambda: self._start_review(False))
        self.cancel.clicked.connect(self._cancel_review)
        self.confirm.clicked.connect(self._submit)
        self.set_requests(())

    def set_requests(self, rows):
        """Refresh from a local pending_requests snapshot, preserving exact selections."""
        if self._closed:
            return
        requests = []
        for row in rows:
            session = row.get("session")
            if not isinstance(session, str) or not re.fullmatch(r"[0-9a-f]{24}", session):
                continue
            if row.get("kind") == "package" and row.get("package") in ("tree", "ripgrep"):
                request_id = row.get("request_id")
                if not isinstance(request_id, str) or not re.fullmatch(r"[0-9a-f]{32}", request_id):
                    request_id = None
                requests.append(("package", session, row["package"], request_id))
            elif row.get("kind") == "delegation":
                requests.append(("delegation", session, None, row.get("request_id")))
            elif row.get("kind") == "question":
                turn = row.get("turn")
                requests.append(("question", session, None, turn if isinstance(turn, (str, int)) else None))

        self._handled.intersection_update(requests)
        self._show_requests(tuple(row for row in dict.fromkeys(requests) if row not in self._handled))

    def _show_requests(self, visible):
        if visible == self._rows and self.summary.text():
            return

        selected = self._selected()
        if self._review and self._review[0] not in visible:
            self._review = None
            self._show_status("The package request changed. Review the current request.")
        self._rows = visible
        counts = Counter(row[0] for row in visible)
        parts = []
        for kind, plural in (("package", "packages"), ("question", "questions"), ("delegation", "delegations")):
            if counts[kind]:
                parts.append(f"{counts[kind]} {kind if counts[kind] == 1 else plural}")
        self.summary.setText("  ·  ".join(parts) or "No pending requests")
        with C.QSignalBlocker(self.queue):
            self.queue.clear()
            for row in visible:
                kind, session, package, _ = row
                title = package or {"question": "Agent question", "delegation": "Delegation request"}[kind]
                item = W.QListWidgetItem(f"{title}\nSession {session[:10]}")
                item.setData(C.Qt.ItemDataRole.UserRole, row)
                self.queue.addItem(item)
            if visible:
                self.queue.setCurrentRow(visible.index(selected) if selected in visible else 0)
        self.pages.setCurrentIndex(int(bool(visible)))
        self._show_details()

    def _selected(self):
        item = self.queue.currentItem()
        return item.data(C.Qt.ItemDataRole.UserRole) if item else None

    def _selection_changed(self):
        self._review = None
        self._show_details()

    def _show_details(self):
        row = self._selected()
        if row is None:
            return
        kind, session, package, request_id = row
        package_request = kind == "package"
        if package_request:
            title, badge = f"Install {package}", "Package request"
            body = "Approval lets the agent install this bundled package inside its coding desktop."
            action = "Open session"
        elif kind == "delegation":
            title, badge = "Review a follow-up task", "Delegation request"
            body = "Open the session’s delegation review to inspect the proposed task and its limits."
            action = "Review delegation"
        else:
            title, badge = "Waiting for your answer", "Agent question"
            body = "Open the session to read the question in context and reply."
            action = "Open conversation"
        self.kind.setText(badge)
        self.title.setText(title)
        self.body.setText(body)
        self.identity.setText(f"Session  {session}" + (
            f"\nRequest  {request_id}" if package_request and request_id else ""))
        reviewing = self._review is not None
        can_decide = bool(request_id and self._service.allow_write and not self._closed and not self._pending)
        self.inspect.setText(action)
        self.inspect.setVisible(not reviewing)
        self.approve.setVisible(package_request and not reviewing)
        self.deny.setVisible(package_request and not reviewing)
        for button in (self.approve, self.deny, self.confirm):
            button.setEnabled(can_decide)
        self.cancel.setVisible(reviewing)
        self.confirm.setVisible(reviewing)
        self.review_text.setVisible(reviewing or (package_request and not request_id))
        if reviewing:
            approve = self._review[1]
            self.review_text.setText(f"Confirm {package} installation for this session?" if approve
                                     else f"Decline this request to install {package}?")
            self.confirm.setText("Confirm approval" if approve else "Confirm denial")
        elif package_request and not request_id:
            self.review_text.setText("Waiting for a verifiable package request.")

    def _open_selected(self):
        selected = self._selected()
        if selected and not self._closed:
            signal = self.review_delegation if selected[0] == "delegation" else self.open_session
            signal.emit(selected[1])

    def _start_review(self, approve):
        selected = self._selected()
        if (self._closed or self._pending or not self._service.allow_write
                or not selected or selected[0] != "package" or not selected[3]):
            return
        self._review = (selected, approve)
        self._show_status("")
        self._show_details()
        self.cancel.setFocus()

    def _cancel_review(self):
        self._review = None
        self._show_details()

    def _submit(self):
        if self._closed or self._pending or not self._review or not self._service.allow_write:
            return
        row, approve = self._review
        if row not in self._rows or row != self._selected():
            self._cancel_review()
            return
        _, session, package, request_id = row
        self._review = None
        self._pending = row, approve
        self._show_status("Recording your decision…")
        self._show_details()
        job = _Decision(self._service, dict(session=session, package=package,
                                            request_id=request_id, approve=approve))
        job.signals.finished.connect(self._decision_finished, C.Qt.ConnectionType.QueuedConnection)
        C.QThreadPool.globalInstance().start(job)

    @C.Slot(str)
    def _decision_finished(self, message):
        if self._closed:
            return
        row, approve = self._pending
        self._pending = None
        if not message:
            if row in self._rows:
                self._handled.add(row)
                self._show_requests(tuple(request for request in self._rows if request != row))
            self._show_status(f"{row[2]} request {'approved' if approve else 'denied'}.")
        else:
            self._show_status(message)
        self._show_details()
        self.changed.emit()

    def _show_status(self, message):
        self.status.setText(message)
        self.status.setVisible(bool(message))

    def shutdown(self):
        self._closed = True
        self._review = None
        self.setEnabled(False)
