"""The owner-reviewed "New pull request" dialog of Studio → Forgejo.

Opening the dialog contacts nothing. **Load branches** reads the branch list
(with the panel's optional read token) and the checkout's recent commits.
**Review** reads the current branch heads and builds a ``Plan``; the exact
``review_text`` is shown. Only then can the owner type a write token and
choose **Create pull request** (or **Publish and create pull request**).

The write token has its own field, is cleared as soon as an action starts,
when any input changes and when the dialog closes, and is never stored. Any
edit after review discards the plan, so the writes always match the text on
screen.
"""
import threading

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from . import studio_forgejo as F
from . import studio_forgejo_agent as A
from . import studio_forgejo_publish as P


def _label(text="", name="studioMuted", wrap=True):
    item = W.QLabel(objectName=name)
    item.setTextFormat(Qt.PlainText)
    item.setText(text)
    item.setWordWrap(wrap)
    return item


class _Bridge(C.QObject):
    done = C.Signal(int, object, object)


class PublishDialog(W.QDialog):
    """Create a pull request on the configured repository after explicit review.

    ``published(dict)`` carries ``studio_forgejo_publish.result_record`` after
    Forgejo reports the new pull request.
    """

    published = C.Signal(object)

    def __init__(self, parent, config, read_token="", repo=None, opener=None, background=True,
                 open_url=None, clipboard=None, *, mission=None, draft=None):
        super().__init__(parent)
        self.setObjectName("studioForgejoPublish")
        self.setWindowTitle(f"New pull request · {config.repository}")
        self.resize(900, 760)
        self.config = config
        self.read_token = F.check_token(read_token)
        self.repo = repo
        self.mission, self.draft = mission, draft
        self.opener = opener
        self.background = background
        self.open_url = open_url or (lambda url: G.QDesktopServices.openUrl(C.QUrl(url)))
        self.clipboard = clipboard or (lambda text: G.QGuiApplication.clipboard().setText(text))
        self.branches = []
        self.history = []
        self.plan = None
        self.result = None
        self.busy = False
        self.generation = 0
        self._pending = (None, None, None)
        self._bridge = _Bridge()
        self._bridge.done.connect(self._finish, Qt.QueuedConnection)
        self._build()

    # ---------------------------------------------------------------- layout

    def _build(self):
        layout = W.QVBoxLayout(self)
        layout.setSpacing(8)
        self.destination = _label(
            f"Destination: {self.config.base_url} · {self.config.repository}\n"
            "Pull requests are created on this repository only, from a branch of the same repository.",
            "studioMuted")
        self.destination.setAccessibleName("Pull request destination")
        self.destination.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        layout.addWidget(self.destination)

        source = W.QHBoxLayout()
        self.source_group = W.QButtonGroup(self)
        self.remote_radio = W.QRadioButton("Existing branch on Forgejo", checked=True)
        self.local_radio = W.QRadioButton("Local commits from this checkout")
        self.local_radio.setEnabled(self.repo is not None)
        if self.repo is None:
            self.local_radio.setToolTip("This Studio window has no project checkout.")
        for index, button in enumerate((self.remote_radio, self.local_radio)):
            self.source_group.addButton(button, index)
            source.addWidget(button)
            button.setVisible(self.draft is None)
        if self.draft is not None:
            export = self.draft.export
            source.addWidget(_label(f"Agent export {export.task_id[:12]} · base commit {export.commit[:12]}"), 1)
        source.addStretch(1)
        self.load_button = W.QPushButton("Load branches")
        self.load_button.setToolTip("Read the branch list from Forgejo" if self.draft else
                                    "Read the branch list from Forgejo and recent commits from this checkout")
        self.load_button.clicked.connect(self.load)
        source.addWidget(self.load_button)
        layout.addLayout(source)
        self.source_group.idClicked.connect(self._source_changed)

        form = W.QFormLayout()
        self.base_box = W.QComboBox(editable=False)
        self.base_box.setAccessibleName("Base branch")
        form.addRow("Base branch", self.base_box)
        self.head_box = W.QComboBox(editable=False)
        self.head_box.setAccessibleName("Head branch on Forgejo")
        self.head_label = W.QLabel("Head branch")
        form.addRow(self.head_label, self.head_box)
        self.commit_box = W.QComboBox(editable=False)
        self.commit_box.setAccessibleName("Local commit to publish")
        self.commit_box.setToolTip("The newest commit to publish. It and its parents back to the base "
                                   f"head (at most {P.MAX_CHAIN}) are published.")
        self.commit_label = W.QLabel("Local commit")
        form.addRow(self.commit_label, self.commit_box)
        self.new_branch = W.QLineEdit(placeholderText="studio/my-change")
        self.new_branch.setAccessibleName("New branch name")
        self.new_branch.setToolTip("Created on Forgejo. Studio refuses a name that already exists.")
        self.new_branch_label = W.QLabel("New branch")
        form.addRow(self.new_branch_label, self.new_branch)
        self.title = W.QLineEdit()
        self.title.setAccessibleName("Pull request title")
        self.title.setMaxLength(P.TITLE_LIMIT)
        form.addRow("Title", self.title)
        self.body = W.QPlainTextEdit()
        self.body.setAccessibleName("Pull request description")
        self.body.setPlaceholderText("Description (optional)")
        self.body.setTabChangesFocus(True)
        self.body.setMaximumHeight(140)
        form.addRow("Description", self.body)
        if self.draft is not None:
            self.new_branch.setText(self.draft.branch)
            self.title.setText(self.draft.title)
            self.body.setPlainText(self.draft.body)
        layout.addLayout(form)

        self.review_button = W.QPushButton("Review…")
        self.review_button.setToolTip("Read the current branch heads and show exactly what will be written")
        self.review_button.clicked.connect(self.prepare)
        review_row = W.QHBoxLayout()
        review_row.addWidget(_label("Review the exact revisions, destination and text before authorizing.",
                                    "studioMuted"), 1)
        review_row.addWidget(self.review_button)
        layout.addLayout(review_row)
        self.review = W.QPlainTextEdit(readOnly=True, objectName="studioEditor",
                                       lineWrapMode=W.QPlainTextEdit.NoWrap)
        self.review.setAccessibleName("Pull request review")
        self.review.setFont(G.QFontDatabase.systemFont(G.QFontDatabase.FixedFont))
        self.review.setPlaceholderText("Choose Review… to see the revisions and writes.")
        layout.addWidget(self.review, 1)

        authorize = W.QHBoxLayout()
        self.token = W.QLineEdit(placeholderText="Write token for this action")
        self.token.setEchoMode(W.QLineEdit.Password)
        self.token.setAccessibleName("Forgejo write token")
        self.token.setToolTip("Needs repository write access. Used for this one action, then cleared. "
                              "Never saved and separate from the read token.")
        self.token.textChanged.connect(self._update_state)
        self.create_button = W.QPushButton("Create pull request", objectName="primary")
        self.create_button.setAutoDefault(False)
        self.create_button.clicked.connect(self.create)
        authorize.addWidget(self.token, 1)
        authorize.addWidget(self.create_button)
        layout.addLayout(authorize)

        self.message = _label("Choose Load branches. Nothing has been sent to Forgejo.", "studioMuted")
        self.message.setAccessibleName("Pull request status")
        layout.addWidget(self.message)

        finish = W.QHBoxLayout()
        self.open_button = W.QPushButton("Open pull request")
        self.open_button.clicked.connect(lambda: self.result and self.open_url(self.result["url"]))
        self.copy_button = W.QPushButton("Copy link")
        self.copy_button.clicked.connect(lambda: self.result and self.clipboard(self.result["url"]))
        self.close_button = W.QPushButton("Close")
        self.close_button.setDefault(True)
        self.close_button.clicked.connect(self.reject)
        finish.addWidget(self.open_button)
        finish.addWidget(self.copy_button)
        finish.addStretch(1)
        finish.addWidget(self.close_button)
        layout.addLayout(finish)

        for box in (self.base_box, self.head_box, self.commit_box):
            box.currentIndexChanged.connect(self._invalidate)
        for line in (self.new_branch, self.title):
            line.textChanged.connect(self._invalidate)
        self.body.textChanged.connect(self._invalidate)
        self._source_changed()

    # ---------------------------------------------------------------- inputs

    def source(self):
        if self.draft is not None:
            return "agent"
        return "local" if self.local_radio.isChecked() else "remote"

    def inputs(self):
        """The owner's current choices, as a tuple comparable with Plan.request."""
        source = self.source()
        try:
            title, body = P.check_title(self.title.text()), P.check_body(self.body.toPlainText())
        except P.PublishError:
            title, body = self.title.text(), self.body.toPlainText()
        head = (self.head_box.currentData() if source == "remote" else self.new_branch.text().strip()) or ""
        tip = ""
        if source == "agent":
            tip = self.draft.export.task_id
        elif source == "local":
            tip = self.commit_box.currentData() or ""
        return (self.config, source, self.base_box.currentData() or "", head, tip, title, body)

    def _source_changed(self, *_):
        source = self.source()
        for widget in (self.head_box, self.head_label):
            widget.setVisible(source == "remote")
        for widget in (self.commit_box, self.commit_label):
            widget.setVisible(source == "local")
        for widget in (self.new_branch, self.new_branch_label):
            widget.setVisible(source != "remote")
        self.create_button.setText("Create pull request" if source == "remote" else "Publish and create pull request")
        self._invalidate()

    def _invalidate(self, *_):
        """Any edit discards the reviewed plan and the write token."""
        if self.plan is not None or self.token.text():
            self.plan = None
            self.review.setPlainText("")
            if self.token.text():
                self.token.clear()
            if not self.busy:
                self._message("The inputs changed. Choose Review… again.")
        self._update_state()

    # --------------------------------------------------------------- actions

    def _reader(self):
        return P.LocalReader(self.repo) if self.repo is not None else None

    def load(self):
        if self.busy:
            return False
        client = F.Client(self.config, self.read_token, self.opener)
        reader = self._reader() if self.draft is None else None

        def work():
            branches, skipped = P.list_branches(client)
            history, note = [], ""
            if reader is not None:
                try:
                    history = reader.history()
                except (OSError, ValueError) as exc:
                    note = f" Local commits unavailable: {exc}"
            return branches, skipped, history, note
        self._message(f"Loading branches from {self.config.base_url} …")
        self._run(work, self._loaded)
        return True

    def _loaded(self, value):
        branches, skipped, history, note = value
        self.branches, self.history = branches, history
        keep = (self.base_box.currentData(), self.head_box.currentData(), self.commit_box.currentData())
        for box in (self.base_box, self.head_box, self.commit_box):
            box.blockSignals(True)
            box.clear()
        for branch in branches:
            text = f"{branch.name}  ·  {branch.sha[:12]}"
            self.base_box.addItem(text, branch.name)
            self.head_box.addItem(text, branch.name)
        for oid, date, subject in history:
            self.commit_box.addItem(f"{oid[:12]}  {date}  {subject}", oid)
        self._select(self.base_box, keep[0] or self._default_base())
        self._select(self.head_box, keep[1])
        self._select(self.commit_box, keep[2])
        for box in (self.base_box, self.head_box, self.commit_box):
            box.blockSignals(False)
        extra = f" {skipped} branch{'es' * (skipped != 1)} with unusual names were hidden." if skipped else ""
        self._message(f"Loaded {len(branches)} branch{'es' * (len(branches) != 1)}.{extra}{note}",
                      ok=not note)
        self._invalidate()

    def _default_base(self):
        names = [branch.name for branch in self.branches]
        if self.draft is not None:
            matches = [branch.name for branch in self.branches if branch.sha == self.draft.export.commit]
            names = matches or names
        preferred = next((n for n in ("main", "master", "trunk", "develop") if n in names), None)
        return preferred or (names[0] if names else None)

    @staticmethod
    def _select(box, value):
        index = box.findData(value) if value is not None else -1
        box.setCurrentIndex(index if index >= 0 else (0 if box.count() else -1))

    def prepare(self):
        """Read the current heads and show the review. Sends nothing but GETs."""
        if self.busy:
            return False
        client = F.Client(self.config, self.read_token, self.opener)
        source, base, head, tip, title, body = self.inputs()[1:]
        tokens = (self.read_token,)
        if source == "agent":
            work = lambda: A.prepare_agent(client, self.mission, self.draft, base, head, title, body, tokens)
        elif source == "local":
            reader = self._reader()
            if reader is None:
                self._message("This window has no project checkout.", error=True)
                return False
            work = lambda: P.prepare_local(client, reader, base, head, tip, title, body, tokens)
        else:
            work = lambda: P.prepare_remote(client, base, head, title, body, tokens)
        self.plan = None
        self.review.setPlainText("")
        self._message("Reading the current branch heads …")
        self._run(work, self._prepared, inputs=self.inputs())
        return True

    def _prepared(self, plan):
        self.plan = plan
        self.review.setPlainText(self._review_text(plan))
        self._message("Review the text above. To authorize, enter a write token and choose "
                      f"{self.create_button.text()}.", ok=True)

    def _review_text(self, plan):
        return A.review_text(plan, self.draft) if self.draft else P.review_text(plan)

    def create(self):
        """Perform the reviewed writes. Returns True when the action started."""
        token = self.token.text()
        self.token.clear()                       # short-lived: one action, never kept
        if self.busy:
            return False
        plan = self.plan
        if plan is None or plan.request != self.inputs() or self.review.toPlainText() != self._review_text(plan):
            self.plan = None
            self.review.setPlainText("")
            self._message("The review is out of date. Choose Review… again.", error=True)
            self._update_state()
            return False
        try:
            client = P.WriteClient(self.config, token, self.opener)
        except ValueError as exc:
            self._message(str(exc), error=True)
            return False
        del token
        steps = []
        if plan.source == "agent":
            work = lambda: A.publish_agent(plan, client, self.mission, (self.read_token,), steps.append)
        else:
            reader = self._reader() if plan.source == "local" else None
            work = lambda: P.publish(plan, client, reader, steps.append)
        self._message("Writing to Forgejo …")
        self._run(work, lambda result: self._done(plan, result),
                  failed=lambda exc: self._failed(plan, exc))
        return True

    def _done(self, plan, result):
        self.plan = None
        self.result = P.result_record(plan, result)
        text = f"Created pull request !{result.number}: {result.link}"
        if result.warnings:
            text += " · " + " ".join(result.warnings)
        self.review.appendPlainText("\n" + text)
        self._message(text, ok=not result.warnings, error=False)
        self.published.emit(dict(self.result))

    def _failed(self, plan, exc):
        self.plan = None
        if isinstance(exc, P.PartialPublish) and exc.result.commits:
            written = ", ".join(remote[:12] for _, remote in exc.result.commits)
            self.review.appendPlainText(f"\nCommits Forgejo wrote on {plan.head.name}: {written}")
        self._message(str(exc), error=True)

    # ------------------------------------------------------------- threading

    def _run(self, work, done, inputs=None, failed=None):
        self.generation += 1
        generation = self.generation
        self.busy = True
        self._pending = (inputs, done, failed)
        self._update_state()
        if not self.background:
            self._finish(generation, *self._call(work))
            return

        def target():
            self._bridge.done.emit(generation, *self._call(work))
        threading.Thread(target=target, name="studio-forgejo-publish", daemon=True).start()

    @staticmethod
    def _call(work):
        try:
            return work(), None
        except (OSError, ValueError) as exc:
            return None, exc

    def _finish(self, generation, value, error):
        if generation != self.generation:
            return                                # superseded or dialog closed
        inputs, done, failed = self._pending
        self.busy = False
        if error is not None:
            if failed is not None:
                failed(error)
            else:
                self._message(str(error), error=True)
        elif inputs is not None and inputs != self.inputs():
            self._message("The inputs changed while Studio was reading. Choose Review… again.", error=True)
        else:
            done(value)
        self._update_state()

    # ----------------------------------------------------------------- state

    def _update_state(self, *_):
        ready = self.plan is not None and not self.busy
        self.load_button.setEnabled(not self.busy)
        self.review_button.setEnabled(not self.busy and self.base_box.count() > 0)
        self.token.setEnabled(ready)
        self.create_button.setEnabled(ready and bool(self.token.text().strip()))
        has_result = self.result is not None
        self.open_button.setVisible(has_result)
        self.copy_button.setVisible(has_result)

    def _message(self, text, error=False, ok=False):
        self.message.setObjectName("studioError" if error else "studioOk" if ok else "studioMuted")
        self.message.style().unpolish(self.message)
        self.message.style().polish(self.message)
        self.message.setText(F.clean_line(text, 800))

    def done(self, code):
        # Closing drops the token and ignores any reply still in flight. A
        # write already sent to Forgejo cannot be recalled; its outcome is lost
        # to this dialog, so closing is refused while a write runs.
        if self.busy and self._pending[2] is not None:
            self._message("Wait for Forgejo to answer before closing.", error=True)
            return
        self.token.clear()
        self.generation += 1
        self.busy = False
        super().done(code)
