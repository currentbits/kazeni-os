"""Plain-text live conversation over the registered worker connection."""
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from . import agent_dispatch, remote_chat
from .agent_panel import STATES
from .conversation import LIMIT
from .mission_ui import Job, button, column, label, row
from .workers import display_text


class RemoteChatDialog(W.QDialog):
    def __init__(self, parent, mission, dispatch_id):
        super().__init__(parent)
        self.mission, self.dispatch_id = mission, dispatch_id
        self.job = self.turn = None
        self.events = None
        self.closed = False
        self.setWindowTitle("Remote agent chat")
        self.resize(690, 540)
        layout = column(self, 20)
        self.status = label("Connecting to the worker…", "muted", True)
        layout.addWidget(self.status)
        self.thread = W.QPlainTextEdit(readOnly=True, objectName="code")
        self.thread.setAccessibleName("Remote conversation")
        layout.addWidget(self.thread, 1)
        self.entry = W.QPlainTextEdit(placeholderText="Message this agent…", objectName="brief")
        self.entry.setAccessibleName("Message to the remote agent")
        self.entry.setMaximumHeight(96)
        self.entry.textChanged.connect(self.update_send)
        layout.addWidget(self.entry)
        self.note = label("", "muted", True)
        self.message_note = ""
        self.send_button = button("Send", self.submit, "primary")
        self.send_button.setAutoDefault(False)
        self.send_button.setToolTip("Send to the current turn · Ctrl+Enter")
        self.send_button.setEnabled(False)
        close = button("Close", self.reject)
        close.setAutoDefault(False)
        layout.addLayout(row(self.note, None, close, self.send_button))
        G.QShortcut(G.QKeySequence("Ctrl+Return"), self.entry, self.submit, context=Qt.WidgetShortcut)
        self.timer = C.QTimer(self, interval=1500)
        self.timer.timeout.connect(self.refresh)

    def showEvent(self, event):
        super().showEvent(event)
        if not self.closed:
            self.timer.start()
            self.refresh()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def refresh(self):
        self._start("state", lambda: agent_dispatch.chat_state(self.mission, self.dispatch_id))

    def _start(self, action, work):
        if self.job is not None or not self.isVisible():
            return
        self.job = Job(action, work)
        self.job.signals.done.connect(self.completed, Qt.QueuedConnection)
        C.QThreadPool.globalInstance().start(self.job)
        self.update_send()

    def update_send(self):
        text = self.entry.toPlainText()
        try:
            remote_chat.validate(self.turn, text)
        except ValueError:
            self.send_button.setEnabled(False)
        else:
            self.send_button.setEnabled(self.job is None)
        too_long = len(text) > LIMIT or len(text.encode(errors="replace")) > LIMIT
        self.note.setText("Shorten the message to 4 KiB." if too_long else self.message_note)

    def submit(self):
        if not self.send_button.isEnabled():
            return
        turn, text = self.turn, self.entry.toPlainText()
        self.message_note = "Sending…"
        self.entry.setReadOnly(True)
        self._start("send", lambda: agent_dispatch.chat_send(self.mission, self.dispatch_id,
                                                           text, question_id=turn))

    @C.Slot(object, object, object)
    def completed(self, action, result, error):
        self.job = None
        if action == "send":
            self.turn = None
            self.entry.setReadOnly(False)
            if error is not None:
                self.message_note = display_text(error, 300)
            else:
                self.entry.clear()
                self.message_note = "Message accepted by the worker."
            self.refresh()
        elif error is not None:
            self.turn = None
            self.status.setText(display_text(error, 300))
        else:
            self.render(result)
        self.update_send()

    def render(self, data):
        self.turn = data["turn"]
        phase = data["state"]
        status = "Waiting for your reply" if phase == "question" else STATES.get(phase, (phase.capitalize(),))[0]
        if data["limit"]:
            status += f" · Turn {data['step']} of {data['limit']}"
        if data["queued"]:
            status += " · Message queued"
        elif self.turn:
            status += " · Reply available" if phase == "question" else " · A message can redirect this turn"
        self.status.setText(status)
        self.closed = phase in remote_chat.TERMINAL
        self.entry.setReadOnly(self.closed)
        if self.closed:
            self.timer.stop()
        events = data["events"]
        if events != self.events:
            self.events = events
            captions = {"message": "Agent", "question": "Agent question",
                        "owner": "Owner reply", "finish": "Finished"}
            scroll = self.thread.verticalScrollBar()
            position, bottom = scroll.value(), scroll.maximum() - scroll.value() < 12
            self.thread.setPlainText("\n\n".join(f"{captions[event['kind']]}\n{event['text']}" for event in events))
            scroll.setValue(scroll.maximum() if bottom else position)
