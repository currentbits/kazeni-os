"""Local parallel fleet membership and reviewed owner broadcasts."""
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from .agent_panel import clean, one_line, tip
from .studio_api import RequestError
from .studio_style import ACCENT, MINT
from .team_chat import ACTIVE, checked, roles


class TeamsPanel(W.QWidget):
    open_session = C.Signal(str)
    new_team = C.Signal()

    def __init__(self, parent, service):
        super().__init__(parent)
        self.service = service
        self.tasks = {}
        self.drafts = {}
        self.current = None
        self.member_rows = []
        self.transcript = None
        self.closed = False
        self.reviewing = False

        self.setObjectName("studioTeams")
        self.setStyleSheet(f"""
            QWidget#studioTeams {{background:#131a1c}}
            QWidget#studioTeams QFrame#teamCard {{background:#192325;
                border:1px solid #2b393b; border-radius:8px}}
            QWidget#studioTeams QLabel#teamHeading {{font-weight:750; font-size:17px; color:{ACCENT}}}
            QWidget#studioTeams QLabel#teamStatus {{color:{MINT}}}
        """)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(5)
        top = W.QHBoxLayout()
        top.addWidget(W.QLabel("Teams", objectName="teamHeading"), 1)
        self.launch = W.QPushButton("New team", autoDefault=False)
        self.launch.clicked.connect(self.new_team.emit)
        top.addWidget(self.launch)
        layout.addLayout(top)
        self.fleets = W.QComboBox(accessibleName="Parallel fleet")
        self.fleets.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        layout.addWidget(self.fleets)
        self.status = W.QLabel(textFormat=Qt.PlainText, objectName="teamStatus", wordWrap=True)
        layout.addWidget(self.status)

        card = W.QFrame(objectName="teamCard")
        members = W.QVBoxLayout(card)
        members.setContentsMargins(6, 6, 6, 6)
        self.members = W.QListWidget(accessibleName="Team member progress")
        self.members.setMinimumHeight(44)
        self.members.setMaximumHeight(108)
        self.members.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        members.addWidget(self.members)
        self.open = W.QPushButton("Open member session", autoDefault=False)
        self.open.clicked.connect(self._open_member)
        members.addWidget(self.open)
        layout.addWidget(card)
        self.card = card

        self.thread = W.QPlainTextEdit(readOnly=True, accessibleName="Team conversation")
        self.thread.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Ignored)
        self.thread.setMinimumHeight(48)
        layout.addWidget(self.thread, 2)
        self.entry = W.QPlainTextEdit(placeholderText="Message the team…", accessibleName="Broadcast draft")
        self.entry.setFixedHeight(52)
        self.entry.textChanged.connect(self._draft_changed)
        layout.addWidget(self.entry)
        actions = W.QHBoxLayout()
        self.notice = W.QLabel(textFormat=Qt.PlainText, wordWrap=True, objectName="studioMuted")
        actions.addWidget(self.notice, 1)
        self.send = W.QPushButton("Review broadcast", autoDefault=False)
        self.send.clicked.connect(self._review)
        actions.addWidget(self.send)
        layout.addLayout(actions)

        self.fleets.currentIndexChanged.connect(self._show_team)
        self.members.currentItemChanged.connect(self._member_changed)
        self.members.itemActivated.connect(lambda _item: self._open_member())
        self._show_team()

    def set_tasks(self, tasks):
        if self.closed:
            return
        self.tasks = {task["id"]: task for task in tasks}
        fleets = [task for task in tasks if task.get("children")
                  and task.get("fleet_id") == task["id"] and task.get("strategy", "parallel") == "parallel"]
        fleets.sort(key=lambda task: (task["state"] not in ACTIVE, -task.get("created_at", 0), task["id"]))
        choices = [(task["id"], f'{one_line(task.get("title") or task["id"], 48)}'
                    f' · {"Active" if task["state"] in ACTIVE else "History"}') for task in fleets]
        old = [(self.fleets.itemData(i), self.fleets.itemText(i)) for i in range(self.fleets.count())]
        if choices != old:
            with C.QSignalBlocker(self.fleets):
                self.fleets.clear()
                for ident, title in choices:
                    self.fleets.addItem(title, ident)
                self.fleets.setCurrentIndex(max(0, self.fleets.findData(self.current)))
        self._show_team()

    def _show_team(self):
        ident = self.fleets.currentData()
        changed = ident != self.current
        if changed:
            if self.current and self.entry.toPlainText():
                self.drafts[self.current] = self.entry.toPlainText()
            self.current = ident
            self.entry.setPlainText(self.drafts.pop(ident, ""))
            self.notice.clear()
        lead = self.tasks.get(ident)
        self.fleets.setVisible(bool(lead))
        self.card.setVisible(bool(lead))
        rows = []
        if lead:
            finished = 0
            for role, key in roles(lead).items():
                task = self.tasks.get(key)
                if task and task.get("fleet_id") == ident:
                    agent = task.get("agent", {})
                    state = agent.get("state") if task["state"] == "running" else task.get("outcome") or task["state"]
                    title = "Reply needed" if state == "question" else one_line(state or "running", 24).capitalize()
                    info = [title]
                    if agent.get("limit"):
                        info.append(f'{agent.get("step", 0)}/{agent["limit"]} turns')
                    if agent.get("model"):
                        info.append(one_line(agent["model"], 36))
                    rows.append((key, f'{role} · {" · ".join(info)}'))
                    finished += task["state"] not in ACTIVE
                else:
                    rows.append((None, f"{role} · Unavailable"))
            self.status.setText(f"{finished}/{len(rows)} members ended")
        else:
            self.status.setText("No parallel teams in this project.")
        if changed or rows != self.member_rows:
            selected = self.members.currentItem()
            key = selected.data(Qt.UserRole) if selected and not changed else None
            self.member_rows = rows
            self.members.clear()
            for row, (member, label) in enumerate(rows):
                item = W.QListWidgetItem(label, self.members)
                item.setData(Qt.UserRole, member)
                item.setToolTip(tip(label))
                if member and member == key:
                    self.members.setCurrentRow(row)
            if not self.members.currentItem() and rows:
                self.members.setCurrentRow(0)
            self._member_changed()

        enabled = bool(lead and lead.get("team_chat"))
        self.thread.setVisible(bool(lead))
        self.thread.setPlaceholderText("Team conversation is disabled for this fleet." if not enabled
                                       else "Team posts will appear here.")
        posts = lead.get("team_posts", []) if enabled else []
        if changed or posts != self.transcript:
            self.transcript = [row.copy() for row in posts]
            scroll = self.thread.verticalScrollBar()
            position = scroll.value()
            follow = changed or position == scroll.maximum()
            lines = []
            for row in posts:
                sender = one_line(row.get("sender", ""), 40)
                recipient = one_line(row.get("recipient", "Team"), 40)
                title = f"{sender} → {recipient}"
                if row.get("kind") == "question":
                    title += f' · Question {one_line(row.get("id", ""), 32)}'
                elif row.get("kind") == "reply":
                    title += f' · Reply to {one_line(row.get("reply_to", ""), 32)}'
                lines.append(f'{title}\n{clean(row.get("text", ""), 2048, 2048)}')
            self.thread.setPlainText("\n\n".join(lines))
            scroll.setValue(scroll.maximum() if follow else position)

        active = enabled and lead["state"] in ACTIVE
        self.entry.setVisible(active)
        self.send.setVisible(active)
        if not active:
            self.notice.setText("Team conversation closed." if enabled else "")
        elif not self.notice.text():
            self._draft_changed()
        self._validate()

    def _member_changed(self, *_items):
        item = self.members.currentItem()
        self.open.setEnabled(not self.closed and item is not None and bool(item.data(Qt.UserRole)))

    def _open_member(self):
        if self.open.isEnabled():
            self.open_session.emit(self.members.currentItem().data(Qt.UserRole))

    def _draft_changed(self):
        message = self.entry.toPlainText()
        try:
            if message:
                checked(message)
        except ValueError as exc:
            self.notice.setText(str(exc))
        else:
            self.notice.setText("Delivered on agents’ next turns.")
        self._validate()

    def _validate(self):
        valid = False
        if not self.entry.isHidden():
            try:
                checked(self.entry.toPlainText())
            except ValueError:
                pass
            else:
                valid = True
        self.send.setEnabled(valid and not self.closed and not self.reviewing)

    def _review(self):
        if not self.send.isEnabled():
            return
        ident = self.current
        message = checked(self.entry.toPlainText())
        lead = self.tasks[ident]
        title = one_line(lead.get("title") or ident, 80)
        self.reviewing = True
        self._validate()
        approved = self._confirm(title, ident, message)
        self.reviewing = False
        self._validate()
        if not approved or self.closed:
            return
        lead = self.tasks.get(ident)
        if not lead or lead["state"] not in ACTIVE or not lead.get("team_chat"):
            if self.current == ident:
                self.notice.setText("This team conversation is closed.")
            return
        try:
            self.service.call("broadcast", {"session": ident, "text": message})
        except (RequestError, ValueError, LookupError, OSError) as exc:
            if self.current == ident:
                self.notice.setText(one_line(exc, 160))
        else:
            if self.current == ident:
                self.entry.clear()
                self.notice.setText("Sent to the team.")
            else:
                self.drafts.pop(ident, None)

    def _confirm(self, title, ident, message):
        dialog = W.QDialog(self)
        dialog.setWindowTitle("Review team broadcast")
        layout = W.QVBoxLayout(dialog)
        destination = W.QLabel(f"Send to all members of {title}\nFleet {ident}", textFormat=Qt.PlainText,
                               wordWrap=True)
        layout.addWidget(destination)
        layout.addWidget(W.QPlainTextEdit(message, readOnly=True, accessibleName="Message to send"))
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.Cancel)
        send = buttons.addButton("Send to team", W.QDialogButtonBox.AcceptRole)
        send.setAutoDefault(False)
        cancel = buttons.button(W.QDialogButtonBox.Cancel)
        cancel.setDefault(True)
        cancel.setFocus()
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.resize(420, 260)
        return dialog.exec() == W.QDialog.Accepted

    def shutdown(self):
        self.closed = True
        self.launch.setEnabled(False)
        self._member_changed()
        self._validate()
