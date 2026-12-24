"""The opt-in Forgejo tab in Kazeni Studio.

Nothing is fetched until the owner presses Load or Refresh. The owner types
the address and repository; the optional token stays in this widget's memory
and is cleared when the address changes or Studio closes. Requests run off the
UI thread; results that arrive after the settings changed are discarded.

"Prepare agent…" emits ``agent_requested`` with a plain dict built by
``studio_forgejo.agent_request`` from the brief shown in the Task brief tab.
The receiver opens Mission Control's normal launcher for the owner to edit and
authorize; this panel never starts an agent or sends anything itself.

"New pull request…" opens ``studio_forgejo_publish_dialog.PublishDialog`` for
the loaded repository. That dialog is the only place Studio writes to Forgejo,
and only after the owner reviews the exact revisions and enters a separate,
single-use write token. The read-only flows above never send a write.
"""
import threading
import time

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from . import studio_forgejo as F
from .studio_forgejo_publish_dialog import PublishDialog

ITEM_ROLE = Qt.UserRole


def _label(text="", name="", wrap=False):
    item = W.QLabel(objectName=name)
    item.setTextFormat(Qt.PlainText)
    item.setText(text)
    item.setWordWrap(wrap)
    return item


def _button(text, slot, name="", tip=""):
    item = W.QPushButton(text, objectName=name)
    item.setCursor(Qt.PointingHandCursor)
    item.clicked.connect(slot)
    if tip:
        item.setToolTip(tip)
        item.setAccessibleDescription(tip)
    return item


class _Bridge(C.QObject):
    done = C.Signal(int, object, object)


def describe(item):
    """Plain-text details for the selected item. All server text is already cleaned."""
    noun = "Pull request" if item.kind == "pulls" else "Issue"
    lines = [f"{noun} {item.reference} · {item.status}", item.title, "",
             f"Opened by {item.author}" + (f" on {item.created}" if item.created else "")
             + (f" · updated {item.updated}" if item.updated else "")]
    if item.labels:
        lines.append("Labels: " + ", ".join(item.labels))
    if item.kind == "pulls":
        merge = {True: "can merge", False: "has conflicts", None: "merge state unknown"}[item.mergeable]
        lines.append(f"Branches: {item.head or '?'} → {item.base or '?'} · {merge}")
        if item.head_sha:
            lines.append(f"Head commit: {item.head_sha}")
    lines.append(f"Link: {item.link}")
    lines += ["", item.body or "(no description)"]
    if item.discussion is not None:
        lines += ["", f"── Discussion ({len(item.discussion)}) ──"]
        for author, date, text in item.discussion:
            lines += ["", f"{author}" + (f" · {date}" if date else ""), text or "(empty)"]
    elif item.comments:
        lines += ["", f"{item.comments} comment{'s' * (item.comments != 1)} · choose Load discussion to read them"]
    return "\n".join(lines)


def _matches(item, words):
    """Local filter: every word must appear in the reference, title, author or labels."""
    haystack = " ".join([item.reference, str(item.number), item.title, item.author, item.status,
                         *item.labels]).casefold()
    return all(word in haystack for word in words)


