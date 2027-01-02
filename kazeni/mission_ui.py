"""Native, owner-side session manager. No web server or remote control listener."""
from datetime import datetime
from html import escape
import os
import subprocess
import threading
import time

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from . import agent, clients, device, fleet, hibernate, providers, vault
from .notifications import KitsuNotifications
from .agent_panel import AgentPanel
from .approvals_panel import ApprovalsPanel
from .model_picker import ModelPicker, MODELS as MODEL_PRESETS
from .fleet_panel import FleetPanel
from .clients_panel import ClientsPanel, Connect
from .palette import Palette
from .workers_panel import WorkersPanel
from .workspaces_panel import WorkspacesPanel
from .controller import ROOT
from .mission import Mission
from .review import ReviewPane
from .project_shelf import ProjectShelf
from .project_shelf_panel import ProjectShelfDialog
from .workspaces import active_id

ASSETS = ROOT / "design/assets"
MINT, PEACH, MUTED, RED = "#92d8bd", "#ffb17a", "#95a5a6", "#f28e86"
STYLE = """
QMainWindow, QDialog, QWidget#main {background:#131a1c}
QWidget {color:#f7f2e7; font-size:14px; font-weight:500}
QWidget#sidebar {background:#151f21; border-right:1px solid #293436}
QLabel#muted {color:#99aaab; font-size:13px}
QLabel#caption {color:#94a5a7; letter-spacing:1.4px; font-size:11px; font-weight:700}
QLabel#heading {font-size:23px; font-weight:750}
QLabel#brand {font-size:20px; font-weight:800}
QPushButton, QComboBox, QLineEdit, QSpinBox {
  background:#1c2729; border:1px solid #334043; border-radius:8px;
  padding:8px 13px; font-weight:600; min-height:19px}
QPushButton:hover {background:#273639; border-color:#46595b}
QPushButton:checked {color:#ffb586; border-color:#ffb17a}
QPushButton:focus, QLineEdit:focus, QComboBox:focus, QSpinBox:focus {border-color:#9caca8}
QPushButton#primary {background:#ffb17a; border-color:#ffb17a; color:#271d19; font-weight:750}
QPushButton#primary:hover {background:#ffbf96}
QPushButton:disabled, QPushButton#primary:disabled {background:#1b2325; color:#657578; border-color:#293437}
QWidget#approval {background:#332821; border:1px solid #74543f; border-radius:10px}
QPushButton#repo {text-align:left}
QPushButton#nav {text-align:left; background:transparent; color:#c9d4d2; border:1px solid transparent;
  padding:7px 10px; font-weight:600}
QPushButton#nav:hover {background:#202d2f; color:#fff9ed}
QPushButton#nav:checked {background:#322a24; color:#ffb586; border-color:#564136}
QPushButton#nav:focus {border-color:#92d8bd}
QListWidget#sessions {border:none; background:transparent; outline:none}
QPlainTextEdit#code, QComboBox QAbstractItemView {
  background:#0e1517; color:#cfe0da; border:1px solid #334043; border-radius:8px; padding:10px}
QPlainTextEdit#code {font-family:"DejaVu Sans Mono"; font-size:13px}
QTabWidget::pane {border:none; border-top:1px solid #2b3537; top:-1px; padding-top:16px}
QTabBar::tab {color:#9eaeae; padding:12px 14px; font-weight:650; border-bottom:2px solid transparent}
QTabBar::tab:selected {color:#ffb586; border-bottom:2px solid #ffb17a}
QTabBar::tab:hover {color:#f7f2e7}
QWidget#screen {background:#090f10; border-radius:9px}
QScrollBar:vertical {width:8px; background:transparent}
QScrollBar::handle:vertical {background:#394848; border-radius:4px; min-height:32px}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {height:0}
"""


def label(text="", name="", wrap=False):
    item = W.QLabel(objectName=name)
    item.setTextFormat(Qt.PlainText)
    item.setText(text)
    item.setWordWrap(wrap)
    return item


def button(text, slot, name=""):
    item = W.QPushButton(text, objectName=name)
    item.setCursor(Qt.PointingHandCursor)
    item.clicked.connect(slot)
    return item


def navigation(text, slot, path, *, checkable=True):
    item = button(text, slot, "nav")
    item.setCheckable(checkable)
    icon = G.QIcon()
    for state, ink in ((G.QIcon.Off, "#91afaa"), (G.QIcon.On, PEACH)):
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="48" height="48" viewBox="0 0 24 24">'
               f'<path fill="none" stroke="{ink}" stroke-width="1.8" stroke-linecap="round" '
               f'stroke-linejoin="round" d="{path}"/></svg>')
        pixmap = G.QPixmap()
        pixmap.loadFromData(svg.encode(), "SVG")
        icon.addPixmap(pixmap, G.QIcon.Normal, state)
    item.setIcon(icon)
    item.setIconSize(C.QSize(19, 19))
    return item


def row(*items):
    layout = W.QHBoxLayout()
    layout.setSpacing(10)
    for item in items:
        if item is None:
            layout.addStretch()
        else:
            layout.addWidget(item)
    return layout


def column(widget, margin=0, gap=12):
    layout = W.QVBoxLayout(widget)
    layout.setContentsMargins(margin, margin, margin, margin)
    layout.setSpacing(gap)
    return layout


def fox(size):
    image = G.QPixmap(str(ASSETS / "fox.webp"))
    return image.copy(0, 0, image.width()//2, image.height()//2).scaled(
        size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)


def name(task):
    return task.get("title") or ("Coding session" if task.get("mode") == "coding" else "Git report")


def status(task):
    if task["state"] == "provisioning" and task.get("boot_attempt") == 2:
        return "Retrying startup", PEACH
    if task["state"] == "closed":
        outcome = task.get("outcome")
        return {"success": ("Completed", MINT), "failed": ("Failed", RED)}.get(
            outcome, ((outcome or "closed").capitalize(), MUTED))
    if task.get("pending_package") or task.get("delegation"):
        return "Approval needed", PEACH
    if task.get("paused"):
        return "Paused", PEACH
    if task.get("agent") and task["state"] == "running":
        state = task["agent"]["state"]
        if state in ("failed", "stopped"):
            return "Agent " + state, RED if state == "failed" else PEACH
        return state.capitalize(), MINT
    return task["state"].capitalize(), MINT if task["state"] == "running" else PEACH


def stamp(timestamp):
    return datetime.fromtimestamp(timestamp).strftime("%d %b, %H:%M")


