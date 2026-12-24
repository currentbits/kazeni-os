"""Chronological, opt-in team posts with links to individual conversations."""
from datetime import datetime
from html import escape

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .agent_panel import clean, one_line
from .team_chat import ACTIVE, checked, roles


class TeamChat(W.QWidget):
    direct = C.Signal(str)

    def __init__(self, mission):
        super().__init__()
        self.mission = mission
        self.key = self.stamp = None
        self.drafts = {}
        self.active = False
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 0)
        bar = W.QHBoxLayout()
        self.title = W.QLabel(textFormat=Qt.PlainText, objectName="studioOk")
        self.people = W.QComboBox()
        self.people.setAccessibleName("Choose a team member for a direct conversation")
        self.people.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.people.setMinimumContentsLength(18)
        direct = W.QPushButton("Open direct chat")
        direct.setAutoDefault(False)
        direct.clicked.connect(lambda: self.direct.emit(self.people.currentData()))
        bar.addWidget(self.title, 1)
        bar.addWidget(self.people, 1)
        bar.addWidget(direct)
        layout.addLayout(bar)
        self.thread = W.QTextBrowser(openLinks=False, openExternalLinks=False)
        self.thread.setAccessibleName("Team conversation")
        self.thread.setStyleSheet("background:#10191b; border:1px solid #293638; border-radius:9px; padding:12px")
        self.thread.setPlaceholderText("Team updates and messages between agents appear here.")
        layout.addWidget(self.thread, 1)
        self.entry = W.QPlainTextEdit(placeholderText="Message all models in this fleet…")
        self.entry.setAccessibleName("Message the whole fleet")
        self.entry.setFixedHeight(72)
        self.entry.textChanged.connect(self.validate)
        layout.addWidget(self.entry)
        actions = W.QHBoxLayout()
        self.note = W.QLabel(textFormat=Qt.PlainText, objectName="studioMuted", wordWrap=True)
        actions.addWidget(self.note, 1)
        self.send = W.QPushButton("Send to team", objectName="primary")
        self.send.setAutoDefault(False)
        self.send.clicked.connect(self.submit)
        actions.addWidget(self.send)
        layout.addLayout(actions)
        G.QShortcut(G.QKeySequence("Ctrl+Return"), self.entry, self.submit, context=Qt.WidgetShortcut)

    def validate(self):
        value = self.entry.toPlainText()
        try:
            checked(value)
        except ValueError as exc:
            self.send.setEnabled(False)
            if value:
                self.note.setText(str(exc))
                return
        else:
            self.send.setEnabled(self.active)
        self.note.setText("Team updates reach every agent on its next turn. Open direct chat to reply to an agent."
                          if self.active else "This team conversation is closed.")

    def submit(self):
        if not self.send.isEnabled() or not self.key:
            return
        try:
            self.mission.broadcast(self.key, self.entry.toPlainText())
        except (ValueError, LookupError, OSError) as exc:
            self.note.setText(one_line(exc))
        else:
            self.entry.clear()
            self.note.setText("Sent to the team.")

    def set_team(self, lead, tasks):
        key = lead["id"] if lead and lead.get("team_chat") else None
        changed = key != self.key
        if changed:
            if self.key and self.entry.toPlainText():
                self.drafts[self.key] = self.entry.toPlainText()
            self.key, self.stamp = key, None
            self.entry.setPlainText(self.drafts.pop(key, ""))
            self.thread.clear()
            self.people.clear()
        if not key:
            self.active = False
            self.send.setEnabled(False)
            return
        members = []
        for role, ident in roles(lead).items():
            task = tasks.get(ident, {})
            info = task.get("agent", {})
            if task.get("fleet_id") == key and info.get("team_chat"):
                state = "Reply needed" if info["state"] == "question" else info["state"].capitalize()
                members.append((ident, f'{role}  ·  {one_line(info["model"], 40)}  ·  {state}'))
        posts = lead.get("team_posts", [])
        stamp = members, len(posts), lead["state"]
        if stamp == self.stamp:
            return
        self.stamp = stamp
        selected = self.people.currentData()
        self.people.clear()
        for ident, title in members:
            self.people.addItem(title, ident)
        self.people.setCurrentIndex(max(0, self.people.findData(selected)))
        self.active = lead["state"] in ACTIVE
        self.title.setText(f"{len(members)} agents  ·  {len(posts)} posts")
        self.entry.setVisible(self.active)
        self.send.setVisible(self.active)
        self.validate()
        scroll = self.thread.verticalScrollBar()
        bottom, position = changed or scroll.maximum() - scroll.value() < 12, scroll.value()
        lines = []
        for row in posts:
            sender = escape(one_line(row["sender"]))
            recipient = escape(one_line(row.get("recipient", "Team")))
            title = f"{sender} → {recipient}"
            if row.get("kind") == "question":
                title += " · Question " + escape(one_line(row["id"]))
            elif row.get("kind") == "reply":
                title += " · Reply to " + escape(one_line(row["reply_to"]))
            when = datetime.fromtimestamp(row["time"]).strftime("%H:%M")
            color = "#92d8bd" if sender == "You" else "#ffb17a"
            body = escape(clean(row["text"], 2048, 2048)).replace("\n", "<br>")
            lines.append(f'<p style="color:{color};font-weight:700;margin-bottom:4px">{title} &nbsp; {when}</p>'
                         f'<p style="margin-top:0;margin-bottom:16px">{body}</p>')
        self.thread.setHtml("".join(lines))
        scroll.setValue(scroll.maximum() if bottom else position)
