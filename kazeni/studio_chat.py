"""Private conversation view for one Studio-launched agent at a time."""
from datetime import datetime
from html import escape

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .agent_panel import ACTIVE, STATES, clean, one_line
from .conversation import LIMIT


class StudioChat(W.QWidget):
    stop = C.Signal(str)

    def __init__(self, mission):
        super().__init__()
        self.mission = mission
        self.key = self.turn = self.sent = self.stamp = None
        self.drafts = {}
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        bar = W.QHBoxLayout()
        self.status = W.QLabel(textFormat=Qt.PlainText, wordWrap=True, objectName="studioOk")
        self.stop_button = W.QPushButton("Stop agent", clicked=self.request_stop)
        bar.addWidget(self.status, 1)
        bar.addWidget(self.stop_button)
        layout.addLayout(bar)
        self.thread = W.QTextBrowser(openLinks=False, openExternalLinks=False)
        self.thread.setAccessibleName("Conversation history")
        self.thread.setStyleSheet("background:#10191b; border:1px solid #293638; border-radius:9px; padding:12px")
        layout.addWidget(self.thread, 1)
        self.entry = W.QPlainTextEdit(placeholderText="Message this agent…")
        self.entry.setAccessibleName("Reply to Studio agent")
        self.entry.setFixedHeight(78)
        self.entry.setStyleSheet("background:#1b282a; border:1px solid #405153; border-radius:9px; padding:8px")
        self.entry.textChanged.connect(self.validate)
        layout.addWidget(self.entry)
        actions = W.QHBoxLayout()
        self.hint = W.QLabel(textFormat=Qt.PlainText, objectName="studioMuted", wordWrap=True)
        actions.addWidget(self.hint, 1)
        self.send = W.QPushButton("Send", objectName="primary", clicked=self.submit)
        self.send.setToolTip("Send to the selected model  ·  Ctrl+Enter")
        self.send.setAutoDefault(False)
        actions.addWidget(self.send)
        layout.addLayout(actions)
        G.QShortcut(G.QKeySequence("Ctrl+Return"), self.entry, self.submit, context=Qt.WidgetShortcut)
        self.note = ""

    def request_stop(self):
        if self.key:
            self.stop_button.setEnabled(False)
            self.stop.emit(self.key)

    def validate(self):
        text = self.entry.toPlainText()
        too_long = len(text.encode()) > LIMIT
        self.send.setEnabled(bool(self.turn and self.turn != self.sent and text.strip() and not too_long))
        self.hint.setText("Shorten the message to 4 KiB." if too_long else self.note)

    def submit(self):
        if not self.send.isEnabled():
            return
        try:
            self.mission.message_agent(self.key, self.turn, self.entry.toPlainText())
        except (ValueError, LookupError, OSError) as exc:
            self.note = one_line(exc)
        else:
            self.sent = self.turn
            self.entry.clear()
            self.note = "Message queued for this turn."
        self.validate()

    def set_task(self, task):
        run = task.get("agent", {}) if task else {}
        key = task["id"] if run.get("conversation") else None
        changed = key != self.key
        if changed:
            if self.key and self.entry.toPlainText().strip():
                self.drafts[self.key] = self.entry.toPlainText()
            self.key, self.stamp, self.sent = key, None, None
            self.entry.setPlainText(self.drafts.pop(key, ""))
            self.thread.clear()
        if not key:
            self.turn = None
            self.validate()
            return
        state = run["state"]
        model = one_line(run["model"], 80)
        label = STATES.get(state, (state,))[0]
        self.status.setText(f"{model}   ·   {label}   ·   Turn {run['step']} of {run['limit']}")
        self.stop_button.setVisible(state in ACTIVE)
        if changed:
            self.stop_button.setEnabled(True)
        turn = run.get("reply_id") if (state in ("thinking", "question") and task["state"] == "running"
                                      and not task.get("paused") and not task.get("suspend_requested")) else None
        if changed or self.turn != turn or self.stamp is None or self.stamp[0] != state:
            self.turn = turn
            if turn and turn == self.sent:
                self.note = "Message queued for this turn."
            elif turn:
                self.note = ("Your answer goes to the model and is saved here. The VM clock is running."
                             if state == "question" else
                             "Send to redirect this turn. Its pending action will be skipped. Messages are saved here.")
            elif state in ACTIVE:
                self.note = "You can reply while the agent is thinking or waiting for you, before its last turn."
            else:
                self.note = "This conversation is closed." if state != "suspended" else "Resume the VM to continue."
        self.entry.setVisible(state in ACTIVE)
        self.send.setVisible(state in ACTIVE)
        self.validate()
        events = run.get("events", [])
        stamp = state, len(events)
        if self.stamp == stamp:
            return
        self.stamp = stamp
        scroll = self.thread.verticalScrollBar()
        bottom, position = changed or scroll.maximum() - scroll.value() < 12, scroll.value()
        lines = []
        def message(name, text, color, when=""):
            body = escape(clean(text, 20000, 400)).replace("\n", "<br>")
            lines.append(f'<p style="color:{color};font-size:12px;font-weight:700;margin-bottom:4px">'
                         f'{name} &nbsp; {when}</p><p style="margin-top:0;margin-bottom:16px">{body}</p>')
        message("YOU", run["prompt"], "#9cdec5")
        for event in events:
            kind, text = event["kind"], event["text"]
            when = datetime.fromtimestamp(event["time"]).strftime("%H:%M") if event.get("time") else ""
            if kind == "owner":
                message("YOU", text, "#9cdec5", when)
            elif kind in ("message", "finish", "question"):
                message({"message": "AGENT", "finish": "FINISHED", "question": "YOUR INPUT NEEDED"}[kind],
                        text, "#ffb586", when)
            elif kind in ("error", "retry", "package", "delegation", "status", "team"):
                message(kind.upper(), text, "#a9bcb8", when)
            elif kind == "command":
                message("GUEST COMMAND", one_line(text, 170), "#a9bcb8", when)
        self.thread.setHtml("".join(lines))
        scroll.setValue(scroll.maximum() if bottom else position)