class SessionDelegate(W.QStyledItemDelegate):
    def sizeHint(self, option, index):
        return C.QSize(180, 64)

    def paint(self, painter, option, index):
        task = index.data(Qt.UserRole)
        rect = option.rect.adjusted(0, 2, -3, -2)
        painter.save()
        painter.setRenderHint(G.QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        if option.state & (W.QStyle.State_Selected | W.QStyle.State_MouseOver):
            painter.setBrush(G.QColor("#283638" if option.state & W.QStyle.State_Selected else "#1e2b2e"))
            painter.drawRoundedRect(rect, 9, 9)
        state, color = status(task)
        painter.setBrush(G.QColor(color))
        painter.drawEllipse(rect.left()+12, rect.top()+17, 7, 7)
        font = painter.font()
        for offset, text, size, ink in (
            (26, name(task), 14, "#f7f2e7"),
            (46, f"{state}  ·  {stamp(task['created_at'])}", 12, MUTED),
        ):
            font.setPixelSize(size)
            font.setBold(size == 14)
            painter.setFont(font)
            painter.setPen(G.QColor(ink))
            painter.drawText(rect.left()+30, rect.top()+offset,
                             painter.fontMetrics().elidedText(text, Qt.ElideRight, rect.width()-40))
        painter.restore()


class Desktop(W.QWidget):
    """Paint the host capture and map opt-in clicks through letterboxing."""
    clicked = C.Signal(int, int)

    def __init__(self):
        super().__init__(objectName="screen")
        self.setAttribute(Qt.WA_StyledBackground)
        self.frame = G.QPixmap()
        self.mascot = fox(110)
        self.message = ""
        self.interactive = False

    def bounds(self):
        size = self.frame.size().scaled(self.size(), Qt.KeepAspectRatio)
        return C.QRect((self.width()-size.width())//2, (self.height()-size.height())//2,
                       size.width(), size.height())

    def mousePressEvent(self, event):
        if not self.interactive or self.frame.isNull() or event.button() != Qt.LeftButton:
            return
        box, pos = self.bounds(), event.position().toPoint()
        if box.contains(pos):
            self.clicked.emit((pos.x()-box.x())*self.frame.width()//box.width(),
                              (pos.y()-box.y())*self.frame.height()//box.height())

    def paintEvent(self, event):
        p = G.QPainter(self)
        if self.frame.isNull():
            p.drawPixmap((self.width()-110)//2, self.height()//2-82, self.mascot)
            p.setPen(G.QColor(MUTED))
            p.drawText(self.rect().adjusted(14, 86, -14, 0), Qt.AlignCenter | Qt.TextWordWrap, self.message)
        else:
            p.setRenderHint(G.QPainter.SmoothPixmapTransform)
            p.drawPixmap(self.bounds(), self.frame)
        p.end()


class JobSignals(C.QObject):
    done = C.Signal(object, object, object)


class Job(C.QRunnable):
    """Keep blocking Git commands and guest RPCs off the event thread."""
    def __init__(self, key, work):
        super().__init__()
        self.key, self.work, self.signals = key, work, JobSignals()

    def run(self):
        try:
            result = self.work()
            if isinstance(result, dict) and result.get("ok") is False:
                raise ValueError(result.get("error") or "Guest operation failed")
        except Exception as exc:
            self.signals.done.emit(self.key, None, str(exc))
        else:
            self.signals.done.emit(self.key, result, None)


PREVIEW_AGE = 8
PREVIEW_INTERVAL = 1
PREVIEW_BATCH = 4


def read_previews(mission, targets):
    frames = {}
    for task_id, identity in targets:
        try:
            earliest = max(time.time() - PREVIEW_AGE, identity[1] or 0)
            capture = mission.live_preview(task_id, earliest)
            if capture:
                captured, data = capture
                image = G.QImage.fromData(data, "PNG")
                if not image.isNull():
                    if image.width() > 1280 or image.height() > 720:
                        image = image.scaled(1280, 720, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                    frames[task_id] = (identity, captured, image)
        except (OSError, ValueError, LookupError):
            continue
    return frames


class Launch(W.QDialog):
    MODELS = MODEL_PRESETS

    def __init__(self, parent, *, team=False, source=None, workspace_id=None, workflow=None):
        super().__init__(parent)
        self.team = team
        self.source = source
        self.needs = None
        self.overrides = [None] * fleet.MAX_ASSIGNMENTS
        self.setWindowTitle("Review follow-up" if source else "New fleet" if team else "New session")
        self.setFixedWidth(650 if team else 550)
        outer = column(self, gap=0)
        scroll = W.QScrollArea(frameShape=W.QFrame.NoFrame, widgetResizable=True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        outer.addWidget(scroll)
        self.content = W.QWidget(objectName="main")
        scroll.setWidget(self.content)
        layout = column(self.content, 16 if team else 22, 6 if team else 10)
        self.heading = label(self.windowTitle(), "heading")
        layout.addWidget(self.heading)
        ref = (f"Source {source['commit'][:8]} + exported patch  ·  Expires {stamp(source['expires_at'])}"
               if source else "Committed HEAD only")
        self.revision = label(f"{parent.mission.repo.name}  ·  {ref}", "muted", True)
        layout.addWidget(self.revision)
        if source:
            layout.addWidget(label(f"From “{name(source)}”. Review the proposed task before sharing it "
                                   "with another model. The new VM starts after the source shuts down.", wrap=True))
        self.mode = W.QComboBox()
        self.mode.addItem("Run a coding agent", "agent")
        self.mode.addItem("Manual coding session   /   MCP", "coding")
        self.mode.addItem("Git report   /   Automatic", "report")
        layout.addWidget(self.mode)
        self.mode.setHidden(team or bool(source))
        self.workspace = W.QComboBox()
        self.workspace.setAccessibleName("Workspace")
        self.workspace.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.workspace.addItem("No workspace", None)
        self.memory = W.QCheckBox("Include memory")
        self.memory.setToolTip("Review the saved notes before sharing them with all selected models.")
        self.notes = {}
        if not source:
            try:
                workspaces = parent.mission.workspaces()
            except (ValueError, LookupError, OSError):
                if workspace_id is not None:
                    raise
                workspaces = []
                layout.addWidget(label("Workspace data unavailable. Open Workspaces for details.", "muted"))
            for record in workspaces:
                self.workspace.addItem(record["name"], record["id"])
                self.notes[record["id"]] = record["memory"]
        if workspace_id is not None:
            if workspace_id not in self.notes:
                raise ValueError("Workspace no longer available. Reload Workspaces.")
            self.workspace.setCurrentIndex(self.workspace.findData(workspace_id))
        if self.notes:
            selection = row(label("Workspace", "muted"), self.workspace, self.memory)
            selection.setStretch(1, 1)
            layout.addLayout(selection)
            self.workspace.currentIndexChanged.connect(self.workspace_changed)
            self.mode.currentIndexChanged.connect(self.workspace_changed)
            self.workspace_changed()
        if team:
            self.strategy = W.QComboBox()
            self.strategy.addItem("Parallel", "parallel")
            self.strategy.addItem("In sequence", "sequence")
            self.models = button("Agent models…", self.choose_models)
            self.more = button("Add task", self.add_assignment)
            self.more.setHidden(bool(workflow))
            layout.addLayout(row(label("CHILD ASSIGNMENTS", "caption"), None, self.more, self.models, self.strategy))
            self.assignments = []
            count = len(workflow["children"]) if workflow else 3
            for index in range(fleet.MAX_ASSIGNMENTS):
                placeholder = f"Assignment {index + 1}" + (" (optional)" if index > 1 and not workflow else "")
                field = W.QLineEdit(placeholderText=placeholder, maxLength=1024)
                field.setAccessibleName(f"Assignment {index + 1}")
                field.setVisible(index < count)
                self.assignments.append(field)
                layout.addWidget(field)
            layout.addWidget(label("LEAD AGENT", "caption"))
        self.form = W.QWidget()
        form = column(self.form, gap=9)
        form.setSizeConstraint(W.QLayout.SetMinimumSize)
        self.memory_ids, self.agent_context, self.default_entries = (), "", ()
        if not source:
            self.memories = button("Choose memories…", self.choose_memories)
            self.memories.setToolTip("Pick saved project context to review before sharing it with the selected models.")
        if not team and not source:
            self.profiles = button("Use profile…", self.choose_profile)
            form.addLayout(row(label("AGENT TASK", "caption"), None, self.memories, self.profiles))
        elif team:
            form.addLayout(row(label("SHARED CONTEXT", "caption"), None, self.memories))
        self.prompt = W.QPlainTextEdit(objectName="code", placeholderText="What should the agent change and verify?")
        self.prompt.setFixedHeight(70 if team else 104)
        if source:
            self.prompt.setPlainText(source["delegation"]["prompt"])
            self.prompt.setReadOnly(True)
        if team:
            self.prompt.setPlaceholderText("How should the lead verify the combined patches?")
        form.addWidget(self.prompt)
        self.provider = W.QComboBox()
        if device.available():
            self.provider.addItem("On device", "device")
        for title, ident in [("Local API", "local"), ("OpenAI", "openai"), ("Anthropic", "anthropic")]:
            self.provider.addItem(title, ident)
        if not team and not source:
            self.provider.addItem("Shared model", "peer")
        self.model = W.QComboBox(editable=True)
        self.model.setInsertPolicy(W.QComboBox.NoInsert)
        self.model.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.model.setMinimumContentsLength(12)
        self.discover = button("Find models", self.scan)
        models = row(self.provider, self.model, self.discover)
        models.setStretch(1, 1)
        form.addLayout(models)
        self.endpoint = W.QLineEdit(os.environ.get("KAZENI_MODEL_URL", providers.DEFAULT_ENDPOINT))
        self.endpoint.setPlaceholderText("Local API base URL")
        form.addWidget(self.endpoint)
        self.peer = W.QComboBox()
        self.peer.setAccessibleName("Shared model worker")
        self.peer.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.peer_info = label("", "muted", True)
        self.peer_info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.peer.currentIndexChanged.connect(self.peer_changed)
        form.addWidget(self.peer)
        form.addWidget(self.peer_info)
        self.key = W.QLineEdit(echoMode=W.QLineEdit.Password, maxLength=4096)
        self.key.setClearButtonEnabled(True)
        form.addWidget(self.key)
        self.limit = W.QSpinBox(minimum=1, maximum=40, value=16)
        if team:
            self.limit.setRange(4, 40)
            self.limit.setValue(24)
        else:
            form.addLayout(row(label("Maximum model turns"), None, self.limit))
            if not source:
                self.reserve_gpu = W.QCheckBox("Reserve one host GPU for this session")
                self.reserve_gpu.setToolTip("Coordinate Kazeni jobs on this host. No guest GPU is attached. "
                                            "Suspension is unavailable while a GPU is reserved.")
                self.minimum_vram = W.QSpinBox(minimum=0, maximum=1048576, singleStep=1024, suffix=" MiB")
                self.minimum_vram.setAccessibleName("Minimum VRAM on one reserved GPU")
                self.minimum_vram.setSpecialValueText("Any VRAM")
                self.minimum_vram.setPrefix("Min ")
                self.minimum_vram.setEnabled(False)
                self.reserve_gpu.toggled.connect(self.minimum_vram.setEnabled)
                form.addLayout(row(self.reserve_gpu, None, self.minimum_vram))
                self.automatic_recovery = W.QCheckBox("Restart once if the VM exits before the first action")
                self.automatic_recovery.setToolTip(
                    "Use a fresh guest with the same commit, remaining turns and original deadline. "
                    "Kazeni stops if earlier actions might have changed the guest.")
                form.addWidget(self.automatic_recovery)
        if not source:
            self.automatic_worktree = W.QCheckBox("Prepare a local worktree for each exported agent patch")
            self.automatic_worktree.setToolTip(
                "After a successful run, Mission Control will unpack each validated patch on its own "
                "local branch. Your checkout stays untouched. Review untrusted files before using them.")
            form.addWidget(self.automatic_worktree)
        layout.addWidget(self.form)
        self.title = W.QLineEdit(placeholderText="Session name (optional)", maxLength=80)
        layout.addWidget(self.title)
        self.title.setHidden(bool(source))
        self.minutes = W.QSpinBox(minimum=1, maximum=60, value=15, suffix=" min")
        if team:
            self.minutes.setValue(30)
            self.title.setPlaceholderText("Fleet name (optional)")
            layout.addLayout(row(label("Total model turns"), self.limit, None, label("Shared deadline"), self.minutes))
            self.team_chat = W.QCheckBox("Enable team chat and direct questions in Studio")
            layout.addWidget(self.team_chat)
            layout.addWidget(label("All selected models can read shared notes. Agents can also message "
                                   "individual teammates and ask them questions. You can read every post. "
                                   "The shared deadline keeps running.", "muted", True))
        elif not source:
            layout.addLayout(row(label("Time limit including startup"), None, self.minutes))
        self.explanation = label("", "muted", True)
        layout.addWidget(self.explanation)
        self.problem = label("", wrap=True)
        self.problem.setStyleSheet("color:#f28e86")
        self.problem.hide()
        layout.addWidget(self.problem)
        self.submit = button("Launch", self.accept, "primary")
        self.submit.setDefault(True)
        self.actions = row(None, button("Cancel", self.reject), self.submit)
        self.actions.setContentsMargins(16, 0, 16, 16)
        outer.addLayout(self.actions)
        if workflow:
            self.title.setText(workflow["title"])
            self.prompt.setPlainText(workflow["prompt"])
            self.minutes.setValue(workflow["minutes"])
            self.limit.setValue(workflow["limit"])
            self.needs = fleet.validate_needs(workflow["needs"], len(workflow["children"]))
            for field, text in zip(self.assignments, workflow["children"]):
                field.setText(text)
            self.strategy.addItem("Workflow", "workflow")
            self.strategy.setCurrentIndex(self.strategy.findData("workflow"))
            self.strategy.setEnabled(False)
            self.strategy.setToolTip("Change dependencies in Agent workflows.")
            self.limit.setMinimum(max(4, len(self.needs) + 1))
        self.mode.currentIndexChanged.connect(self.describe)
        self.provider.currentIndexChanged.connect(self.configure)
        if team:
            self.strategy.currentIndexChanged.connect(self.describe)
            self.limit.valueChanged.connect(self.describe)
            for field in self.assignments:
                field.textChanged.connect(self.assignment_changed)
            self.forecast_timer = C.QTimer(self, interval=3000)
            self.forecast_timer.timeout.connect(self.update_forecast)
            self.forecast_timer.start()
        self.configure()
        if not source:
            from .agent_memory import MemoryLibrary
            mission = self.parent().mission
            try:
                self.default_entries = MemoryLibrary(mission.repo, getattr(mission, "state_dir", None)).defaults()
                if self.default_entries:
                    self.memory_ids = tuple(entry.id for entry in self.default_entries)
                    self.memories.setText(f"Pinned memories · {len(self.memory_ids)}…")
            except (OSError, ValueError, LookupError) as exc:
                self.problem.setText(f"Could not load pinned memories · {exc}")
                self.problem.show()
        (self.assignments[0] if team else self.prompt).setFocus()

    def offer_pool_review(self, mission, *, commit=None):
        from .ci import revision
        from .pool_jobs import settings

        try:
            policy = settings(mission)
            if not policy["enabled"] or policy["commit"] != (commit or revision(mission.repo, "HEAD")):
                return
        except (OSError, ValueError, LookupError, subprocess.SubprocessError):
            return

        def review():
            from .pool_panel import ComputePoolDialog

            if self.parent().mission is not mission:
                self.reject()
                return
            draft = self.title.text(), self.prompt.toPlainText(), policy["review"]
            dialog = ComputePoolDialog(self, mission, task_draft=draft)
            try:
                dialog.exec()
                if dialog.draft_submitted:
                    self.reject()
            finally:
                dialog.deleteLater()

        action = button("Review pool placement…", review)
        action.setAutoDefault(False)
        action.setToolTip("Review this title and task with the project's approved pool models and limits.")
        self.actions.insertWidget(1, action)

        def update():
            agent = self.mode.currentData() == "agent"
            action.setVisible(agent)
            action.setEnabled(agent and bool(self.prompt.toPlainText().strip()))

        self.mode.currentIndexChanged.connect(update)
        self.prompt.textChanged.connect(update)
        update()

    def workspace_changed(self):
        self.memory.setChecked(False)
        self.memory.setEnabled(bool(self.notes.get(self.workspace.currentData())) and
                               self.mode.currentData() == "agent")

    def choose_memories(self):
        from .agent_memory import MemoryLibrary
        from .memory_editor import MemoryEditor
        mission = self.parent().mission
        try:
            library = MemoryLibrary(mission.repo, getattr(mission, "state_dir", None))
            dialog = MemoryEditor(library, self, selected_ids=self.memory_ids)
            try:
                if dialog.exec():
                    # A manual selection is an explicit snapshot, reviewed again at submission.
                    self.default_entries = ()
                    self.memory_ids, self.agent_context = tuple(dialog.selected_ids), dialog.context
                    count = len(self.memory_ids)
                    self.memories.setText(f"Memories · {count}…" if count else "Choose memories…")
            finally:
                dialog.deleteLater()
        except (ValueError, LookupError, OSError) as exc:
            self.problem.setText(str(exc))
            self.problem.show()
        self.fit_form()

    def confirm_memory(self, notes):
        dialog = W.QDialog(self, windowTitle="Review shared memory")
        dialog.resize(510, 360)
        layout = column(dialog, 20)
        layout.addWidget(label("Share these notes?", "heading"))
        layout.addWidget(label("These notes go to every selected model and stay in local task history. "
                               "Deleting a saved memory won’t erase shared copies.", "muted", True))
        preview = W.QPlainTextEdit(objectName="code", readOnly=True)
        preview.setPlainText(notes)
        layout.addWidget(preview)
        cancel = button("Go back", dialog.reject)
        cancel.setDefault(True)
        layout.addLayout(row(None, cancel, button("Share and launch", dialog.accept, "primary")))
        approved = dialog.exec()
        dialog.deleteLater()
        return approved

    def choose_profile(self):
        from .profile_editor import ProfileEditor, apply_profile
        try:
            dialog = ProfileEditor(self, self.parent().mission)
            try:
                if dialog.exec():
                    apply_profile(self, dialog.profile)
                    self.prompt.setFocus()
            finally:
                dialog.deleteLater()
        except (ValueError, LookupError, OSError) as exc:
            self.problem.setText(str(exc))
            self.problem.show()
        self.fit_form()

    def add_assignment(self):
        for index, field in enumerate(self.assignments):
            if field.isHidden():
                field.show()
                self.more.setEnabled(index + 1 < len(self.assignments))
                self.fit_form()
                field.setFocus()
                break

    def child_prompts(self):
        children = [field.text().strip() for field in self.assignments]
        if self.needs is not None:
            return children[:len(self.needs)]
        while len(children) > 2 and not children[-1]:
            children.pop()
        return children

    def assignment_changed(self):
        for i, field in enumerate(self.assignments):
            if not field.text().strip():
                self.overrides[i] = None
        self.limit.setMinimum(max(4, len(self.child_prompts()) + 1))
        self.describe()

    def choose_models(self):
        children = self.child_prompts()
        picker = ModelPicker(self, children, self.overrides[:len(children)],
                             state_dir=self.parent().mission.state_dir)
        if picker.exec():
            self.overrides[:len(children)] = picker.overrides
            self.describe()
        picker.deleteLater()

    def describe(self):
        mode = self.mode.currentData()
        self.form.setVisible(mode == "agent")
        self.problem.hide()
        self.submit.setText("Launch agent" if mode == "agent" else "Launch")
        if mode == "coding":
            text = "Connect over MCP after launch, or run commands in the guest."
        elif mode == "report":
            text = "The built-in agent generates a Git report and exports a patch."
        else:
            target = "your local server" if self.provider.currentData() == "local" else self.provider.currentText()
            text = (f"Launch sends the task and guest output, including any code the agent reads, to {target}. "
                    "The agent can run guest commands. Activity is saved on this host.")
            if self.provider.currentData() == "device":
                text = ("The model runs on this computer and can issue guest commands. "
                        "Task and activity history stay on this host.")
            if self.provider.currentData() == "peer":
                text = ("The VM runs here. The selected worker and its model receive your instructions, "
                        "conversation and guest output, including any code the agent reads. "
                        "Check the worker identity before launching.")
        if self.team:
            self.submit.setText("Launch fleet")
            custom = [cfg for cfg in self.overrides if cfg]
            self.models.setText(f"Agent models · {len(custom)} custom" if custom else "Agent models…")
            if custom:
                roles = "  ·  ".join(f"{i}  {cfg['provider']} / {cfg['model'][:24]}" if cfg else f"{i}  Lead model"
                                    for i, cfg in enumerate(self.overrides[:len(self.child_prompts())], 1))
                text = (roles + "\nThe lead sees all assignments. Providers may receive inherited code. " + text)
            self.disclosure = text
            self.update_forecast()
        else:
            if self.source:
                self.submit.setText("Approve follow-up")
            self.explanation.setText(text)
        C.QTimer.singleShot(0, self, self.fit_form)

    def update_forecast(self):
        count = len(self.child_prompts())
        share, extra = divmod(self.limit.value(), count + 1)
        strategy = self.strategy.currentData()
        sequential = strategy == "sequence"
        indices = [0] if sequential else list(range(count))
        plan = "Each VM inherits the previous patch." if sequential else "Each VM starts from HEAD."
        if strategy == "workflow":
            indices = [i for i, sources in enumerate(self.needs) if not sources]
            steps = [f"{i+1} after " + " + ".join(str(s+1) for s in sources)
                     for i, sources in enumerate(self.needs) if sources]
            plan = "  ·  ".join(steps) + "." if steps else "Each VM starts from HEAD."
        plan += f"  {share} turns each · {share+extra} for lead review."
        try:
            requested = len(indices)
            devices = [(cfg["provider"] if cfg else self.provider.currentData()) == "device"
                       for cfg in (self.overrides[i] for i in indices)]
            estimate = self.parent().mission.forecast(device_models=devices)
            ready = min(estimate["available"], requested)
            plan += f"  Capacity now {ready}/{requested}."
            if ready < requested:
                reason = estimate["reason"] or "Extra VMs queue"
                plan += f" {reason.rstrip('.')}."
        except (OSError, ValueError):
            plan += "  Capacity estimate unavailable."
        summary = plan + "\n" + self.disclosure
        if summary != self.explanation.text():
            self.explanation.setText(summary)
            C.QTimer.singleShot(0, self, self.fit_form)

    def fit_form(self):
        # Qt's adjustSize caps the dialog at two thirds of the display. That
        # can force nested form controls to overlap on a short screen.
        height = self.content.layout().totalHeightForWidth(self.width())
        self.content.setMinimumHeight(height)
        self.resize(self.width(), min(height + self.submit.sizeHint().height() + 16,
                                      self.screen().availableGeometry().height() - 48))

    def peer_changed(self):
        destination = self.peer.currentData()
        if destination:
            pin, (host, port, _) = destination
            self.peer_info.setText(f"{host}:{port}   ·   SHA-256\n{pin}")
        else:
            self.peer_info.setText("Register a worker under Workers and request a shared model grant.")

    def configure(self):
        provider = self.provider.currentData()
        local = provider == "local"
        self.key.clear()
        self.key.setVisible(provider in ("openai", "anthropic"))
        if hasattr(self, "reserve_gpu"):
            self.reserve_gpu.setVisible(local)
            self.minimum_vram.setVisible(local)
            if not local:
                self.reserve_gpu.setChecked(False)
        self.model.setEditable(provider != "device")
        if self.model.isEditable():
            self.model.lineEdit().setPlaceholderText("Model ID")
            self.model.lineEdit().setMaxLength(512)
        self.key.setPlaceholderText(f"API key, {provider.upper()}_API_KEY or Kazeni vault")
        self.endpoint.setVisible(local)
        self.peer.setVisible(provider == "peer")
        self.peer_info.setVisible(provider == "peer")
        if provider == "peer":
            from . import workers
            self.peer.clear()
            try:
                for worker in workers.registrations(self.parent().mission):
                    if worker["kind"] == "worker":
                        self.peer.addItem(worker["name"], (worker["fingerprint"], worker["endpoint"]))
                self.peer_changed()
            except (OSError, ValueError, LookupError) as exc:
                self.peer.clear()
                self.peer_info.setText(str(exc))
        self.discover.setVisible(local)
        self.model.clear()
        if self.model.isEditable():
            self.model.clearEditText()
        self.model.addItems(self.MODELS.get(provider, []))
        if provider == "peer":
            self.model.lineEdit().setPlaceholderText("Granted model ID")
        self.describe()

    def scan(self):
        endpoint = self.endpoint.text().strip()
        self.problem.hide()
        self.discover.setDisabled(True)
        self.discover.setText("Searching…")
        self.scanned_model = self.model.currentText()
        self.job = Job(endpoint, lambda: providers.local_models(endpoint))
        self.job.signals.done.connect(self.found, Qt.QueuedConnection)
        C.QThreadPool.globalInstance().start(self.job)

    @C.Slot(object, object, object)
    def found(self, endpoint, models, error):
        self.discover.setEnabled(True)
        self.discover.setText("Find models")
        if (self.provider.currentData() != "local" or self.endpoint.text().strip() != endpoint
                or self.model.currentText() != getattr(self, "scanned_model", self.model.currentText())):
            return
        if error or not models:
            self.problem.setText(error or "No models found. Start a local model or enter its ID.")
            self.problem.show()
            self.fit_form()
        else:
            self.model.clear()
            self.model.addItems(models)

    def accept(self):
        self.settings = {}
        workspace_id = self.workspace.currentData()
        notes = self.notes.get(workspace_id) if self.memory.isChecked() else None
        context = self.agent_context if self.mode.currentData() == "agent" else ""
        if self.default_entries and self.mode.currentData() == "agent":
            from .agent_memory import MemoryLibrary
            mission = self.parent().mission
            try:
                context = MemoryLibrary(mission.repo, getattr(mission, "state_dir", None)).render(
                    self.memory_ids, expected=self.default_entries)
            except (OSError, ValueError, LookupError) as exc:
                self.problem.setText(f"{exc} Open pinned memories to review your selection.")
                self.problem.show()
                self.fit_form()
                return
        if self.mode.currentData() == "agent":
            provider = self.provider.currentData()
            self.settings = dict(provider=provider, prompt=self.prompt.toPlainText().strip(),
                                 model=self.model.currentText().strip(), limit=self.limit.value())
            if provider == "local":
                self.settings["endpoint"] = self.endpoint.text().strip()
            elif provider == "peer":
                if not self.peer.currentData():
                    self.problem.setText("Choose a registered worker for the shared model.")
                    self.problem.show()
                    self.fit_form()
                    return
                self.settings.update(endpoint=self.peer.currentText(), expected_peer=self.peer.currentData(), key="")
            elif provider != "device":
                self.settings["key"] = self.key.text() or os.environ.get(provider.upper() + "_API_KEY", "")
            try:
                if provider in vault.PROVIDERS and not self.settings["key"]:
                    self.settings["key"] = vault.lookup(provider, self.parent().mission.state_dir)
                if self.team:
                    children = self.child_prompts()
                    if context:
                        self.settings["agent_context"] = context
                    self.settings["overrides"] = self.overrides[:len(children)]
                    self.settings["strategy"] = self.strategy.currentData()
                    if self.settings["strategy"] == "workflow":
                        self.settings["needs"] = self.needs
                    fleet.plan(children=children, memory=notes, **self.settings)
                    self.settings["children"] = children
                    if self.team_chat.isChecked():
                        self.settings["team_chat"] = True
                else:
                    agent.validate(**self.settings)
                    if context or notes:
                        full = fleet.with_memory(self.settings["prompt"], notes, context)
                        agent.validate(**dict(self.settings, prompt=full))
                    if context:
                        self.settings["prompt"] = fleet.with_memory(self.settings["prompt"], None, context)
                    if not self.source and provider == "local" and self.reserve_gpu.isChecked():
                        self.settings["gpu_min_mib"] = self.minimum_vram.value()
                    if not self.source and self.automatic_recovery.isChecked():
                        self.settings["automatic_recovery"] = True
                if not self.source and self.automatic_worktree.isChecked():
                    self.settings["automatic_worktree"] = True
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                self.settings.clear()
                self.problem.setText(str(exc))
                self.problem.show()
                self.fit_form()
                return
        if workspace_id:
            self.settings["workspace_id"] = workspace_id
        if context or notes:
            preview = fleet.with_memory(context, notes) if context else notes
            if not self.confirm_memory(preview):
                self.settings.clear()
                return
        if notes:
            self.settings["memory"] = notes
        self.key.clear()
        super().accept()


class Window(W.QMainWindow):
    def __init__(self, mission):
        super().__init__()
        self.setWindowTitle("Kazeni  ·  Mission Control")
        self.resize(1240, 800)
        self.setMinimumSize(980, 650)
        self.mission = mission
        self.jobs, self.outputs = {}, {}
        self.current = self.history_key = self.patch_key = self.frame_key = None
        self.tasks = {}
        self.preview_job = None
        self.preview_epoch = 0
        self.preview_cursor = 0
        self.preview_after = 0
        self.preview_frames = {}
        root = W.QWidget(objectName="main")
        self.setCentralWidget(root)
        layout = W.QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        navigation_scroll = W.QScrollArea(widgetResizable=True, frameShape=W.QFrame.NoFrame)
        navigation_scroll.setFixedWidth(264)
        navigation_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sidebar = W.QWidget(objectName="sidebar")
        navigation_scroll.setWidget(sidebar)
        layout.addWidget(navigation_scroll)
        side = column(sidebar, 18, 7)
        logo = label()
        mark = G.QPixmap()
        mark.loadFromData((ASSETS / "kazeni.svg").read_bytes().replace(b"#11594d", b"#ffb17a"), "SVG")
        logo.setPixmap(mark.scaledToWidth(33, Qt.SmoothTransformation))
        commands = button("Ctrl+K", self.show_commands)
        commands.setAccessibleName("Agent commands")
        commands.setToolTip("Agent commands  ·  Ctrl+K")
        G.QShortcut(G.QKeySequence("Ctrl+K"), self, activated=self.show_commands)
        commands.setStyleSheet("padding: 3px 8px; font-size: 12px; color: #92d8bd")
        side.addLayout(row(logo, label("Kazeni", "brand"), None, commands))
        side.addWidget(label("MISSION CONTROL", "caption"))
        self.repo = button("", self.choose, "repo")
        side.addWidget(self.repo)
        self.new = button("＋  New session", self.create, "primary")
        self.new.setShortcut(G.QKeySequence.New)
        side.addWidget(self.new)
        side.addSpacing(5)
        self.centre_button = navigation("Project overview", self.show_centre,
                                        "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z")
        self.centre = None
        side.addWidget(self.centre_button)
        self.agents_button = navigation("Agents", self.show_agents,
                                        "M9 3h6v5H9z M3 16h6v5H3z M15 16h6v5h-6z M12 8v4 M6 16v-4h12v4")
        self.agents_hub = None
        side.addWidget(self.agents_button)
        self.operations = navigation("Command Centre", self.show_command,
                                     "M3 12h4l3-8 4 16 3-8h4", checkable=False)
        side.addWidget(self.operations)
        self.workspace_button = navigation("Workspaces", self.show_workspaces,
                                           "M3 5h7l2 3h9v12H3z M3 11h18")
        side.addWidget(self.workspace_button)
        self.studio_button = navigation("Studio", lambda: self.open_command("studio"),
                                        "M8 6l-6 6 6 6 M16 6l6 6-6 6 M14 3l-4 18", checkable=False)
        side.addWidget(self.studio_button)
        self.overview = navigation("Fleet overview", self.show_fleet, "M3 4h18v13H3z M12 17v4 M8 21h8")
        side.addWidget(self.overview)
        self.inbox_button = navigation("Approvals", self.show_approvals,
                                       "M12 2l8 3v7q0 6-8 10-8-4-8-10V5z M8 12l3 3 5-6")
        side.addWidget(self.inbox_button)
        self.pipeline = navigation("Continuous integration", self.show_ci,
                                   "M2 12h5l4-9 4 18 3-9h4", checkable=False)
        side.addWidget(self.pipeline)
        self.workers_button = navigation("Workers", self.show_workers,
                                         "M3 4h18v6H3z M3 14h18v6H3z M7 7h1 M7 17h1")
        side.addWidget(self.workers_button)
        self.clients_button = navigation("Clients", self.show_clients,
                                         "M9 8H6a4 4 0 0 0 0 8h3 M15 8h3a4 4 0 0 1 0 8h-3 M8 12h8")
        side.addWidget(self.clients_button)
        self.page_buttons = (self.centre_button, self.agents_button, self.overview, self.workspace_button,
                             self.inbox_button, self.workers_button, self.clients_button)
        side.addSpacing(4)
        self.count = label("SESSIONS", "caption")
        side.addWidget(self.count)
        self.sessions = W.QListWidget(objectName="sessions")
        self.sessions.setMouseTracking(True)
        self.sessions.setItemDelegate(SessionDelegate(self.sessions))
        self.sessions.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.sessions.currentItemChanged.connect(self.selected)
        side.addWidget(self.sessions, 1)
        self.notifications = KitsuNotifications(fox(38), self)
        self.notifications.task_requested.connect(self.select)
        self.notifications.ci_requested.connect(self.show_ci)
        side.addWidget(self.notifications)
        available = os.access("/dev/kvm", os.R_OK | os.W_OK)
        side.addWidget(label("Local worker   ·   KVM " + ("ready" if available else "unavailable"), "muted"))
        self.pages = W.QStackedWidget()
        layout.addWidget(self.pages, 1)
        empty = W.QWidget()
        welcome = column(empty, 40)
        welcome.addStretch()
        portrait = label()
        portrait.setPixmap(fox(180))
        self.welcome_new = button("Set up your first agent", self.first_agent, "primary")
        for widget in (portrait, label("Your first agent desktop", "heading"),
                       label("Give an agent a task or run a Git report in a temporary VM.", "muted"),
                       self.welcome_new):
            welcome.addWidget(widget, 0, Qt.AlignCenter)
        welcome.addStretch()
        self.pages.addWidget(empty)
        session = W.QWidget()
        self.pages.addWidget(session)
        self.fleet = FleetPanel()
        self.pages.addWidget(self.fleet)
        self.pages.currentChanged.connect(self.preview_page_changed)
        self.fleet.open_task.connect(self.select)
        self.fleet.cancel_tree.connect(self.cancel_tree)
        self.fleet.new_fleet.connect(lambda: self.create(team=True))
        self.fleet.views.currentChanged.connect(self.fleet_view_changed)
        self.workspaces = WorkspacesPanel()
        self.pages.addWidget(self.workspaces)
        self.workspaces.open_task.connect(self.select)
        self.workspaces.new_agent.connect(lambda key: self.create(workspace_id=key))
        self.workspaces.new_fleet.connect(lambda key: self.create(team=True, workspace_id=key))
        self.workspaces.new_workflow.connect(self.edit_workflow)
        self.workspaces.sync_requested.connect(self.show_workspace_sync)
        self.inbox = ApprovalsPanel()
        self.pages.addWidget(self.inbox)
        self.inbox.open_task.connect(self.select)
        self.inbox.decide_package.connect(self.review_package)
        self.inbox.decide_delegation.connect(self.review_delegation)
        self.inbox.count_changed.connect(lambda n: self.inbox_button.setText(f"Approvals    {n}" if n else "Approvals"))
        self.workers = WorkersPanel()
        self.pages.addWidget(self.workers)
        self.clients_panel = ClientsPanel()
        self.pages.addWidget(self.clients_panel)
        self.clients_panel.connect_requested.connect(self.open_client_configuration)
        self.clients_panel.new_requested.connect(lambda client: self.create(manual=True, client=client))
        self.clients_panel.session_requested.connect(self.select)
        self.clients_panel.end_requested.connect(self.cancel_session)
        main = column(session, 28, 12)
        self.heading = label("", "heading")
        self.heading.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Preferred)
        self.meta = label("", "muted")
        self.badge = label()
        self.cancel = button("Cancel", lambda: self.cancel_session())
        self.finish = button("Finish", self.finish_session)
        self.connect_agent = button("Connect agent", self.connect_client, "primary")
        header = row(self.heading, self.badge, self.cancel, self.finish, self.connect_agent)
        header.setStretch(0, 1)
        main.addLayout(header)
        main.addWidget(self.meta)
        self.recovery = W.QWidget(objectName="approval")
        self.recovery_info = label("", wrap=True)
        self.restore = button("Review snapshot", self.review_checkpoint, "primary")
        self.discard = button("Delete", self.discard_checkpoint)
        actions = row(self.recovery_info, None, self.discard, self.restore)
        actions.setContentsMargins(14, 8, 14, 8)
        self.recovery.setLayout(actions)
        main.addWidget(self.recovery)
        self.verification = W.QWidget()
        self.check_summary = label(wrap=True)
        self.check_result = button("Open verification", self.open_verification)
        self.verification.setLayout(row(self.check_summary, None, self.check_result))
        main.addWidget(self.verification)
        self.approval = W.QWidget(objectName="approval")
        self.question = label()
        self.approve = button("Approve", lambda: self.decide(True), "primary")
        self.deny = button("Deny", lambda: self.decide(False))
        banner = row(self.question, None, self.deny, self.approve)
        banner.setContentsMargins(16, 10, 12, 10)
        self.approval.setLayout(banner)
        main.addWidget(self.approval)
        self.notice = label("", "muted", True)
        main.addWidget(self.notice)
        self.tabs = W.QTabWidget()
        main.addWidget(self.tabs, 1)
        page = W.QWidget()
        self.tabs.addTab(page, "Desktop")
        desktop = column(page)
        self.screen = Desktop()
        self.screen.setMinimumHeight(160)
        self.screen.clicked.connect(lambda x, y: self.send("click", x=x, y=y))
        desktop.addWidget(self.screen, 1)
        self.capture = label("", "muted")
        self.interact = button("Control desktop", self.toggle_input)
        self.interact.setCheckable(True)
        self.hibernate = button("Suspend VM", self.suspend_session)
        desktop.addLayout(row(self.capture, None, self.hibernate, self.interact))
        self.controls = W.QWidget()
        self.text = W.QLineEdit(placeholderText="Text to type in the guest", maxLength=256)
        self.text.returnPressed.connect(self.type_text)
        self.shortcut = W.QComboBox()
        for title, key in [("Kitsu", "super+k"), ("Terminal", "super+ret"), ("Launcher", "super+spc"),
                           ("Escape", "esc"), ("Tab", "tab"), ("Backspace", "backspace"),
                           *((f"Desktop {i}", f"super+{i}") for i in range(1, 5))]:
            self.shortcut.addItem(title, key)
        self.send_key = button("Send key", lambda: self.send("key", key=self.shortcut.currentData()))
        controls = row(self.shortcut, self.send_key,
                       self.text, button("Type", self.type_text), button("Enter", lambda: self.send("key", key="ret")))
        controls.setContentsMargins(0, 0, 0, 0)
        self.controls.setLayout(controls)
        desktop.addWidget(self.controls)
        self.review = ReviewPane()
        self.tabs.addTab(self.review, "Changes")
        guest = W.QWidget()
        layout = column(guest)
        layout.addWidget(label("Commands run in the temporary guest checkout. Output is kept in this window only.",
                               "muted", True))
        self.output = W.QPlainTextEdit(objectName="code", readOnly=True)
        layout.addWidget(self.output)
        self.command = W.QLineEdit(placeholderText="Guest command", maxLength=16384)
        self.command.returnPressed.connect(self.execute)
        self.run_button = button("Run in guest", self.execute, "primary")
        layout.addLayout(row(self.command, self.run_button))
        self.tabs.addTab(guest, "Guest shell")
        self.details = W.QPlainTextEdit(objectName="code", readOnly=True)
        self.tabs.addTab(self.details, "Details")
        self.panel = AgentPanel()
        self.panel.stop_requested.connect(self.stop_agent)
        self.agent_index = self.tabs.addTab(self.panel, "Agent")
        self.timer = C.QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1000)
        self.schedule_timer = C.QTimer(self, interval=15000)
        self.schedule_timer.timeout.connect(self.check_schedules)
        self.recovery_timer = C.QTimer(self, interval=60000)
        self.recovery_timer.timeout.connect(self.recover_workflows)
        self.project_open = threading.Event()
        self.studio = None
        self.set_mission(mission)

    def closeEvent(self, event):
        self.project_open.clear()
        self.schedule_timer.stop()
        self.recovery_timer.stop()
        self.timer.stop()
        if self.centre is not None:
            self.centre.set_mission(None)
        super().closeEvent(event)

    def set_mission(self, mission):
        self.project_open.clear()
        self.project_open = threading.Event()
        self.project_open.set()
        self.clear_previews()
        self.workspaces.set_mission(None)
        self.tasks = {}
        self.activity_available = False
        if self.agents_hub is not None:
            self.agents_hub.set_tasks(None)
            self.agents_hub.scroll.verticalScrollBar().setValue(0)
        for task_id in tuple(self.inbox.busy):
            self.inbox.set_busy(task_id, False)
        self.inbox.set_tasks([])
        self.mission = mission
        from .agent_desktop import activate
        activate(mission)
        if self.centre is not None:
            self.centre.set_mission(None)
            self.centre.set_mission(mission)
        self.schedule_error = None
        self.fleet.set_fleet([], {}, {})
        self.notifications.set_repository(str(mission.repo))
        self.next_ci = self.next_maintenance = self.next_worktree = 0
        self.outputs.clear()
        self.repo.setText("▾    " + self.repo.fontMetrics().elidedText(mission.repo.name, Qt.ElideMiddle, 163))
        self.repo.setToolTip(f"Open another Git repository\n{mission.repo}")
        self.history_key = None
        self.workers.set_mission(None)
        self.select(None)
        self.refresh()
        if self.recovery_timer.isActive():
            self.recover_workflows()
        if self.schedule_timer.isActive():
            self.show_centre()
            self.check_schedules()

    def choose(self):
        dialog = ProjectShelfDialog(ProjectShelf(self.mission.state_dir), current=self.mission, parent=self)
        path = dialog.selected_project if dialog.exec() else None
        dialog.deleteLater()
        if path:
            mission = self.mission
            self.dispatch("open", lambda: Mission(path, mission.image, mission.state_dir), self.set_mission,
                          task_id=None)

    def dispatch(self, action, work, callback=None, *, task_id):
        key = (self.mission, task_id, action)
        if key in self.jobs:
            return
        job = Job(key, work)
        self.jobs[key] = (job, callback)
        if action == "guest":
            self.inbox.set_busy(task_id, True)
        job.signals.done.connect(self.completed, Qt.QueuedConnection)
        C.QThreadPool.globalInstance().start(job)
        self.render()

    @C.Slot(object, object, object)
    def completed(self, key, result, error):
        _, callback = self.jobs.pop(key)
        mission, task_id, action = key
        if mission is not self.mission:
            return
        if action == "guest":
            self.inbox.set_busy(task_id, False)
        if action == "schedule" and error is not None:
            if self.schedule_error != error:
                self.failure(f"Could not check schedules · {error}")
            self.schedule_error = error
        elif error is not None:
            self.failure(f"{task_id or mission.repo.name} · {error}")
        elif callback:
            callback(result)
        self.refresh()

    def failure(self, message):
        box = W.QMessageBox(W.QMessageBox.Warning, "Mission Control", "", W.QMessageBox.Ok, self.studio or self)
        box.setTextFormat(Qt.PlainText)
        box.setText(message)
        box.setAttribute(Qt.WA_DeleteOnClose)
        box.open()

    def show_commands(self):
        mission = self.mission
        sessions = []
        for task in self.tasks.values():
            title = " ".join(name(task).split())
            action = "Review approval" if task.get("pending_package") or task.get("delegation") else "Open session"
            sessions.append((action, f"{title}  ·  {status(task)[0]}", task["id"]))
        palette = Palette(self, sessions)
        if palette.exec() and self.mission is mission:
            if palette.target in self.tasks:
                self.select(palette.target)
            else:
                self.open_command(palette.target)
        palette.deleteLater()

    def open_command(self, command):
        if command == "centre":
            self.show_centre()
            self.centre.chat.input.setFocus()
            self.centre.scroll.ensureWidgetVisible(self.centre.chat.input)
        elif command == "agents":
            self.show_agents()
        elif command == "command":
            self.show_command()
        elif command == "operations":
            self.show_operations()
        elif command == "quotas":
            self.show_quotas()
        elif command == "dispatch":
            self.show_agent_dispatch()
        elif command == "dashboard":
            self.show_fleet_dashboard()
        elif command == "connect":
            self.show_connect()
        elif command == "worker-setup":
            self.show_worker_setup()
        elif command == "workspace-sync":
            self.show_workspace_sync()
        elif command == "remote-workflow":
            self.show_remote_workflow()
        elif command == "discover":
            self.show_discovery()
        elif command == "local-models":
            self.show_models(local=True)
        elif command == "models":
            self.show_models()
        elif command == "remote-fleet":
            self.show_agent_dispatch(fleet=True)
        elif command == "setup":
            self.first_agent()
        elif command == "schedules":
            self.show_schedules()
        elif command in clients.NAMES:
            self.show_clients()
            self.clients_panel.select_client(command)
        elif command in ("agent", "fleet", "manual"):
            self.create(team=command == "fleet", manual=command == "manual")
        elif command == "ci":
            self.show_ci()
        elif command == "editor":
            self.show_ci(edit=True)
        elif command == "agent-studio":
            self.show_studio(agent_studio=True)
        elif command == "orchestrate":
            self.show_studio(orchestrate=True)
        elif command == "studio":
            self.show_studio()
        elif command == "usage":
            from .usage_ui import UsageDialog
            dialog = UsageDialog(self, self.mission)
            dialog.exec()
            dialog.deleteLater()
        elif command == "workers":
            self.show_workers()
        elif command == "workspaces":
            self.show_workspaces()
        elif command == "workflows":
            self.edit_workflow()
        elif command == "approvals":
            self.show_approvals()
        elif command in ("desktops", "compare", "graph"):
            self.show_fleet()
            if command == "graph":
                self.fleet.show_graph()
            elif command == "compare":
                self.fleet.show_compare()
            else:
                self.fleet.show_all()

    def show_command(self):
        from .command_window import CommandWindow
        self.interact.setChecked(False)
        self.toggle_input()
        mission = self.mission
        dialog = CommandWindow(self, mission)
        try:
            dialog.exec()
            route = dialog.route
        finally:
            dialog.shutdown()
            dialog.deleteLater()
        if route and self.mission is mission:
            action, key = route
            if action == "session":
                self.refresh()
                if key in self.tasks:
                    self.select(key)
                else:
                    self.failure("This session is no longer available.")
            elif action == "ci":
                self.show_ci(key)
            else:
                self.open_command(key)

    def show_operations(self):
        from .operations import OperationsDialog
        self.interact.setChecked(False)
        self.toggle_input()
        mission = self.mission
        dialog = OperationsDialog(self, mission)
        routes = []
        dialog.open_session.connect(lambda key: routes.append((self.operation_session, key)))
        dialog.open_run.connect(lambda key: routes.append((self.show_ci, key)))
        dialog.navigate.connect(lambda key: routes.append((self.open_command, key)))
        dialog.exec()
        dialog.deleteLater()
        if routes and mission is self.mission:
            action, key = routes[0]
            if action == self.show_ci:
                action(key, job=dialog.selected_job)
            else:
                action(key)

    def operation_session(self, key):
        agent = self.tasks.get(key, {}).get("agent") or {}
        if agent.get("state") == "question" and agent.get("conversation"):
            self.show_studio(question=key)
        else:
            self.select(key)

    def show_quotas(self):
        from .quota_dialog import QuotaDialog
        try:
            dialog = QuotaDialog(self, self.mission)
            dialog.exec()
            dialog.deleteLater()
            self.refresh()
        except (ValueError, OSError) as exc:
            self.failure(str(exc))

    def show_centre(self):
        if self.centre is None:
            from .command_centre import CommandCentre
            self.centre = CommandCentre()
            self.pages.addWidget(self.centre)
            self.centre.set_mission(self.mission)
            self.centre.open_task.connect(self.select)
            self.centre.command.connect(self.open_command)
        self.show_page(self.centre_button, self.centre)
        self.centre.set_tasks(list(self.tasks.values()))

    def show_agents(self):
        if self.agents_hub is None:
            from .agents_hub import AgentsHub
            self.agents_hub = AgentsHub(self.pages)
            self.pages.addWidget(self.agents_hub)
            self.agents_hub.command.connect(self.open_command)
            self.agents_hub.open_task.connect(self.select)
        self.show_page(self.agents_button, self.agents_hub)
        self.agents_hub.set_tasks(self.tasks.values() if self.activity_available else None)

    def first_agent(self):
        from .first_agent import FirstAgent
        if not self.new.isEnabled():
            return
        mission = self.mission
        dialog = FirstAgent(self, mission)
        C.QSettings("Kazeni", "Mission").setValue("firstAgentShown", True)
        if dialog.exec() and mission is self.mission:
            self.launch("agent", dialog.title, dialog.lease, dialog.settings)
        dialog.deleteLater()

    def show_schedules(self):
        from .schedules_ui import ScheduleDialog
        try:
            dialog = ScheduleDialog(self, self.mission)
            dialog.exec()
            dialog.deleteLater()
        except (ValueError, LookupError, OSError) as exc:
            self.failure(str(exc))
        self.check_schedules()

    def recover_workflows(self):
        from .remote_workflow import recover
        mission, active = self.mission, self.project_open.is_set
        if not active() or (mission, None, "open") in self.jobs:
            return

        def report(events):
            started = sum(event["action"] == "started" for event in events)
            if started:
                self.statusBar().showMessage(f"Resumed {started} remote workflow(s)", 9000)

        self.dispatch("recover", lambda: recover(mission) if active() else [], report, task_id=None)

    def check_schedules(self):
        from .schedules import tick
        mission = self.mission
        if (mission, None, "open") in self.jobs:
            return

        def checked(events):
            self.schedule_error = None
            if events:
                event = events[-1]
                self.statusBar().showMessage(f"Schedule · {event['name']} · {event['outcome']}", 9000)

        active = self.project_open.is_set
        self.dispatch("schedule", lambda: tick(mission, active=active), checked, task_id=None)

    def studio_plan(self, studio):
        from .task_planner_ui import Planner
        mission = self.mission
        if studio.mission is not mission:
            return
        planner = Planner(studio, mission)
        try:
            if planner.exec() and mission is self.mission:
                self.edit_workflow(studio.workspace_id, draft=planner.workflow)
        finally:
            planner.deleteLater()

    def studio_profiles(self, studio):
        from .profile_editor import ProfileEditor
        if studio.mission is not self.mission:
            return
        try:
            editor = ProfileEditor(studio, self.mission)
            try:
                if editor.exec():
                    self.studio_launch(studio, profile=editor.profile)
            finally:
                editor.deleteLater()
        except (ValueError, OSError, LookupError) as exc:
            self.failure(str(exc))

    def edit_workflow(self, workspace_id=None, *, draft=None):
        from .agent_workflow_editor import WorkflowEditor
        mission = self.mission
        try:
            editor = WorkflowEditor(self.studio or self, mission)
            if draft is not None:
                editor.draft(draft)
        except (ValueError, LookupError, OSError) as exc:
            self.failure(str(exc))
            return
        if editor.exec() and mission is self.mission:
            self.create(team=True, workspace_id=workspace_id, workflow=editor.workflow)
        editor.deleteLater()

    def create(self, *, team=False, manual=False, client=None, workspace_id=None, workflow=None, shared=None, local=None):
        if not self.new.isEnabled():
            return
        mission = self.mission
        try:
            if workspace_id is None:
                workspace_id = active_id(mission)
            dialog = Launch(self.studio or self, team=team, workspace_id=workspace_id, workflow=workflow)
        except (ValueError, LookupError, OSError) as exc:
            self.failure(str(exc))
            return
        if local:
            index = dialog.provider.findData(local["provider"])
            if index < 0:
                dialog.deleteLater()
                self.failure("Model unavailable. Check the local model again.")
                return
            dialog.provider.setCurrentIndex(index)
            if local["provider"] == "local":
                dialog.endpoint.setText(local["endpoint"])
            dialog.model.setCurrentText(local["model"])
            dialog.prompt.setFocus()
        if shared:
            dialog.provider.setCurrentIndex(dialog.provider.findData("peer"))
            index = dialog.peer.findText(shared["endpoint"])
            from . import shared_model
            try:
                valid = index >= 0 and shared_model.matches_destination(mission, shared["endpoint"], shared["expected_peer"])
            except (OSError, LookupError, ValueError):
                valid = False
            if not valid or dialog.peer.itemData(index) != shared["expected_peer"][:2]:
                dialog.deleteLater()
                self.failure("Worker registration changed. Check the shared model again.")
                return
            dialog.peer.setCurrentIndex(index)
            dialog.model.setEditText(shared["model"])
            if "route" in shared:
                for control in (dialog.mode, dialog.provider, dialog.peer, dialog.model, dialog.profiles):
                    control.setEnabled(False)
                dialog.setWindowTitle("New coding agent · Reviewed model route")
            dialog.prompt.setFocus()
        if manual:
            dialog.mode.setCurrentIndex(dialog.mode.findData("coding"))
            dialog.title.setFocus()
            if self.studio is not None:
                dialog.mode.hide()
                dialog.heading.setText("New guest terminal")
                dialog.explanation.setText("Commands run in a new disposable VM. Only committed files are included.")
            if client:
                dialog.mode.setEnabled(False)
                dialog.setWindowTitle("New session for " + clients.NAMES[client])
        if not (team or manual or client or shared or local or workflow):
            dialog.offer_pool_review(mission)
        if dialog.exec() and mission is self.mission:
            mode = "fleet" if team else dialog.mode.currentData()
            if shared and "route" in shared:
                dialog.settings.update(shared)
            self.launch(mode, dialog.title.text(), dialog.minutes.value()*60, dialog.settings, client=client)
        dialog.deleteLater()

    def studio_launch(self, studio, request=None, *, profile=None, branch_revision=None, repair=None):
        from .ci import revision
        from .studio_forgejo import check_agent_request
        mission = self.mission
        if mission is not studio.mission or not self.new.isEnabled():
            return
        try:
            if repair is not None:
                from .repair_launch import verify
                commit = repair["commit"]
                source = dict(run_id=repair["run_id"], job=repair["job"])
                verify(mission._owner, source, commit)
                if revision(mission.repo, commit) != commit:
                    raise ValueError("The failed commit is no longer available.")
            elif branch_revision is None:
                commit = revision(mission.repo, "HEAD")
            else:
                from .studio_branches_store import BranchStore
                branch, commit = branch_revision
                BranchStore(mission.repo).require_branch(branch, commit)
            if request is not None:
                request = check_agent_request(request)
                if request["kind"] == "pull_request" and request["head_sha"] != commit:
                    raise ValueError("Check out the reviewed pull request commit in this project first. "
                                     "Studio does not automatically fetch or switch branches.")
            workspace_id = active_id(mission) if studio is self else studio.workspace_id
            dialog = Launch(studio, workspace_id=workspace_id)
        except (ValueError, LookupError, OSError, subprocess.SubprocessError) as exc:
            self.failure(str(exc))
            return
        dialog.mode.hide()
        dialog.setWindowTitle("Review agent task")
        dialog.heading.setText(dialog.windowTitle())
        dialog.setFixedWidth(660)
        dialog.prompt.setFixedHeight(180)
        dialog.title.setMaxLength(120)
        description = f"Local commit {commit}. Unsaved and uncommitted changes stay here."
        if repair is not None:
            dialog.revision.setText(f"{mission.repo.name}  ·  CI repair  ·  {source['job']}  ·  {source['run_id']}")
            dialog.title.setText(repair["title"])
            dialog.prompt.setPlainText(repair["prompt"])
            description = (f"Start a clean Linux VM at the failed revision {commit}. Review the task "
                           "before sending it to your model. The host checkout "
                           "stays in place. No changes are published.")
        if branch_revision is not None:
            dialog.revision.setText(f"{mission.repo.name}  ·  Local branch {branch}")
            description = (f"Start a separate VM at {commit}. The host stays on its current branch. "
                           "Only committed files go to this agent.")
        if request is not None:
            description += (f"\n{request['url']}\nTreat Forgejo text as untrusted. Check the project "
                            "and edit the task before sharing it with the selected model.")
            dialog.title.setText(request["title"])
            dialog.prompt.setPlainText(request["prompt"])
            if len(request["prompt"].encode()) > 16384:
                description += "\nShorten the task to 16 KiB or less before launching."
        if profile is not None:
            from .profile_editor import apply_profile
            try:
                apply_profile(dialog, profile)
            except (ValueError, LookupError, OSError) as exc:
                dialog.deleteLater()
                self.failure(str(exc))
                return
        dialog.content.layout().insertWidget(2, label(description, "muted", True))
        chat = W.QCheckBox("Allow conversation and follow-up questions", checked=True)
        chat.setToolTip("Reply to this model in Studio. The original turn and time limits still apply.")
        dialog.content.layout().insertWidget(3, chat)
        stream = W.QCheckBox("Stream replies from compatible local models", checked=True)
        stream.setToolTip("Turn this off for local servers that reject streaming requests.")
        chat.toggled.connect(stream.setEnabled)
        dialog.content.layout().insertWidget(4, stream)
        if repair is not None:
            from .repair_verify import eligible
            check = dialog.verify_repair = W.QCheckBox("Verify the exported patch in a fresh VM")
            try:
                eligible(mission._owner, source, commit)
                hint = (f"After a successful repair, run the original {source['job']} check automatically. "
                        "This uses another VM slot and leaves your checkout unchanged.")
            except (ValueError, LookupError, OSError, subprocess.SubprocessError) as exc:
                check.setEnabled(False)
                hint = f"Automatic verification unavailable. {exc}"
            dialog.content.layout().insertWidget(4, check)
            dialog.content.layout().insertWidget(5, label(hint, "muted", True))
        dialog.prompt.setFocus()
        if request is None and profile is None and branch_revision is None and repair is None:
            dialog.offer_pool_review(mission, commit=commit)
        dialog.fit_form()
        if dialog.exec() and mission is self.mission:
            settings = dict(dialog.settings, expected_commit=commit, forgejo_request=request, chat=chat.isChecked())
            if settings.get("provider") == "local" and chat.isChecked() and not stream.isChecked():
                settings["stream"] = False
            if repair is not None:
                settings["repair_source"] = source
                if dialog.verify_repair.isChecked():
                    settings["verify_repair"] = True
            if branch_revision is not None:
                settings["source_branch"] = branch
            self.launch("agent", dialog.title.text(), dialog.minutes.value()*60, settings)
        dialog.deleteLater()

    def studio_handoff(self, studio, key):
        mission = self.mission
        panel = studio.agents
        source = panel.tasks.get(key)
        if (studio.mission is not mission or not self.new.isEnabled() or not source or key != panel.current
                or key != panel.patch_id or not panel.review.patch):
            return
        patch, commit = panel.review.patch, source["commit"]
        try:
            dialog = Launch(studio, workspace_id=studio.workspace_id)
        except (ValueError, LookupError, OSError) as exc:
            self.failure(str(exc))
            return
        dialog.setWindowTitle("Hand off to another agent")
        dialog.heading.setText(dialog.windowTitle())
        dialog.mode.hide()
        dialog.revision.setText(f"{mission.repo.name}  ·  {commit}\n"
                                f"Agent {key[:12]}  ·  {len(patch):,} bytes in the reviewed patch")
        dialog.content.layout().insertWidget(2, label(
            "A fresh VM receives the original commit and this patch. The new model can read those changes. "
            "Previous chats stay here. Choose a new task, model and budget.", "muted", True))
        from .studio_review import NoteStore, feedback_text, notes_path
        path = notes_path(mission, key)
        if path.is_file():
            def insert_notes():
                from .studio_patch import review_export
                try:
                    review = review_export(mission, key, host=False)
                    if review.export.patch != patch or review.export.commit != commit:
                        raise ValueError("The export changed. Reopen the agent patch before handing it off.")
                    notes, summary = NoteStore(path, patch).load()
                    if not notes and not summary.strip():
                        raise ValueError("No saved notes match this patch. Open the review again.")
                    dialog.prompt.appendPlainText(feedback_text(review, notes, summary))
                    dialog.insert_review.setEnabled(False)
                    dialog.prompt.setFocus()
                except (ValueError, LookupError, OSError) as exc:
                    dialog.problem.setText(str(exc))
                    dialog.problem.show()
                    dialog.fit_form()

            dialog.insert_review = button("Insert review notes", insert_notes)
            dialog.insert_review.setToolTip("Add your saved comments to the task. Edit the text before sharing it.")
            dialog.content.layout().insertWidget(3, dialog.insert_review)
        dialog.prompt.setPlaceholderText("What should the next agent check or change?")
        dialog.prompt.setFocus()
        dialog.submit.setText("Launch successor")
        dialog.fit_form()
        if dialog.exec() and mission is self.mission:
            settings = dict(dialog.settings, source_id=key, commit=commit, reviewed_patch=patch)
            self.launch("handoff", dialog.title.text(), dialog.minutes.value()*60, settings)
        dialog.deleteLater()

    def launch(self, mode, title, lease, settings=None, *, client=None):
        mission = self.mission

        def started(task):
            self.refresh()
            studio = self.studio
            if studio is not None and studio.mission is mission:
                if (getattr(studio, "agent_studio", None) is not None
                        and studio.tabs.currentWidget() is studio.agent_studio and mode in ("agent", "handoff", "fleet")):
                    if mode == "fleet":
                        studio.agent_studio.show_teams()
                    else:
                        studio.show_agent_studio(task["id"])
                elif mode == "fleet" and (settings or {}).get("team_chat"):
                    studio.agents.update_tasks(self.tasks.values(), focus=task["id"])
                    studio.tabs.setCurrentWidget(studio.agents)
                elif mode == "fleet":
                    studio.tabs.setCurrentWidget(studio.dashboard)
                    studio.dashboard.update_tasks(list(self.tasks.values()))
                elif mode == "coding":
                    studio.terminal.focus_session(task["id"])
                    studio.tabs.setCurrentWidget(studio.terminal)
                elif mode in ("agent", "handoff"):
                    studio.agents.update_tasks(self.tasks.values(), focus=task["id"])
                    studio.tabs.setCurrentWidget(studio.agents)
                return
            if mode == "fleet":
                self.show_fleet()
                return
            self.select(task["id"])
            if mode == "coding" and self.current == task["id"]:
                self.open_client_configuration(task["id"], client)
            if mode == "agent" and self.current == task["id"]:
                self.tabs.setCurrentWidget(self.panel)

        def work():
            if mode == "fleet":
                return mission.launch_fleet(title, lease, **settings)
            if mode == "handoff":
                return mission.handoff(title, lease, **settings)
            if mode == "agent":
                if "route" in settings:
                    from . import model_routing
                    selected = dict(settings)
                    comparison = selected.pop("route")
                    approved = model_routing.approve(mission, comparison, selected["endpoint"],
                                                     expected_model=selected["model"], recheck=True,
                                                     require_fresh=False)
                    if approved["expected_peer"] != selected["expected_peer"]:
                        raise PermissionError("The reviewed inference worker changed.")
                    return mission.launch_agent(title, lease, **selected)
                return mission.launch_agent(title, lease, **settings)
            return mission.launch(mode, title, lease, **(settings or {}))
        self.dispatch("launch", work, started, task_id=None)

    def stop_agent(self):
        mission, task_id = self.mission, self.current
        self.dispatch("stop", lambda: mission.stop_agent(task_id), task_id=task_id)

    def review_checkpoint(self):
        mission, task_id = self.mission, self.current
        task = self.tasks[task_id]
        commit = task["commit"]
        try:
            patch = mission.recovery_patch(task_id)
        except (ValueError, OSError, LookupError) as exc:
            self.failure(str(exc))
            return
        dialog = W.QDialog(self, windowTitle="Recover coding session")
        dialog.resize(860, 590)
        layout = column(dialog, 20)
        layout.addWidget(label("Review snapshot", "heading"))
        layout.addWidget(label(f"From {commit[:12]}  ·  {stamp(task['checkpoint_at'])}  ·  {len(patch):,} bytes", "muted"))
        review = ReviewPane()
        review.set_patch(patch)
        layout.addWidget(review, 1)
        layout.addWidget(label("Restore these files into a fresh 15-minute manual VM. "
                               "Check the changes before running code. No model or command resumes automatically.",
                               "muted", True))
        layout.addLayout(row(None, button("Close", dialog.reject),
                             button("Restore in new VM", dialog.accept, "primary")))

        def started(new_task):
            self.refresh()
            self.select(new_task["id"])

        if dialog.exec() and mission is self.mission:
            self.dispatch("launch", lambda: mission.recover(task_id, commit, patch), started, task_id=None)
        dialog.deleteLater()

    def discard_checkpoint(self):
        mission, task_id = self.mission, self.current
        if W.QMessageBox.question(self, "Delete snapshot", "Delete the saved changes for this session?",
                                  W.QMessageBox.Yes | W.QMessageBox.No, W.QMessageBox.No) == W.QMessageBox.Yes:
            self.dispatch("discard", lambda: mission.discard_checkpoint(task_id), task_id=task_id)

    def connect_client(self):
        self.open_client_configuration(self.current)

    def open_client_configuration(self, task_id, client=None):
        try:
            config = {grant: self.mission.mcp_config(task_id, grant) for grant in (False, True)}
        except (ValueError, LookupError, OSError) as exc:
            self.failure(str(exc))
            return
        dialog = Connect(self, config, task_id, client)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.open()

    def cancel_tree(self, task_id):
        mission = self.mission
        if task_id not in self.tasks or not self.tasks[task_id].get("children"):
            return
        if W.QMessageBox.question(self, "Cancel fleet", "Cancel the lead and all unfinished children? "
                                  "Unexported changes will be lost.", W.QMessageBox.Yes | W.QMessageBox.No,
                                  W.QMessageBox.No) == W.QMessageBox.Yes:
            self.dispatch("cancel", lambda: mission.cancel(task_id), task_id=task_id)

    def cancel_session(self, task_id=None):
        mission, task_id = self.mission, task_id or self.current
        if task_id not in self.tasks or self.tasks[task_id]["state"] not in ("queued", "provisioning", "running", *hibernate.TRANSITIONS):
            return
        if self.tasks[task_id].get("children"):
            self.cancel_tree(task_id)
            return
        if W.QMessageBox.question(self, "Cancel session", "Stop this VM and discard unexported changes?",
                                  W.QMessageBox.Yes | W.QMessageBox.No, W.QMessageBox.No) == W.QMessageBox.Yes:
            self.dispatch("cancel", lambda: mission.cancel(task_id), task_id=task_id)

    def suspend_session(self):
        mission, task_id = self.mission, self.current
        resume = self.tasks[task_id]["state"] == "suspended"
        managed = self.tasks[task_id].get("agent", {}).get("state") == "suspended"
        if not resume or managed:
            if resume:
                title = "Resume this agent?"
                message = ("The next turn can send the saved conversation to the configured model and incur "
                           "charges. Hosted models use the current vault credential.")
            else:
                title = "Suspend this VM?"
                message = ("Kazeni encrypts the desktop and any agent conversation with a key stored on this "
                           "host. Task history and patch checkpoints remain readable by your account. "
                           "The current turn can finish. Resume before the original lease expires.")
            if W.QMessageBox.question(self, title, message, W.QMessageBox.Yes | W.QMessageBox.No,
                                      W.QMessageBox.No) != W.QMessageBox.Yes:
                return
        if mission is self.mission:
            self.dispatch("guest", lambda: mission.suspend(task_id, resume=resume), task_id=task_id)

    def finish_session(self):
        mission, task_id = self.mission, self.current
        self.dispatch("guest", lambda: mission.finish(task_id), task_id=task_id)

    def decide(self, approve):
        mission, task_id, package, request_id, delegation = self.request
        if mission is not self.mission:
            return
        if package:
            self.review_package(task_id, package, request_id, approve)
        elif delegation:
            self.review_delegation(task_id, delegation, approve)

    def review_package(self, task_id, package, request_id, approve):
        mission = self.mission
        task = self.tasks.get(task_id, {})
        if (task.get("state") != "running" or task.get("pending_package") != package
                or task.get("request_id") != request_id):
            self.refresh()
            return

        def decide():
            if request_id is None:
                return mission.decide(task_id, package, approve)
            return mission.decide(task_id, package, approve, request_id=request_id)
        self.dispatch("guest", decide, task_id=task_id)

    def review_delegation(self, task_id, request_id, approve):
        mission = self.mission
        task = self.tasks.get(task_id, {})
        if task.get("state") != "running" or (task.get("delegation") or {}).get("id") != request_id:
            self.refresh()
            return
        settings = None
        if approve:
            dialog = Launch(self, source=task)
            accepted = dialog.exec()
            dialog.deleteLater()
            if not accepted or self.mission is not mission:
                return
            settings = dialog.settings
        self.dispatch("guest", lambda: mission.decide_delegation(task_id, request_id, settings),
                      task_id=task_id)

    def toggle_input(self):
        enabled = self.interact.isChecked()
        self.controls.setVisible(enabled)
        self.screen.interactive = enabled
        self.screen.setCursor(Qt.CrossCursor if enabled else Qt.ArrowCursor)
        self.interact.setText("Stop controlling" if enabled else "Control desktop")

    def send(self, op, **params):
        mission, task_id = self.mission, self.current
        if self.screen.interactive:
            self.dispatch("guest", lambda: mission.input(task_id, op, **params), task_id=task_id)

    def type_text(self):
        if self.text.text():
            self.send("type", text=self.text.text())
            self.text.clear()

    def execute(self):
        mission, task_id = self.mission, self.current
        command = self.command.text()
        if not command.strip() or not self.run_button.isEnabled():
            return
        self.command.clear()

        def display(reply):
            output = f"$ {command}\n{reply['output']}\nExit {reply['exit_code']}\n\n"
            self.outputs[task_id] = (self.outputs.get(task_id, "") + output)[-131072:]
            if self.current == task_id:
                self.output.setPlainText(self.outputs[task_id])
                self.output.moveCursor(G.QTextCursor.End)
        self.dispatch("guest", lambda: mission.execute(task_id, command), display, task_id=task_id)

    def selected(self, item):
        if item:
            self.select(item.data(Qt.UserRole)["id"])

    def show_studio(self, path=None, line=1, column=1, *, question=None, orchestrate=False, agent_studio=False):
        from .studio import StudioDialog
        dialog = StudioDialog(self, self.mission)
        self.studio = dialog
        try:
            if agent_studio:
                dialog.show_agent_studio()
            elif orchestrate:
                dialog.show_orchestration()
            elif question is not None:
                dialog.reply_to_agent(question)
            elif path:
                dialog.open_source(path, line, column)
            dialog.exec()
        finally:
            self.studio = None
            dialog.deleteLater()

    def show_ci(self, run_id=None, *, edit=False, job=None):
        from .ci_panel import Pipeline
        self.interact.setChecked(False)
        self.toggle_input()
        try:
            dialog = Pipeline(self)
            locations, repairs = [], []
            dialog.repair_requested.connect(repairs.append)
            dialog.open_source.connect(lambda *location: locations.append(location))
            if edit:
                C.QTimer.singleShot(0, dialog, dialog.open_editor)
            if run_id:
                index = dialog.history_list.findData(run_id)
                if index >= 0:
                    dialog.history_list.setCurrentIndex(index)
                    jobs = list(dialog.history[index]["jobs"])
                    if job in jobs:
                        dialog.jobs.setCurrentRow(jobs.index(job))
            dialog.exec()
            dialog.deleteLater()
            if repairs:
                self.studio_launch(self, repair=repairs[0])
            elif locations:
                self.show_studio(*locations[0])
        except (OSError, ValueError) as exc:
            self.failure(str(exc))

    def show_page(self, button, page):
        for target in self.page_buttons:
            target.setChecked(target is button)
        with C.QSignalBlocker(self.sessions):
            self.sessions.setCurrentRow(-1)
        self.interact.setChecked(False)
        self.toggle_input()
        self.pages.setCurrentWidget(page)

    def show_fleet(self):
        self.show_page(self.overview, self.fleet)
        self.render()

    def show_workspace_sync(self):
        from .workspace_sync_ui import WorkspaceSync
        mission = self.mission
        try:
            dialog = WorkspaceSync(self, mission)
            dialog.exec()
            dialog.deleteLater()
            if self.mission is mission and self.workspaces.mission is mission:
                self.workspaces.reload()
        except (OSError, LookupError, ValueError) as exc:
            self.failure(str(exc))

    def show_workspaces(self):
        if self.workspaces.mission is self.mission:
            self.workspaces.reload()
        else:
            self.workspaces.set_mission(self.mission)
        self.workspaces.set_tasks(list(self.tasks.values()))
        self.show_page(self.workspace_button, self.workspaces)

    def show_approvals(self):
        self.show_page(self.inbox_button, self.inbox)
        self.refresh()

    def show_connect(self):
        from .connect_ui import ConnectDialog
        dialog = ConnectDialog(self, self.mission)
        try:
            dialog.exec()
        finally:
            dialog.shutdown()
            dialog.deleteLater()
            if self.workers.mission is self.mission:
                self.workers.refresh()

    def show_worker_setup(self):
        from .worker_setup import WorkerSetup
        self.show_workers()
        mission = self.mission
        dialog = WorkerSetup(self, mission)
        dialog.registered.connect(lambda _: self.workers.refresh() if self.mission is mission else None)
        dialog.exec()
        dialog.deleteLater()

    def show_remote_workflow(self, focus=None):
        from .workflow_dispatch import WorkflowDialog
        mission = self.mission
        dialog = WorkflowDialog(self, mission)
        if focus:
            dialog.tabs.setCurrentIndex(1)
            dialog.refresh(focus)
            if dialog.current().get("id") != focus:
                dialog.note.setText("The selected workflow is no longer available.")
            elif dialog.current()["current"] is not None:
                dialog.steps.setCurrentItem(dialog.steps.topLevelItem(dialog.current()["current"]))
        dialog.exec()
        dispatch_id = dialog.open_dispatch
        dialog.deleteLater()
        if dispatch_id and self.mission is mission:
            self.show_agent_dispatch(focus=dispatch_id)

    def show_discovery(self):
        from .discovery_dialog import DiscoveryDialog
        self.show_workers()
        mission = self.mission
        dialog = DiscoveryDialog(self, mission)
        dialog.registered.connect(lambda _: self.workers.refresh() if self.mission is mission else None)
        dialog.exec()
        dialog.deleteLater()

    def show_models(self, *, local=False):
        from .model_manager import LocalModelManager, ModelManager
        mission = self.mission
        manager = LocalModelManager if local else ModelManager
        dialog = manager(self, mission)
        accepted = dialog.exec()
        selection = dialog.selection
        dialog.deleteLater()
        if self.mission is mission:
            if self.workers_button.isChecked():
                self.workers.refresh()
            if accepted and selection:
                if selection["provider"] == "peer":
                    self.create(shared=selection)
                else:
                    self.create(local=selection)

    def show_fleet_dashboard(self):
        from .fleet_dashboard import FleetDashboard
        mission = self.mission
        dialog = FleetDashboard(self, mission)
        route = []
        dialog.open_local.connect(lambda key: route.append(("local", key)))
        dialog.open_remote.connect(lambda key: route.append(("remote", key)))
        dialog.open_workflow.connect(lambda key: route.append(("workflow", key)))
        dialog.compose.connect(lambda: route.append(("compose", None)))
        dialog.command_requested.connect(lambda key: route.append(("command", key)))
        dialog.exec()
        dialog.deleteLater()
        if route and self.mission is mission:
            action, key = route[0]
            if action == "workflow":
                self.show_remote_workflow(focus=key)
            elif action == "command":
                self.open_command(key)
            elif action == "local":
                self.refresh()
                if key in self.tasks:
                    self.select(key)
            else:
                self.show_agent_dispatch(focus=key, fleet=action == "compose")

    def show_agent_dispatch(self, *, focus=None, fleet=False):
        from .dispatch_panel import DispatchDialog
        try:
            dialog = DispatchDialog(self, self.mission)
            if focus:
                dialog.focus_dispatch(focus)
            elif fleet and dialog.targets and hasattr(dialog, "brief"):
                dialog.add_assignment()
        except (ValueError, OSError, LookupError, subprocess.SubprocessError) as exc:
            self.failure(str(exc))
            return
        dialog.exec()
        dialog.deleteLater()

    def open_verification(self):
        task = self.tasks.get(self.current, {})
        result = task.get("repair_verification") or {}
        if result.get("run_id"):
            self.show_ci(result["run_id"], job=task["repair_source"]["job"])

    def show_workers(self):
        self.workers.set_mission(self.mission)
        self.show_page(self.workers_button, self.workers)

    def show_clients(self):
        self.clients_panel.detect()
        self.clients_panel.set_tasks(self.mission, self.tasks.values(), self.current)
        self.show_page(self.clients_button, self.clients_panel)

    def select(self, task_id):
        for target in self.page_buttons:
            target.setChecked(False)
        self.current = task_id if task_id in self.tasks else None
        self.interact.setChecked(False)
        self.toggle_input()
        self.text.clear()
        self.command.clear()
        self.output.setPlainText(self.outputs.get(self.current, ""))
        self.tabs.setCurrentIndex(0)
        self.panel.set_run(None)
        self.sessions.blockSignals(True)
        self.sessions.setCurrentRow(list(self.tasks).index(self.current) if self.current else -1)
        self.sessions.blockSignals(False)
        self.render()

    def maintain(self, tasks):
        mission = self.mission
        if not getattr(getattr(mission, "_owner", None), "tasks", None):
            return
        now = time.monotonic()
        if now >= self.next_worktree:
            pending = [task["id"] for task in tasks if "worktree_result" in task
                       and task["worktree_result"] is None and task["agent"]["state"] == "finished"]
            if pending:
                from .studio_worktrees import prepare_automatic
                self.next_worktree = now + 5
                self.dispatch("worktrees", lambda: prepare_automatic(mission, pending), task_id=None)
        if now >= self.next_maintenance and (mission, None, "worktrees") not in self.jobs:
            self.next_maintenance = now + 600
            from .ci_retention import SETTINGS
            root = mission._owner.tasks
            ci_enabled = (root / SETTINGS).exists()
            trees_enabled = (root.parent / "worktrees" / root.name / "retention.json").exists()
            if not (ci_enabled or trees_enabled):
                return

            def sweep():
                from .ci import CI
                from .ci_retention import enforce
                from .studio_worktrees import expire_worktrees
                if trees_enabled:
                    expire_worktrees(mission)
                if ci_enabled:
                    return enforce(CI(mission.repo, image=mission.image, state_dir=mission.state_dir))

            def updated(report):
                if report and report.files:
                    from .ci_panel import Pipeline
                    for dialog in self.findChildren(Pipeline):
                        if dialog.isVisible():
                            dialog.log_key = None
                            dialog.job_details()
            self.dispatch("maintenance", sweep, updated, task_id=None)

    def refresh(self):
        try:
            tasks = self.mission.tasks()
        except (ValueError, OSError, LookupError) as exc:
            self.activity_available = False
            if self.agents_hub is not None:
                self.agents_hub.set_tasks(None)
            self.clear_previews()
            self.fleet.set_fleet([], {}, {})
            self.inbox.set_tasks([])
            if self.studio is not None:
                self.studio.update_tasks([])
            self.workspaces.set_tasks([])
            if self.centre is not None:
                self.centre.set_tasks([])
            self.recovery.hide()
            self.notice.setText(str(exc))
            self.notice.show()
            self.approval.hide()
            self.tabs.setEnabled(False)
            self.connect_agent.setDisabled(True)
            self.clients_panel.set_tasks(self.mission, [])
            self.finish.setEnabled(False)
            return
        self.tabs.setEnabled(True)
        self.connect_agent.setDisabled(False)
        self.activity_available = True
        self.tasks = {task["id"]: task for task in tasks}
        if self.studio is not None and self.studio.mission is self.mission:
            self.studio.update_tasks(tasks)
        self.inbox.set_tasks(tasks)
        self.maintain(tasks)
        repo = str(self.mission.repo)
        self.notifications.observe_tasks(repo, tasks)
        if time.monotonic() >= self.next_ci:
            self.next_ci = time.monotonic() + 3
            try:
                self.notifications.observe_runs(repo, self.mission.ci_runs())
            except (ValueError, LookupError, OSError):
                self.next_ci += 10
        key = [(task["id"], name(task), status(task)) for task in tasks]
        if key != self.history_key:
            self.history_key = key
            self.sessions.blockSignals(True)
            self.sessions.clear()
            for task in tasks:
                item = W.QListWidgetItem(name(task))
                item.setData(Qt.UserRole, task)
                item.setToolTip(escape(name(task)) + "\n" + task["id"])
                self.sessions.addItem(item)
            in_session = self.current in self.tasks and not any(b.isChecked() for b in self.page_buttons)
            self.sessions.setCurrentRow(list(self.tasks).index(self.current) if in_session else -1)
            self.sessions.blockSignals(False)
            self.count.setText(f"SESSIONS    {len(tasks)}")
        if self.agents_button.isChecked():
            self.agents_hub.set_tasks(tasks)
            self.render()
            return
        if self.centre_button.isChecked():
            self.centre.set_tasks(tasks)
            self.render()
            return
        if self.workspace_button.isChecked():
            self.workspaces.set_tasks(tasks)
            self.render()
            return
        if self.inbox_button.isChecked():
            return
        if self.clients_button.isChecked():
            self.clients_panel.set_tasks(self.mission, tasks)
            self.render()
            return
        if self.workers_button.isChecked():
            self.workers.refresh()
            return
        if not self.overview.isChecked() and self.current not in self.tasks and (tasks or self.current):
            self.select(next(iter(self.tasks), None))
        else:
            self.render()

    def preview_page_changed(self):
        if self.pages.currentWidget() is not self.fleet:
            self.clear_previews()
            self.fleet.set_fleet([], {}, {})

    def fleet_view_changed(self):
        if self.fleet.views.currentWidget() is self.fleet.graph:
            self.clear_previews()
        if self.pages.currentWidget() is self.fleet:
            self.render_previews()

    def clear_previews(self):
        self.preview_epoch += 1
        self.preview_cursor = 0
        self.preview_after = 0
        self.preview_frames.clear()

    def preview_targets(self):
        return {task["id"]: (task.get("vm_pid"), task.get("started_at"), task.get("boot_attempt"))
                for task in self.tasks.values() if task["state"] in ("running", "exporting")}

    def render_previews(self):
        if not self.isVisible() or self.isMinimized():
            self.clear_previews()
            self.fleet.set_fleet([], {}, {})
            return
        targets = {} if self.fleet.views.currentWidget() is self.fleet.graph else self.preview_targets()
        fresh = time.time() - PREVIEW_AGE
        self.preview_frames = {
            key: frame for key, frame in self.preview_frames.items()
            if frame[0] == targets.get(key) and frame[1] >= fresh
        }
        self.fleet.set_fleet(list(self.tasks.values()), self.mission.resources(),
                             {key: frame[2] for key, frame in self.preview_frames.items()})
        now = time.monotonic()
        if self.preview_job is not None or not targets or now < self.preview_after:
            return
        batch = list(targets.items())
        start = self.preview_cursor % len(batch)
        batch = (batch[start:] + batch[:start])[:PREVIEW_BATCH]
        self.preview_cursor = start + len(batch)
        self.preview_after = now + PREVIEW_INTERVAL
        mission = self.mission
        self.preview_job = Job((self.preview_epoch, batch), lambda: read_previews(mission, batch))
        self.preview_job.signals.done.connect(self.previews_ready, Qt.QueuedConnection)
        C.QThreadPool.globalInstance().start(self.preview_job)

    @C.Slot(object, object, object)
    def previews_ready(self, key, frames, error):
        self.preview_job = None
        epoch, batch = key
        if epoch != self.preview_epoch or self.pages.currentWidget() is not self.fleet:
            return
        for task_id, _ in batch:
            self.preview_frames.pop(task_id, None)
        self.preview_frames.update(frames or {})
        self.render_previews()

    def render(self):
        opening = (self.mission, None, "open") in self.jobs or (self.mission, None, "launch") in self.jobs
        self.new.setDisabled(opening)
        self.welcome_new.setDisabled(opening)
        self.repo.setDisabled(opening or (self.mission, None, "schedule") in self.jobs)
        if self.overview.isChecked():
            self.render_previews()
            return
        if any(b.isChecked() for b in self.page_buttons):
            return
        task = self.tasks.get(self.current)
        self.pages.setCurrentIndex(int(bool(task)))
        if not task:
            return
        state = task["state"]
        closed = state == "closed"
        coding = task.get("mode") == "coding"
        live = coding and state == "running"
        run = task.get("agent")
        self.tabs.setTabVisible(self.agent_index, bool(run))
        if run or self.panel.run_id is not None:
            self.panel.set_run(run)
        active = self.panel.is_active()
        pending = task.get("pending_package") if live else None
        busy = (self.mission, self.current, "guest") in self.jobs
        ready = live and not busy and not task.get("paused")
        self.heading.setText(name(task))
        self.heading.setToolTip(escape(name(task)))
        self.cancel.setText("Cancel fleet" if task.get("children") else "Cancel")
        self.cancel.setVisible(state in ("queued", "provisioning", "running", *hibernate.TRANSITIONS))
        self.cancel.setDisabled((self.mission, self.current, "cancel") in self.jobs)
        self.connect_agent.setVisible(coding and not active and state in ("queued", "provisioning", "running"))
        self.finish.setVisible(live and not active)
        self.finish.setEnabled(ready and not pending)
        text, color = status(task)
        self.badge.setText("●  " + text)
        self.badge.setStyleSheet(f"color:{color}; font-size:13px; font-weight:650; padding:4px")
        seconds = max(0, int(task["expires_at"]-time.time()))
        clock = (f"Closed {stamp(task['closed_at'])}" if closed and task.get("closed_at")
                 else f"{seconds//60}:{seconds%60:02} left")
        mode = "Agent" if run else ("Coding" if coding else "Git report")
        if task.get("fleet_id"):
            mode = "Lead agent" if task.get("children") else "Child agent"
        self.meta.setText(f"{mode}    /    {task['commit'][:8]}    /    {clock}")
        result = task.get("repair_verification")
        self.verification.setVisible(bool(result))
        if result:
            detail = "Patch verification  ·  " + result["state"].capitalize()
            if result.get("error"):
                detail += "  ·  " + result["error"][:180]
            self.check_summary.setText(detail)
            self.check_result.setVisible(bool(result.get("run_id")))
        recoverable = closed and task.get("outcome") in ("failed", "expired") and bool(task.get("checkpoint_bytes"))
        self.recovery.setVisible(recoverable)
        if recoverable:
            self.recovery_info.setText(f"Checkout snapshot  ·  {stamp(task['checkpoint_at'])}  ·  "
                                       f"{task['checkpoint_bytes']:,} bytes")
            self.restore.setEnabled(not opening)
        if live and task.get("checkpoint_error"):
            self.meta.setText(self.meta.text() + "    /    Snapshot failed")
        elif live and task.get("checkpoint_bytes"):
            self.meta.setText(self.meta.text() + "    /    Snapshot " + stamp(task["checkpoint_at"]))
        delegation = (task.get("delegation") or {}).get("id") if live else None
        request = self.mission, self.current, pending, task.get("request_id"), delegation
        if request != getattr(self, "request", None):
            self.approve.setDown(False)
            self.deny.setDown(False)
        self.request = request
        self.approval.setVisible(bool(pending or delegation))
        self.approve.setText("Approve" if pending else "Review…")
        self.question.setText(f"Install {pending} in this VM?   ·   Offline package" if pending
                              else "This agent requested a follow-up VM.")
        self.approve.setEnabled(ready)
        self.deny.setDisabled(busy)
        self.command.setEnabled(ready and not active)
        self.run_button.setEnabled(ready and not active)
        self.run_button.setText("Working…" if busy else "Run in guest")
        self.tabs.setTabVisible(2, coding)
        self.hibernate.setVisible(coding and (live or state == "suspended")
                                  and not task.get("fleet_id") and not task.get("delegated_from"))
        self.hibernate.setText("Resume VM" if state == "suspended" else "Suspend VM")
        self.hibernate.setEnabled(not busy and not pending and not task.get("delegation")
                                  and not task.get("suspend_requested")
                                  and not task.get("operator") and not task.get("paused"))
        self.interact.setVisible(live)
        if not live:
            self.interact.setChecked(False)
            self.toggle_input()
        self.controls.setDisabled(busy)
        self.screen.setDisabled(busy)
        self.interact.setDisabled(busy)
        note = task.get("error") or task.get("waiting")
        if state == "suspended":
            note = task.get("suspend_error") or (f"Saved {task.get('memory_bytes', 0) / 2**30:.1f} GiB on this host. "
                    "Resume before the lease ends. The snapshot is deleted at expiry.")
        elif state == "suspending":
            note = "Saving memory and device state…"
        elif live and task.get("suspend_requested"):
            note = "Suspension requested. Waiting for the current turn to finish." if active else "Preparing to suspend…"
        elif live and task.get("suspend_error"):
            note = task["suspend_error"]
        elif live and task.get("paused"):
            note = "Paused in Kitsu. Use Control desktop to resume inside the guest."
        elif live and run and run["state"] in ("failed", "stopped"):
            note = "Agent " + run["state"] + ". See Agent for details. Finish manually or cancel the VM."
        elif active and self.tabs.currentIndex() == 2:
            note = "Stop the agent before running manual commands."
        elif not note and task.get("last_package") and not pending:
            note = f"{task['last_package']}  ·  {task['decision']}"
        self.notice.setVisible(bool(note))
        self.notice.setText(str(note or "")[:250])
        details = "\n\n".join(f"{key.replace('_', ' ').capitalize():<19}{stamp(value) if key.endswith('_at') else value}"
                              for key, value in task.items() if value is not None and key != "agent")
        if details != self.details.toPlainText():
            self.details.setPlainText(details)
        self.load_artifacts(task)

    def load_artifacts(self, task):
        closed = task["state"] == "closed"
        key = self.mission, task["id"], closed
        # Stop requesting captures when the owner is reading a different tab
        # or working in a modal view. The supervisor expires demand on its own.
        visible = self.screen.isVisible() and W.QApplication.activeModalWidget() is None
        if key != self.frame_key and not visible:
            self.screen.frame = G.QPixmap()
            self.frame_key = None
        if visible and (key != self.frame_key or not closed):
            self.frame_key = key
            try:
                data = self.mission.screenshot(self.current)
                self.screen.frame = G.QPixmap()
                if data:
                    self.screen.frame.loadFromData(data, "PNG")
                self.screen.message = ("No saved desktop" if closed else "Waiting for the first desktop capture…")
            except OSError as exc:
                self.screen.frame = G.QPixmap()
                self.screen.message = str(exc)
            self.screen.update()
        frame = self.screen.frame
        info = "Final capture" if closed else "Desktop preview"
        self.capture.setText(info if frame.isNull() else f"{info}    ·    {frame.width()} × {frame.height()}")
        if key != self.patch_key:
            self.patch_key = key
            try:
                if closed and task.get("outcome") == "success":
                    self.review.set_patch(self.mission.patch(self.current), "No changes in this session")
                else:
                    self.review.set_patch(b"", "No patch exported" if closed else
                                          "Changes appear here after the session finishes.")
            except (OSError, ValueError, LookupError) as exc:
                self.review.set_patch(b"", str(exc))


def application():
    app = W.QApplication.instance() or W.QApplication(["kazeni-mission"])
    if app.property("kazeniMissionConfigured"):
        return app
    app.setApplicationName("Kazeni Mission Control")
    app.setDesktopFileName("org.kazeni.Mission")
    app.setWindowIcon(G.QIcon(str(ASSETS / "kazeni.svg")))
    G.QFontDatabase.addApplicationFont(str(ROOT / "desktop/Manrope.ttf"))
    font = G.QFont("Manrope")
    font.setWeight(G.QFont.Medium)
    font.setVariableAxis(G.QFont.Tag("wght"), 510)
    app.setFont(font)
    app.setStyle("Fusion")
    app.styleHints().setColorScheme(Qt.ColorScheme.Dark)
    app.setStyleSheet((ROOT / "desktop/native.qss").read_text() + STYLE)
    app.setProperty("kazeniMissionConfigured", True)
    return app


def run(repo, image, state_dir, command=None):
    if command == "agent-studio":
        from .studio_app import run as run_studio
        return run_studio(repo, image, state_dir)
    app = application()
    if repo is None:
        shelf = ProjectShelf(state_dir)
        try:
            remembered = shelf.list()
        except (OSError, ValueError):
            remembered = []
        while True:
            if remembered:
                dialog = ProjectShelfDialog(shelf)
                path = dialog.selected_project if dialog.exec() else None
                dialog.deleteLater()
            else:
                path = W.QFileDialog.getExistingDirectory(None, "Open a Git project")
            if not path:
                return 0
            try:
                mission = Mission(path, image, state_dir)
            except (ValueError, OSError, subprocess.SubprocessError):
                W.QMessageBox.warning(None, "Mission Control", "Choose a readable Git working directory.")
            else:
                break
    else:
        mission = Mission(repo, image, state_dir)
    window = Window(mission)
    window.show()
    window.recovery_timer.start()
    window.recover_workflows()
    window.schedule_timer.start()
    window.check_schedules()
    if command:
        C.QTimer.singleShot(0, lambda: window.open_command(command))
    else:
        window.show_centre()
        preferences = C.QSettings("Kazeni", "Mission")
        if not window.tasks and not preferences.value("firstAgentShown", False, type=bool):
            C.QTimer.singleShot(0, window, window.first_agent)
    return app.exec()