class ForgejoPanel(W.QWidget):
    """Read-only issue and pull request browser for one owner-configured repository.

    ``agent_requested(dict)`` is emitted only when the owner chooses
    Prepare agent…; see ``studio_forgejo.agent_request`` for the keys.
    """

    agent_requested = C.Signal(object)
    pull_request_created = C.Signal(object)

    def __init__(self, state_dir=None, repo=None, opener=None, clipboard=None, open_url=None, background=True):
        super().__init__(objectName="studioForgejo")
        self.state_dir, self.repo = state_dir, repo
        self.opener = opener                    # injected transport for tests
        self.clipboard = clipboard or (lambda text: G.QGuiApplication.clipboard().setText(text))
        self.open_url = open_url or (lambda url: G.QDesktopServices.openUrl(C.QUrl(url)))
        self.background = background
        self.config = None                      # the configuration the current list came from
        self.items = []
        self.list_key = None                    # (kind, state) of the loaded list
        self.page = 0                           # pages loaded so far
        self.more = False
        self.total = None
        self.loaded_at = ""
        self._shown = None                      # (item, brief) currently displayed
        self.busy = False
        self.generation = 0
        self._bridge = _Bridge()
        self._bridge.done.connect(self._finish, Qt.QueuedConnection)
        self._build()
        self._load_saved()

    # ---------------------------------------------------------------- layout

    def _build(self):
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.intro = _label(
            "Choose Load to read issues and pull requests. Changing filters then fetches a new list. "
            "Studio keeps the token in memory for this window only.", "studioMuted", wrap=True)
        layout.addWidget(self.intro)

        form = W.QHBoxLayout()
        form.setSpacing(8)
        self.address = W.QLineEdit(placeholderText="https://forgejo.example.org")
        self.address.setAccessibleName("Forgejo address")
        self.address.setToolTip("The instance root. https is required; plain http only for 127.0.0.1 or ::1.")
        self.address.textChanged.connect(self._address_edited)
        self.repository = W.QLineEdit(placeholderText="owner/name")
        self.repository.setAccessibleName("Forgejo repository")
        self.repository.textChanged.connect(self._settings_edited)
        self.token = W.QLineEdit(placeholderText="Access token (optional)")
        self.token.setEchoMode(W.QLineEdit.Password)
        self.token.setAccessibleName("Forgejo access token")
        self.token.setToolTip("Kept in memory for this Studio window only. Use a read-only token. "
                              "Cleared when the address changes or Studio closes.")
        self.token.returnPressed.connect(self.load)
        self.token.textChanged.connect(self._settings_edited)
        self.repository.returnPressed.connect(self.load)
        self.address.returnPressed.connect(self.load)
        self.load_button = _button("Load", self.load, "primary",
                                   f"Fetch the first {F.PAGE} items from the address above")
        form.addWidget(self.address, 3)
        form.addWidget(self.repository, 2)
        form.addWidget(self.token, 2)
        form.addWidget(self.load_button)
        layout.addLayout(form)

        options = W.QHBoxLayout()
        self.remember = W.QCheckBox("Remember address and repository for this project")
        self.remember.setToolTip("Saved privately outside the checkout. The token is never saved.")
        self.remember.setEnabled(self.state_dir is not None)
        self.forget_button = _button("Forget settings", self.forget, tip="Delete the remembered address and repository")
        self.clear_token_button = _button("Clear token", self.clear_token, tip="Remove the token from memory")
        options.addWidget(self.remember)
        options.addStretch(1)
        options.addWidget(self.clear_token_button)
        options.addWidget(self.forget_button)
        layout.addLayout(options)

        filters = W.QHBoxLayout()
        self.kind_group = W.QButtonGroup(self)
        self.issues_button = W.QPushButton("Issues", checkable=True, checked=True)
        self.pulls_button = W.QPushButton("Pull requests", checkable=True)
        for index, button in enumerate((self.issues_button, self.pulls_button)):
            button.setCursor(Qt.PointingHandCursor)
            self.kind_group.addButton(button, index)
            filters.addWidget(button)
        self.kind_group.idClicked.connect(lambda *_: self.refresh())
        self.state_box = W.QComboBox()
        self.state_box.setAccessibleName("Item state")
        for label, value in (("Open", "open"), ("Closed", "closed"), ("All", "all")):
            self.state_box.addItem(label, value)
        self.state_box.activated.connect(lambda *_: self.refresh())
        filters.addWidget(self.state_box)
        self.filter = W.QLineEdit(placeholderText="Filter loaded items")
        self.filter.setAccessibleName("Filter loaded Forgejo items")
        self.filter.setToolTip("Matches number, title, author, state or label of the items already loaded. "
                               "Filtering does not contact Forgejo.")
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self._apply_filter)
        filters.addWidget(self.filter, 1)
        self.refresh_button = _button("Reload list", self.refresh, tip="Fetch the list again from the loaded settings")
        filters.addWidget(self.refresh_button)
        self.publish_button = _button("New pull request…", self.new_pull_request,
                                      tip="Review and create a pull request on the loaded repository. "
                                          "Needs a separate write token; nothing is sent before you authorize it.")
        filters.addWidget(self.publish_button)
        layout.addLayout(filters)
        self.summary = _label("", "studioMuted")
        self.summary.setAccessibleName("Forgejo list summary")
        layout.addWidget(self.summary)

        split = W.QSplitter(Qt.Horizontal)
        self.list = W.QListWidget()
        self.list.setAccessibleName("Forgejo items")
        self.list.setWordWrap(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.ElideRight)
        self.list.currentItemChanged.connect(self._show)
        self.list.itemActivated.connect(lambda *_: self.details_tabs.setCurrentIndex(0))
        self.more_button = _button(f"Load {F.PAGE} more", self.load_more,
                                   tip="Fetch the next page of this list from Forgejo")
        left = W.QWidget()
        left_layout = W.QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(6)
        left_layout.addWidget(self.list, 1)
        left_layout.addWidget(self.more_button)
        right = W.QWidget()
        right_layout = W.QVBoxLayout(right)
        right_layout.setContentsMargins(10, 0, 0, 0)
        right_layout.setSpacing(8)
        actions = W.QHBoxLayout()
        self.open_button = _button("Open in browser", self.open_selected, tip="Open the item on the configured Forgejo")
        self.copy_link_button = _button("Copy link", self.copy_link, tip="Copy the item's Forgejo link")
        self.discussion_button = _button("Load discussion", self.load_discussion,
                                         tip="Fetch the comments of the selected item")
        self.copy_brief_button = _button("Copy task brief", self.copy_brief,
                                         tip="Copy the brief shown in the Task brief tab")
        self.agent_button = _button("Prepare agent…", self.prepare_agent, "primary",
                                    "Open the agent launcher with the brief shown in the Task brief tab. "
                                    "You can edit it there; nothing starts until you authorize it.")
        actions.addWidget(self.open_button)
        actions.addWidget(self.copy_link_button)
        actions.addWidget(self.discussion_button)
        actions.addStretch(1)
        actions.addWidget(self.copy_brief_button)
        actions.addWidget(self.agent_button)
        self.details_tabs = W.QTabWidget()
        self.details = W.QPlainTextEdit(readOnly=True, objectName="studioEditor")
        self.details.setAccessibleName("Selected item details")
        self.details.setPlaceholderText("Select an issue or pull request.")
        self.brief = W.QPlainTextEdit(readOnly=True, objectName="studioEditor")
        self.brief.setAccessibleName("Task brief preview")
        self.brief.setPlaceholderText("The brief for the selected item appears here. Review it before copying.")
        self.details_tabs.addTab(self.details, "Details")
        self.details_tabs.addTab(self.brief, "Task brief")
        right_layout.addLayout(actions)
        right_layout.addWidget(self.details_tabs, 1)
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([380, 820])
        layout.addWidget(split, 1)

        self.message = _label("", "studioMuted", wrap=True)
        self.message.setAccessibleName("Forgejo status")
        layout.addWidget(self.message)
        self._update_state()

    # -------------------------------------------------------------- settings

    def _load_saved(self):
        try:
            config = F.load_config(self.state_dir, self.repo)
        except (OSError, ValueError) as exc:
            self._message(str(exc), error=True)
            return
        if config:
            self.address.setText(config.base_url)
            self.repository.setText(config.repository)
            self.remember.setChecked(True)
            self._message(f"Remembered settings for {config.repository}. Choose Load to connect.")
        else:
            self._message("Forgejo is off for this project until you enter an address and choose Load.")

    def _address_edited(self, *_):
        if self.token.text():
            self.token.clear()
            self._message("The token was cleared because the address changed.")
        self._settings_edited()

    def _settings_edited(self, *_):
        # A reply for another repository or account cannot populate this view.
        if self.config is not None:
            self.generation += 1
            self.busy = False
            self.config = None
            self._reset_list()
            self._show(None)
            self.summary.setText("Settings changed · choose Load")
        self._update_state()

    def _reset_list(self):
        self.items = []
        self.list_key = None
        self.page, self.more, self.total, self.loaded_at = 0, False, None, ""
        self.list.clear()

    def current_config(self):
        return F.Config.make(self.address.text(), self.repository.text())

    def forget(self):
        try:
            removed = F.forget_config(self.state_dir, self.repo)
        except (OSError, ValueError) as exc:
            self._message(str(exc), error=True)
            return
        self.remember.setChecked(False)
        self._message("Forgot the remembered Forgejo settings." if removed else "No Forgejo settings were remembered.",
                      ok=removed)

    def clear_token(self):
        self.token.clear()
        self._message("Token removed from memory.", ok=True)

    def shutdown(self):
        """Called when Studio closes: drop the token and ignore pending replies."""
        self.token.clear()
        self.generation += 1

    # --------------------------------------------------------------- loading

    def load(self):
        """Validate the typed settings and fetch the list. The only entry point that changes the source."""
        try:
            config = self.current_config()
            F.check_token(self.token.text())
        except ValueError as exc:
            self._message(str(exc), error=True)
            return False
        with C.QSignalBlocker(self.address):
            self.address.setText(config.base_url)
        if self.remember.isChecked():
            try:
                F.save_config(self.state_dir, config, self.repo)
            except (OSError, ValueError) as exc:
                self._message(f"Settings not remembered: {exc}", error=True)
                self.remember.setChecked(False)
        self.config = config
        return self.refresh()

    def kind(self):
        return "pulls" if self.pulls_button.isChecked() else "issues"

    def refresh(self):
        if self.config is None:
            filled = self.address.text().strip() and self.repository.text().strip()
            self._message("Choose Load to connect with the settings above." if filled
                          else "Enter the Forgejo address and repository, then choose Load.")
            self._update_state()
            return False
        kind, state = self.kind(), self.state_box.currentData()
        client = F.Client(self.config, self.token.text(), self.opener)
        noun = "pull requests" if kind == "pulls" else "issues"
        self._message(f"Loading {state} {noun} from {self.config.base_url} …")
        self._run(lambda: client.list_page(kind, state, 1), self._listed)
        return True

    def load_more(self):
        """Fetch the next page of the loaded list and append it."""
        if self.config is None or self.list_key is None or not self.more or self.busy:
            return False
        kind, state = self.list_key
        page = self.page + 1
        client = F.Client(self.config, self.token.text(), self.opener)
        self._message(f"Loading page {page} …")
        self._run(lambda: client.list_page(kind, state, page), self._listed)
        return True

    def load_discussion(self):
        item = self.selected()
        if item is None or self.config is None:
            return False
        client = F.Client(self.config, self.token.text(), self.opener)
        self._message(f"Loading discussion for {item.reference} …")

        def done(comments):
            item.discussion = comments
            if self.selected() is item:
                self._show(self.list.currentItem())
            self._message(f"Loaded {len(comments)} comment{'s' * (len(comments) != 1)} for {item.reference}.",
                          ok=True)
        self._run(lambda: client.discussion(item), done)
        return True

    def _run(self, work, done):
        self.generation += 1
        generation = self.generation
        self.busy = True
        self._update_state()
        if not self.background:
            self._finish(generation, *self._call(work, done))
            return

        def target():
            self._bridge.done.emit(generation, *self._call(work, done))
        threading.Thread(target=target, name="studio-forgejo", daemon=True).start()

    @staticmethod
    def _call(work, done):
        try:
            result = work()
        except (OSError, ValueError) as exc:
            return None, str(exc)
        return (lambda: done(result)), None

    def _finish(self, generation, apply, error):
        if generation != self.generation:
            return                                  # superseded or Studio closed
        self.busy = False
        if error:
            self._message(error, error=True)
        elif apply:
            apply()
        self._update_state()

    def _listed(self, page):
        keep = self.selected()
        keep = (keep.kind, keep.number) if keep else None
        if page.number == 1 or self.list_key != (page.kind, page.state):
            self.items = []
        seen = {(item.kind, item.number) for item in self.items}
        added = [item for item in page.items if (item.kind, item.number) not in seen]
        self.items = self.items + added
        self.list_key = (page.kind, page.state)
        self.page, self.more, self.total = page.number, page.more, page.total
        self.loaded_at = time.strftime("%H:%M")
        self.list.blockSignals(True)
        self.list.clear()
        row = 0
        for index, item in enumerate(self.items):
            meta = [item.status, item.author]
            if item.labels:
                meta.append(", ".join(item.labels[:3]) + ("…" if len(item.labels) > 3 else ""))
            if item.comments:
                meta.append(f"{item.comments} comment{'s' * (item.comments != 1)}")
            if item.updated:
                meta.append(f"updated {item.updated}")
            entry = W.QListWidgetItem(f"{item.reference}  {item.title}\n{' · '.join(meta)}")
            entry.setData(ITEM_ROLE, index)
            entry.setToolTip(item.link)
            self.list.addItem(entry)
            if keep == (item.kind, item.number):
                row = index
        self.list.blockSignals(False)
        self._summarize()
        if page.number == 1:
            self._message(f"Loaded from {self.config.base_url}. Server text is shown as plain text.", ok=True)
        else:
            self._message(f"Loaded page {page.number}: {len(added)} more item{'s' * (len(added) != 1)}.", ok=True)
        if self.items:
            self.list.setCurrentRow(row)
        self._apply_filter()
        self._show(self.list.currentItem())

    def _summarize(self):
        if self.list_key is None or self.config is None:
            return
        kind, state = self.list_key
        noun = "pull request" if kind == "pulls" else "issue"
        count = len(self.items)
        if self.total is not None and self.total > count:
            text = f"{count} of {self.total} {state} {noun}s"
        else:
            text = f"{count} {state} {noun}{'s' * (count != 1)}" + (" (more available)" if self.more else "")
        words = self.filter.text().casefold().split()
        if words:
            shown = sum(not self.list.item(row).isHidden() for row in range(self.list.count()))
            text += f" · {shown} match the filter"
        self.summary.setText(f"{text} · {self.config.repository} · loaded {self.loaded_at}")

    def _apply_filter(self, *_):
        words = self.filter.text().casefold().split()
        for row in range(self.list.count()):
            entry = self.list.item(row)
            index = entry.data(ITEM_ROLE)
            item = self.items[index] if 0 <= index < len(self.items) else None
            entry.setHidden(bool(words) and (item is None or not _matches(item, words)))
        current = self.list.currentItem()
        if current is None or current.isHidden():
            visible = next((r for r in range(self.list.count()) if not self.list.item(r).isHidden()), None)
            self.list.setCurrentRow(visible if visible is not None else -1)
        self._summarize()
        self._update_state()

    # ------------------------------------------------------------- selection

    def selected(self):
        entry = self.list.currentItem()
        if entry is None:
            return None
        index = entry.data(ITEM_ROLE)
        return self.items[index] if 0 <= index < len(self.items) else None

    def _show(self, entry, *_):
        item = self.selected() if entry is not None and not entry.isHidden() else None
        if item is None or self.config is None:
            self._shown = None
            self.details.setPlainText("")
            self.brief.setPlainText("")
        else:
            brief = F.task_brief(self.config, item)
            self._shown = (item, brief)
            self.details.setPlainText(describe(item))
            self.brief.setPlainText(brief)
        self._update_state()

    def open_selected(self):
        item = self.selected()
        if item is None:
            return False
        self.open_url(item.link)
        self._message(f"Opened {item.link}")
        return True

    def copy_link(self):
        item = self.selected()
        if item is None:
            return False
        self.clipboard(item.link)
        self._message(f"Copied {item.link}", ok=True)
        return True

    def copy_brief(self):
        item = self.selected()
        if item is None:
            return False
        text = self.brief.toPlainText()
        self.clipboard(text)
        self.details_tabs.setCurrentIndex(1)
        self._message(f"Copied the task brief for {item.reference}. Review it before giving it to an agent; "
                      "nothing was sent anywhere.", ok=True)
        return True

    def publish_dialog(self, *, mission=None, task_id=None):
        """Build a PublishDialog for the loaded repository without showing it."""
        if self.config is None or self.busy:
            self._message("Choose Load first; pull requests are created on the loaded repository.", error=True)
            return None
        try:
            token = F.check_token(self.token.text())
            draft = None
            if task_id is not None:
                from .studio_forgejo_agent import open_draft
                if mission is None or mission.repo != self.repo:
                    raise ValueError("The agent export belongs to a different project.")
                draft = open_draft(mission, task_id)
        except (OSError, ValueError) as exc:
            self._message(str(exc), error=True)
            return None
        dialog = PublishDialog(self, self.config, token, self.repo, self.opener, self.background,
                               self.open_url, self.clipboard, mission=mission, draft=draft)
        dialog.published.connect(self._published)
        return dialog

    def agent_publish_dialog(self, mission, task_id):
        """Build the review dialog for the selected agent export without showing it."""
        return self.publish_dialog(mission=mission, task_id=task_id)

    def new_pull_request(self):
        return self._show_publish(self.publish_dialog())

    def new_agent_pull_request(self, mission, task_id):
        return self._show_publish(self.agent_publish_dialog(mission, task_id))

    @staticmethod
    def _show_publish(dialog):
        if dialog is not None:
            dialog.exec()
            dialog.deleteLater()
        return dialog is not None

    def _published(self, record):
        self._message(f"Created pull request !{record['number']} on {record['repository']}: {record['url']}. "
                      "Choose Reload list to see it.", ok=not record["warnings"])
        self.pull_request_created.emit(dict(record))

    def agent_available(self):
        """True when something (the Studio window) listens for agent requests."""
        return self.isSignalConnected(C.QMetaMethod.fromSignal(self.agent_requested))

    def prepare_agent(self):
        """Emit agent_requested with the brief on screen, after checking it is current.

        Returns the emitted dict, or None when nothing was emitted.
        """
        item = self.selected()
        if item is None or self.config is None:
            self._message("Select an issue or pull request first.", error=True)
            return None
        if self.busy:
            self._message("Wait for the current Forgejo request to finish, then review the brief again.", error=True)
            return None
        if not self.agent_available():
            self._message("Agent launch is not available here. Copy the task brief instead.", error=True)
            self._update_state()
            return None
        shown = self.brief.toPlainText()
        try:
            if self._shown is None or self._shown[0] is not item or self._shown[1] != shown \
                    or item not in self.items or self.current_config() != self.config:
                raise ValueError("The task brief changed since it was shown; review it again")
            request = F.agent_request(self.config, item, shown, self.token.text())
        except ValueError as exc:
            self._show(self.list.currentItem())
            self.details_tabs.setCurrentIndex(1)
            self._message(str(exc), error=True)
            return None
        self.details_tabs.setCurrentIndex(1)
        self._message(f"Opened the agent launcher for {request['reference']}. Review and authorize it there; "
                      "nothing has started.", ok=True)
        self.agent_requested.emit(dict(request))
        return request

    def showEvent(self, event):
        # connectNotify may not call isSignalConnected (Qt holds a mutex), so the
        # listener check runs here and on every state change instead.
        super().showEvent(event)
        self._update_state()

    # ----------------------------------------------------------------- state

    def _update_state(self):
        has_item = self.selected() is not None
        filled = bool(self.address.text().strip() and self.repository.text().strip())
        self.load_button.setEnabled(filled and not self.busy)
        self.refresh_button.setEnabled(self.config is not None and not self.busy)
        self.publish_button.setEnabled(self.config is not None and not self.busy)
        for button in (self.open_button, self.copy_link_button, self.copy_brief_button):
            button.setEnabled(has_item)
        self.discussion_button.setEnabled(has_item and not self.busy)
        self.agent_button.setEnabled(has_item and not self.busy and self.agent_available())
        self.agent_button.setToolTip(
            self.agent_button.accessibleDescription() if self.agent_available()
            else "Agent launch is not available in this window. Copy the task brief instead.")
        self.more_button.setVisible(self.config is not None and self.more)
        self.more_button.setEnabled(self.config is not None and self.more and not self.busy)
        self.clear_token_button.setEnabled(bool(self.token.text()))
        self.forget_button.setEnabled(self.state_dir is not None)

    def _message(self, text, error=False, ok=False):
        self.message.setObjectName("studioError" if error else "studioOk" if ok else "studioMuted")
        self.message.style().unpolish(self.message)
        self.message.style().polish(self.message)
        self.message.setText(F.clean_line(text, 600))
