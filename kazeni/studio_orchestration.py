"""One Studio workspace for a local session's conversation, desktop and export."""
import time

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .agent_panel import AgentPanel, ElidedLabel, STATES, one_line, tip
from .review import ReviewPane
from .studio_chat import StudioChat
from .studio_editor import _button, _label
from .studio_style import MINT, icon


def panel(name):
    frame = W.QFrame(objectName=name)
    layout = W.QVBoxLayout(frame)
    layout.setContentsMargins(12, 12, 12, 12)
    layout.setSpacing(9)
    return frame, layout


def layer(title, detail):
    row = W.QHBoxLayout()
    row.addWidget(_label(title, "orchestrationSection"))
    row.addStretch()
    row.addWidget(detail)
    return row


class Preview(W.QWidget):
    """Paint a read-only capture at its original aspect ratio."""
    def __init__(self):
        super().__init__(objectName="orchestrationScreen")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setMinimumHeight(130)
        self.image = G.QImage()
        self.message = ""
        self.mark = icon("screen", MINT).pixmap(26, 26)

    def set_frame(self, image=None, message=""):
        self.image = image if image is not None else G.QImage()
        self.message = message
        self.setAccessibleName(message or "Read-only guest desktop")
        self.update()

    def paintEvent(self, event):
        painter = G.QPainter(self)
        if self.image.isNull():
            painter.drawPixmap((self.width() - 26) // 2, self.height() // 2 - 30, self.mark)
            painter.setPen(G.QColor("#afc2bd"))
            painter.drawText(self.rect().adjusted(14, self.height() // 2, -14, 0),
                             Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap, self.message)
            return
        painter.setRenderHint(G.QPainter.SmoothPixmapTransform)
        area = self.rect().adjusted(4, 4, -4, -4)
        size = self.image.size().scaled(area.size(), Qt.KeepAspectRatio)
        bounds = C.QRect(C.QPoint(), size)
        bounds.moveCenter(area.center())
        painter.drawImage(bounds, self.image)


class StudioOrchestration(W.QWidget):
    """Select a coding session while keeping Studio's editor and Git state open."""
    def __init__(self, studio):
        super().__init__(objectName="studioOrchestration")
        self.studio, self.mission = studio, studio.mission
        self.tasks = {}
        self.current = self.target = self.rows = self.patch_key = self.job = None
        self.epoch = 0
        self.captured = 0
        self.closed = False
        self.timer = C.QTimer(self, interval=1000)
        self.timer.timeout.connect(self.poll_preview)

        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        hero, hero_layout = panel("orchestrationHeader")
        heading = W.QHBoxLayout()
        heading.addWidget(_label("Orchestration", "orchestrationTitle"))
        heading.addStretch()
        if callable(getattr(studio.parent(), "show_agent_dispatch", None)):
            self.remote = _button("Remote agents…", lambda: studio.parent().show_agent_dispatch(),
                                  glyph="fleet", tip="Open dispatch and review for registered workers")
            heading.addWidget(self.remote)
        hero_layout.addLayout(heading)
        layout.addWidget(hero)

        self.split = W.QSplitter(Qt.Horizontal, objectName="orchestrationSplit")
        self.split.setChildrenCollapsible(False)
        layout.addWidget(self.split, 1)
        sidebar, side = panel("orchestrationPanel")
        self.count = _label("", "orchestrationMeta")
        side.addLayout(layer("Sessions", self.count))
        self.search = W.QLineEdit(placeholderText="Find a session")
        self.search.setAccessibleName("Find a session")
        self.search.addAction(icon("search"), W.QLineEdit.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.render)
        self.search.returnPressed.connect(lambda: self.sessions.setFocus())
        side.addWidget(self.search)
        self.sessions = W.QListWidget(objectName="orchestrationSessions")
        self.sessions.setAccessibleName("Coding sessions")
        self.sessions.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.sessions.currentItemChanged.connect(self.show_task)
        self.sessions.itemActivated.connect(lambda _: self.focus_conversation())
        side.addWidget(self.sessions, 1)
        self.split.addWidget(sidebar)

        conversation, body = panel("orchestrationPanel")
        self.title = ElidedLabel("orchestrationSessionTitle")
        self.meta = ElidedLabel("orchestrationMeta")
        body.addWidget(self.title)
        body.addWidget(self.meta)
        self.center = W.QStackedWidget()
        self.center.setMinimumWidth(210)
        self.empty = _label("", "studioMuted", wrap=True)
        self.empty.setAlignment(Qt.AlignCenter)
        self.chat = StudioChat(self.mission)
        self.chat.stop.connect(studio.stop_agent)
        self.activity = AgentPanel()
        self.activity.stop_requested.connect(lambda: studio.stop_agent(self.current))
        for widget in (self.empty, self.chat, self.activity):
            self.center.addWidget(widget)
        body.addWidget(self.center, 1)
        self.split.addWidget(conversation)

        output = W.QSplitter(Qt.Vertical, objectName="orchestrationSplit")
        output.setChildrenCollapsible(False)
        desktop, desktop_layout = panel("orchestrationPanel")
        self.pause = _button("Pause", self.toggle_preview, tip="Pause the read-only capture")
        desktop_layout.addLayout(layer("Desktop", self.pause))
        self.preview = Preview()
        desktop_layout.addWidget(self.preview, 1)
        self.preview_status = _label("", "orchestrationMeta")
        desktop_layout.addWidget(self.preview_status)
        output.addWidget(desktop)

        patch, patch_layout = panel("orchestrationPanel")
        self.open_review = _button("Open review", self.review_session, glyph="git",
                                   tip="Open Agent patch for review, merge or worktree actions")
        patch_layout.addLayout(layer("Agent patch", self.open_review))
        self.review = ReviewPane()
        self.review.file_list.setAccessibleName("Exported patch files")
        self.patch_empty = _label("", "studioMuted", wrap=True)
        self.patch_empty.setAlignment(Qt.AlignCenter)
        self.patch_stack = W.QStackedWidget()
        self.patch_stack.addWidget(self.patch_empty)
        self.patch_stack.addWidget(self.review)
        patch_layout.addWidget(self.patch_stack, 1)
        output.addWidget(patch)
        self.split.addWidget(output)
        self.split.setSizes([205, 455, 432])
        self.split.setStretchFactor(1, 1)
        self.split.setStretchFactor(2, 1)
        output.setSizes([270, 320])
        output.setStretchFactor(0, 1)
        output.setStretchFactor(1, 1)

        for key, slot in (("Ctrl+L", self.search.setFocus), ("Ctrl+Shift+R", self.focus_conversation)):
            G.QShortcut(G.QKeySequence(key), self, slot, context=Qt.WidgetWithChildrenShortcut)
        for button in self.findChildren(W.QPushButton):
            button.setAutoDefault(False)
        self.paused = False
        self.render()

    def focus_conversation(self):
        if self.center.currentWidget() is self.chat:
            (self.chat.entry if self.chat.entry.isVisible() else self.chat.thread).setFocus()
        elif self.center.currentWidget() is self.activity:
            self.activity.activity.setFocus()

    def update_tasks(self, tasks):
        self.tasks = {task["id"]: task for task in tasks if task.get("mode") == "coding"}
        if self.studio.tabs.currentWidget() is self:
            self.render()

    def focus_session(self, key):
        if key in self.tasks:
            with C.QSignalBlocker(self.search):
                self.search.clear()
            self.render(focus=key)
            self.focus_conversation()
        else:
            self.search.setFocus()

    def render(self, *_args, focus=None):
        query = self.search.text().strip().casefold()
        rows = []
        for key, task in self.tasks.items():
            run = task.get("agent") or {}
            title = one_line(task.get("title") or run.get("prompt") or key, 100)
            state = (task.get("outcome") if task["state"] == "closed" else run.get("state")) or task["state"]
            label = STATES.get(state, (one_line(state).capitalize(),))[0]
            model = one_line(run.get("model"), 72) or "Manual desktop"
            if query in f"{key} {title} {label} {model} {task.get('source_branch', '')}".casefold():
                rows.append((key, title, label, model, state == "question"))
        if self.rows != rows or focus:
            self.rows = rows
            selected = focus or self.current
            scroll = self.sessions.verticalScrollBar().value()
            with C.QSignalBlocker(self.sessions):
                self.sessions.clear()
                selected_row = 0
                for index, (key, title, state, model, question) in enumerate(rows):
                    item = W.QListWidgetItem(f"{title}\n{state} · {model}")
                    item.setData(Qt.UserRole, key)
                    item.setToolTip(tip(f"{title}\n{state} · {model}\n{key}"))
                    if question:
                        item.setForeground(G.QColor("#ffb586"))
                    self.sessions.addItem(item)
                    if key == selected:
                        selected_row = index
                self.sessions.setCurrentRow(selected_row if rows else -1)
            if focus:
                self.sessions.scrollToItem(self.sessions.currentItem())
            else:
                self.sessions.verticalScrollBar().setValue(scroll)
        self.count.setText(str(len(rows)))
        self.show_task()

    def show_task(self, *_):
        item = self.sessions.currentItem()
        self.current = item.data(Qt.UserRole) if item else None
        task = self.tasks.get(self.current, {})
        run = task.get("agent") or {}
        self.chat.set_task(task)
        if run.get("conversation"):
            self.center.setCurrentWidget(self.chat)
        elif run:
            self.activity.set_run(run)
            self.center.setCurrentWidget(self.activity)
        else:
            self.empty.setText("This desktop has no agent conversation." if task else
                               "Change the filter to find a session." if self.tasks else
                               "Launch an agent to follow its conversation and review its changes here.")
            self.center.setCurrentWidget(self.empty)
        title = task.get("title") or run.get("prompt") or self.current or "No session selected"
        self.title.set_full(one_line(title, 120))
        branch = one_line(task.get("source_branch"), 90)
        self.meta.set_full(" · ".join(filter(None, (branch, task.get("commit", "")[:12]))))
        self.meta.setVisible(bool(task))
        self.update_patch(task)
        eligible = task.get("state") in ("running", "exporting") and not task.get("paused")
        target = ((self.current, task.get("vm_pid"), task.get("started_at"), task.get("boot_attempt"))
                  if eligible else None)
        if target != self.target:
            self.target = target
            self.epoch += 1
            self.captured = 0
        self.pause.setEnabled(bool(target))
        self.update_preview_state()

    def update_patch(self, task):
        available = task.get("state") == "closed" and task.get("outcome") == "success"
        key = self.current, available
        if key == self.patch_key:
            return
        self.patch_key = key
        patch = b""
        message = ("The exported patch appears after a successful session." if task else
                   "Select a session to inspect its export.")
        if available:
            try:
                patch = self.mission.patch(self.current)
                message = "This session exported no changes."
            except (ValueError, OSError, LookupError) as exc:
                message = one_line(exc)
        self.review.set_patch(patch, message)
        self.patch_empty.setText(message)
        self.patch_stack.setCurrentWidget(self.review if patch else self.patch_empty)
        # Manual desktops use the same read-only diff. The Agents tab owns agent-specific actions.
        self.open_review.setEnabled(bool(patch and task.get("agent")))

    def review_session(self):
        if self.open_review.isEnabled():
            self.studio.open_orchestration_review(self.current)

    def toggle_preview(self):
        self.paused = not self.paused
        self.epoch += 1
        self.pause.setText("Resume" if self.paused else "Pause")
        self.pause.setToolTip("Resume the read-only capture" if self.paused else "Pause the read-only capture")
        self.update_preview_state()

    def update_preview_state(self):
        if self.target is None:
            self.preview.set_frame(message="The desktop opens when the VM is running." if self.current else
                                   "Select a running session.")
            self.preview_status.setText("Unavailable")
        elif not self.captured:
            self.preview.set_frame(message="Preview paused" if self.paused else "Waiting for a desktop frame…")
        if self.target:
            self.preview_status.setText("Paused" if self.paused else
                                        "Live · Read-only" if self.captured else "Waiting · Read-only")
        self.sync_preview()

    def sync_preview(self):
        active = (self.target is not None and not self.closed and not self.paused and self.isVisible()
                  and self.window().isActiveWindow() and not self.window().isMinimized())
        if active and not self.timer.isActive():
            self.timer.start()
            self.poll_preview()
        elif not active and self.timer.isActive():
            self.timer.stop()
            self.epoch += 1

    def showEvent(self, event):
        super().showEvent(event)
        self.sync_preview()

    def hideEvent(self, event):
        self.timer.stop()
        self.epoch += 1
        super().hideEvent(event)

    def poll_preview(self):
        if not self.timer.isActive() or self.job is not None:
            return
        # These are also used by Mission Control's Fleet previews.
        from .mission_ui import Job, read_previews
        key, *identity = self.target
        batch = [(key, tuple(identity))]
        mission = self.mission
        self.job = Job((self.epoch, key), lambda: read_previews(mission, batch))
        self.job.signals.done.connect(self.preview_ready, Qt.QueuedConnection)
        C.QThreadPool.globalInstance().start(self.job)

    @C.Slot(object, object, object)
    def preview_ready(self, request, frames, error):
        self.job = None
        epoch, key = request
        if epoch != self.epoch or not self.timer.isActive():
            return
        frame = (frames or {}).get(key)
        if frame and frame[1] != self.captured:
            self.captured = frame[1]
            self.preview.set_frame(frame[2])
        elif not frame and time.time() - self.captured > 8:
            self.captured = 0
        self.update_preview_state()

    def shutdown(self):
        self.closed = True
        self.epoch += 1
        self.timer.stop()
