"""Native failure review for Mission Control and Studio Fleet."""
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .ci_diagnostics import review_job, source_file
from .ci_repair import propose_repair
from .mission_ui import button, column, label, row


class FailureReview(W.QDialog):
    def __init__(self, parent, repo, review, proposal=None):
        super().__init__(parent)
        self.repo = repo
        self.review = review
        self.source = None
        self.repair = None
        self.setWindowTitle("CI failure diagnostics")
        self.resize(820, 600)
        self.setMinimumSize(570, 440)
        layout = column(self, 22)
        layout.addWidget(label("Failure diagnostics", "heading"))
        parts = (review.job, review.state.capitalize(), f"Run revision {review.commit}" if review.commit else "")
        layout.addWidget(label(" · ".join(filter(None, parts)), "muted", True))
        if review.error or review.steps:
            layout.addWidget(label("\n".join(filter(None, (review.error, *review.steps))), wrap=True))

        self.messages = W.QTreeWidget()
        self.messages.setHeaderLabels(["Severity", "Location", "Message"])
        self.messages.setRootIsDecorated(False)
        self.messages.setUniformRowHeights(True)
        self.messages.setSelectionMode(W.QAbstractItemView.SingleSelection)
        self.messages.header().setSectionResizeMode(0, W.QHeaderView.ResizeToContents)
        self.messages.header().resizeSection(1, 200)
        for diagnostic in review.diagnostics:
            self.messages.addTopLevelItem(W.QTreeWidgetItem(
                [diagnostic.level.capitalize(), str(diagnostic.location or ""), diagnostic.message]))
        if review.diagnostics:
            layout.addWidget(self.messages, 2)
        else:
            self.messages.hide()
            layout.addWidget(label("No recognized compiler, linter or test messages.", "muted", True))

        self.message = W.QPlainTextEdit(objectName="code", readOnly=True)
        self.message.setMaximumHeight(76)
        self.message.hide()
        layout.addWidget(self.message)
        if review.excerpt:
            layout.addWidget(label("Log excerpt · " + review.excerpt_step, "caption"))
            excerpt = W.QPlainTextEdit(objectName="code", readOnly=True, lineWrapMode=W.QPlainTextEdit.NoWrap)
            excerpt.setPlainText(review.excerpt)
            excerpt.moveCursor(G.QTextCursor.Start)
            layout.addWidget(excerpt, 1)
        else:
            layout.addWidget(label("No saved step output is available on this host.", "muted", True))
        if review.limited:
            layout.addWidget(label("Some output or messages exceeded the review limits.", "muted", True))

        self.source_hint = label("", "muted", True)
        self.source_hint.hide()
        self.source_hint.setTextInteractionFlags(C.Qt.TextSelectableByMouse)
        layout.addWidget(self.source_hint)
        self.jump = button("Open in Studio", self._open_source, "primary")
        self.jump.setAutoDefault(False)
        close = button("Close", self.reject)
        close.setAutoDefault(False)
        actions = row(None, close, self.jump)
        if proposal:
            layout.addWidget(label(
                "Review agent task opens the editable launch form. The draft includes the job and "
                "run IDs, failed commit, recorded exit codes, and suggested next steps. "
                "Log excerpts and diagnostic messages stay here.", "muted", True))
            task = button("Review agent task…", lambda: self._review_task(proposal))
            task.setAutoDefault(False)
            actions.insertWidget(1, task)
        layout.addLayout(actions)
        self.messages.currentItemChanged.connect(self._selection)
        self.messages.itemActivated.connect(self._open_source)
        if review.diagnostics:
            self.messages.setCurrentItem(self.messages.topLevelItem(0))
            self.messages.setFocus()
        else:
            self._selection()

    def _review_task(self, proposal):
        self.repair = proposal
        self.accept()

    def _selected(self):
        index = self.messages.indexOfTopLevelItem(self.messages.currentItem())
        return self.review.diagnostics[index] if index >= 0 else None

    def _selection(self, *_):
        entry = self._selected()
        location = entry.location if entry else None
        self.message.setPlainText(f"{entry.step} · {entry.message}" if entry else "")
        self.message.setVisible(entry is not None)
        path = source_file(self.repo, location)
        if path:
            column_text = f", column {location.column}" if location.column is not None else ""
            self.source_hint.setText(f"Working tree · {path} · line {location.line}{column_text}")
        elif location:
            self.source_hint.setText("This location is unavailable in the working tree.")
        self.source_hint.setVisible(location is not None)
        self.jump.setVisible(bool(self.review.diagnostics))
        self.jump.setEnabled(bool(path))

    def _open_source(self, *_):
        entry = self._selected()
        location = entry.location if entry else None
        path = source_file(self.repo, location)
        if path:
            self.source = (path, location.line, location.column or 1)
            self.accept()
        else:
            self._selection()


def open_review(parent, repo, tasks, run, job, *, on_repair=None):
    review = review_job(tasks, run, job)
    proposal = propose_repair(run, job, review) if on_repair else None
    dialog = FailureReview(parent, repo, review, proposal)
    dialog.exec()
    source, repair = dialog.source, dialog.repair
    dialog.deleteLater()
    if repair:
        on_repair(repair)
    return source
