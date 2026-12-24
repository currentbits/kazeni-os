"""Native visual editor for working-tree Kazeni CI workflows.

Saving writes a draft to ``.kazeni/workflows`` in the working tree. Nothing is
run or committed here. Plan workflow keeps reading the committed file at a ref.
"""
import argparse
import os
from pathlib import Path
import sys

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from . import editor_store as store
from .mission_ui import MINT, MUTED, PEACH, RED, button, column, label, row

NODE_W, NODE_H, GAP_X, GAP_Y = 190, 78, 64, 24
SURFACE, LINE, TEXT, SUBTLE = "#1c2729", "#334043", "#f7f2e7", "#99aaab"
EDITOR_STYLE = """
QCheckBox {spacing:7px}
QCheckBox::indicator, QListWidget::indicator {width:14px; height:14px; border:1px solid #46595b;
  border-radius:4px; background:#0e1517}
QCheckBox::indicator:checked, QListWidget::indicator:checked {background:#ffb17a; border-color:#ffb17a}
QCheckBox:focus {color:#ffb586}
QScrollBar:horizontal {height:8px; background:transparent}
QScrollBar::handle:horizontal {background:#394848; border-radius:4px; min-width:32px}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {width:0}
QScrollArea#inspector-scroll {background:transparent; border:none}
QFrame#inspector {background:#151f21; border:1px solid #293638; border-radius:9px}
QFrame#inspector QListWidget {background:#0e1517; border:1px solid #334043; border-radius:8px; outline:none;
  padding:3px}
QFrame#inspector QListWidget::item {padding:5px 6px; border-radius:5px}
QFrame#inspector QListWidget::item:selected {background:#243335; color:#ffb586}
QFrame#inspector QLabel {background:transparent}
"""


class Graph(W.QGraphicsView):
    """Jobs as nodes and ``needs`` as arrows. Drag from one job onto another to connect them."""
    chosen = C.Signal(str)
    connect_jobs = C.Signal(str, str)   # (job, need): job runs after need
    remove = C.Signal(str)
    add = C.Signal()

    def __init__(self):
        super().__init__()
        self.setScene(W.QGraphicsScene(self))
        self.setRenderHint(G.QPainter.Antialiasing)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName("Pipeline graph")
        self.setBackgroundBrush(G.QColor("#0e1517"))
        self.setStyleSheet("QGraphicsView {border:1px solid #293638; border-radius:9px}"
                           "QGraphicsView:focus {border-color:#9caca8}")
        self.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.jobs, self.order, self.current = {}, [], None
        self.nodes, self.cyclic = {}, set()
        self.drag_from, self.drag_line, self.press = None, None, None

    def show_jobs(self, jobs, current):
        self.jobs, self.current = jobs, current
        scene = self.scene()
        scene.clear()
        self.drag_line = None
        place, self.cyclic = store.layers(jobs)
        self.order = sorted(jobs, key=lambda key: place[key])
        self.nodes = {key: C.QRectF(18 + column * (NODE_W + GAP_X), 18 + slot * (NODE_H + GAP_Y), NODE_W, NODE_H)
                      for key, (column, slot) in place.items()}
        for key, spec in jobs.items():
            for need in store.needs_of(spec):
                if need in self.nodes:
                    self._edge(self.nodes[need], self.nodes[key], RED if {key, need} <= self.cyclic else "#5d7274")
        for key, spec in jobs.items():
            self._node(key, spec)
        if not jobs:
            text = scene.addText("No jobs yet. Press Ctrl+J to add one.")
            text.setDefaultTextColor(G.QColor(SUBTLE))
            text.setPos(24, 24)
        bounds = scene.itemsBoundingRect().adjusted(-14, -14, 14, 14)
        scene.setSceneRect(bounds.united(C.QRectF(0, 0, 10, 10)))

    def _edge(self, source, target, colour):
        start = C.QPointF(source.right(), source.center().y())
        end = C.QPointF(target.left() - 3, target.center().y())
        if end.x() <= start.x():   # same column (cycle or unknown order): route around
            start = C.QPointF(source.center().x(), source.bottom())
            end = C.QPointF(target.center().x(), target.top() - 3)
            pull = C.QPointF(0, max(30, abs(end.y() - start.y()) / 2))
            first, second = start + pull, end - pull
        else:
            pull = C.QPointF(max(30, (end.x() - start.x()) / 2), 0)
            first, second = start + pull, end - pull
        path = G.QPainterPath(start)
        path.cubicTo(first, second, end)
        pen = G.QPen(G.QColor(colour), 2)
        self.scene().addPath(path, pen)
        angle = path.angleAtPercent(1)
        head = G.QPolygonF([C.QPointF(0, 0), C.QPointF(-9, -5), C.QPointF(-9, 5)])
        arrow = self.scene().addPolygon(head, G.QPen(Qt.NoPen), G.QBrush(G.QColor(colour)))
        arrow.setPos(end)
        arrow.setRotation(-angle)

    def _node(self, key, spec):
        rect = self.nodes[key]
        selected = key == self.current
        border = PEACH if selected else RED if key in self.cyclic else LINE
        path = G.QPainterPath()
        path.addRoundedRect(rect, 10, 10)
        item = self.scene().addPath(path, G.QPen(G.QColor(border), 2 if selected else 1),
                                    G.QBrush(G.QColor("#243335" if selected else SURFACE)))
        item.setData(0, key)
        item.setToolTip(f"{key}\nDrag onto another job to make it wait for {key}.")
        platform = spec.get("runs_on", "?")
        steps = spec.get("steps") if isinstance(spec.get("steps"), list) else []
        accent = G.QColor("#8fc2e8" if platform == "windows-x64" else MINT if platform == "linux-x64" else PEACH)
        self.scene().addRect(C.QRectF(rect.left() + 12, rect.top() + 14, 4, 18), G.QPen(Qt.NoPen), G.QBrush(accent))
        title = self.scene().addSimpleText(self._elide(key, 150), self._font(14, 700))
        title.setBrush(G.QColor(PEACH if selected else TEXT))
        title.setPos(rect.left() + 24, rect.top() + 12)
        detail = f"{platform}  ·  {len(steps)} step{'s' if len(steps) != 1 else ''}"
        sub = self.scene().addSimpleText(self._elide(str(detail), 165), self._font(12, 500))
        sub.setBrush(G.QColor(SUBTLE))
        sub.setPos(rect.left() + 24, rect.top() + 36)
        extras = [word for field, word in (("matrix", "matrix"), ("artifacts", "artifacts"),
                                             ("dependencies", "inputs"), ("inputs", "from jobs"),
                                             ("services", "services"), ("container", "container"), ("if", "condition"),
                                             ("outputs", "outputs"))
                  if field in spec]
        if extras:
            badge = self.scene().addSimpleText("  ".join(extras), self._font(11, 650))
            badge.setBrush(G.QColor(MINT))
            badge.setPos(rect.left() + 24, rect.top() + 56)
        for child in (title, sub):
            child.setAcceptedMouseButtons(Qt.NoButton)

    @staticmethod
    def _font(size, weight):
        font = G.QFont()
        font.setPixelSize(size)
        font.setWeight(G.QFont.Weight(weight))
        return font

    def _elide(self, text, width):
        return G.QFontMetrics(self._font(14, 700)).elidedText(text, Qt.ElideRight, width)

    def job_at(self, point):
        scene_point = self.mapToScene(point)
        for key, rect in self.nodes.items():
            if rect.contains(scene_point):
                return key
        return None

    def mousePressEvent(self, event):
        key = self.job_at(event.position().toPoint())
        self.press = event.position().toPoint()
        self.drag_from = key if event.button() == Qt.LeftButton else None
        if key:
            self.chosen.emit(key)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.drag_from and (event.position().toPoint() - self.press).manhattanLength() > 8:
            start = self.nodes[self.drag_from].center()
            line = C.QLineF(start, self.mapToScene(event.position().toPoint()))
            if self.drag_line is None:
                self.drag_line = self.scene().addLine(line, G.QPen(G.QColor(PEACH), 2, Qt.DashLine))
            else:
                self.drag_line.setLine(line)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        source, self.drag_from = self.drag_from, None
        if self.drag_line is not None:
            self.scene().removeItem(self.drag_line)
            self.drag_line = None
            target = self.job_at(event.position().toPoint())
            if source and target and target != source:
                self.connect_jobs.emit(target, source)
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key_Delete, Qt.Key_Backspace) and self.current:
            self.remove.emit(self.current)
        elif key in (Qt.Key_Up, Qt.Key_Down, Qt.Key_Left, Qt.Key_Right) and self.order:
            index = self.order.index(self.current) if self.current in self.order else -1
            index += -1 if key in (Qt.Key_Up, Qt.Key_Left) else 1
            self.chosen.emit(self.order[index % len(self.order)])
        elif key == Qt.Key_Insert:
            self.add.emit()
        else:
            super().keyPressEvent(event)


class Editor(W.QDialog):
    """Edit working-tree drafts. Runs still use committed workflows."""

    def __init__(self, parent, repo, filename=None):
        super().__init__(parent)
        self.store = store.WorkflowStore(repo)
        self.repo = Path(repo)
        self.setWindowTitle("Kazeni  ·  Workflow editor")
        self.resize(1200, 820)
        self.setMinimumSize(960, 640)
        self.setStyleSheet(EDITOR_STYLE)
        self.filename, self.stamp, self.saved_text = None, None, ""
        self.text, self.document, self.job = "", {}, None
        self.step, self.loading, self.saved, self.warned = -1, False, [], False
        layout = column(self, 24, 11)
        layout.addWidget(label("MISSION CONTROL    /    CONTINUOUS INTEGRATION    /    EDITOR", "caption"))
        self.files = W.QComboBox(minimumWidth=200)
        self.files.setAccessibleName("Workflow file")
        self.files.activated.connect(lambda _: self.open(self.files.currentData()))
        self.save_button = button("Save draft", self.save, "primary")
        self.save_button.setToolTip("Write to the working tree (Ctrl+S). Does not commit or run.")
        layout.addLayout(row(label("Workflow editor", "heading"), None, self.files,
                             button("New file…", self.new_file), button("Reload", self.reload), self.save_button))
        self.banner = label("", "", True)
        self.banner.setObjectName("banner")
        layout.addWidget(self.banner)

        self.name = W.QLineEdit(maxLength=128, placeholderText="Workflow name")
        self.name.setAccessibleName("Workflow name")
        self.name.textEdited.connect(self.edit_workflow)
        self.triggers = {}
        top = row(label("NAME", "caption"), self.name, label("TRIGGERS", "caption"))
        for trigger in store.TRIGGERS:
            box = W.QCheckBox(trigger.replace("_", " "))
            box.toggled.connect(self.edit_workflow)
            self.triggers[trigger] = box
            top.addWidget(box)
        top.setStretch(1, 1)
        layout.addLayout(top)

        self.tabs = W.QTabWidget()
        layout.addWidget(self.tabs, 1)
        visual = W.QWidget()
        split = W.QHBoxLayout(visual)
        split.setContentsMargins(0, 0, 0, 0)
        split.setSpacing(14)
        left = W.QVBoxLayout()
        self.graph = Graph()
        self.graph.chosen.connect(self.choose)
        self.graph.connect_jobs.connect(self.link)
        self.graph.remove.connect(self.delete_job)
        self.graph.add.connect(self.add_job)
        left.addWidget(self.graph, 1)
        left.addWidget(label("Drag from a job onto another to make the second wait for the first.  "
                             "Arrows select · Insert adds · Delete removes", "muted", True))
        split.addLayout(left, 1)
        split.addWidget(self._inspector())
        self.tabs.addTab(visual, "Pipeline")
        self.source = W.QPlainTextEdit(objectName="code")
        self.source.setAccessibleName("Workflow YAML")
        self.source.setLineWrapMode(W.QPlainTextEdit.NoWrap)
        self.source.textChanged.connect(self.edit_source)
        self.tabs.addTab(self.source, "YAML")
        self.tabs.currentChanged.connect(self.tab_changed)

        self.status = label("")
        self.status.setAccessibleName("Validation")
        self.notice = label("", "muted", True)
        self.notice.setAccessibleName("Notice")
        footer = row(self.status, self.notice)
        footer.setStretch(1, 1)
        self.notice.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        layout.addLayout(footer)
        for keys, slot in (("Ctrl+S", self.save), ("Ctrl+J", self.add_job), ("Ctrl+R", self.reload),
                           ("Ctrl+1", lambda: self.tabs.setCurrentIndex(0)),
                           ("Ctrl+2", lambda: self.tabs.setCurrentIndex(1)),
                           ("Ctrl+G", self.graph.setFocus)):
            G.QShortcut(G.QKeySequence(keys), self, activated=slot)
        names = self.store.list()
        self.refresh_files(names)
        requested = filename if filename and store.FILENAME.fullmatch(filename) else None
        if requested in names or (not requested and names):
            self.open(requested or names[0], ask=False)
            if self.filename is None:
                raise ValueError(self.notice.text())
        else:
            self.start_new(requested or "verify.yml")

    # ------------------------------------------------------------ layout
    def _inspector(self):
        panel = W.QFrame(objectName="inspector")
        layout = column(panel, 14, 8)
        self.job_title = label("Job", "caption")
        layout.addWidget(self.job_title)
        self.job_id = W.QLineEdit(maxLength=64)
        self.job_id.setAccessibleName("Job ID")
        self.job_id.editingFinished.connect(self.rename)
        self.runs_on = W.QComboBox(editable=True)
        self.runs_on.addItems([*store.PLATFORMS, "${{ matrix.os }}"])
        self.runs_on.setAccessibleName("Runner")
        self.runs_on.currentTextChanged.connect(self.edit_job)
        self.timeout = W.QSpinBox(minimum=1, maximum=60, suffix=" min")
        self.timeout.setAccessibleName("Timeout")
        self.timeout.valueChanged.connect(self.edit_job)
        form = W.QFormLayout()
        form.setSpacing(8)
        form.addRow("ID", self.job_id)
        form.addRow("Runner", self.runs_on)
        form.addRow("Timeout", self.timeout)
        layout.addLayout(form)
        layout.addWidget(label("NEEDS", "caption"))
        self.needs = W.QListWidget(minimumHeight=70, maximumHeight=96)
        self.needs.setAccessibleName("Needs")
        self.needs.itemChanged.connect(self.edit_needs)
        layout.addWidget(self.needs)
        layout.addWidget(label("STEPS", "caption"))
        self.steps = W.QListWidget(minimumHeight=70, maximumHeight=96)
        self.steps.setAccessibleName("Steps")
        self.steps.currentRowChanged.connect(self.choose_step)
        layout.addWidget(self.steps)
        layout.addLayout(row(self._tip(button("Add step", self.add_step), "Ctrl+T"),
                             button("Remove", self.remove_step),
                             self._tip(button("↑", lambda: self.move_step(-1)), "Alt+Up"),
                             self._tip(button("↓", lambda: self.move_step(1)), "Alt+Down"), None))
        G.QShortcut(G.QKeySequence("Ctrl+T"), self, activated=self.add_step)
        G.QShortcut(G.QKeySequence("Alt+Up"), self, activated=lambda: self.move_step(-1))
        G.QShortcut(G.QKeySequence("Alt+Down"), self, activated=lambda: self.move_step(1))
        self.step_name = W.QLineEdit(maxLength=128, placeholderText="Step name")
        self.step_name.setAccessibleName("Step name")
        self.step_name.textEdited.connect(self.edit_step)
        self.step_run = W.QPlainTextEdit(objectName="code", placeholderText="Shell command", minimumHeight=110)
        self.step_run.setAccessibleName("Step command")
        self.step_run.textChanged.connect(self.edit_step)
        layout.addWidget(self.step_name)
        layout.addWidget(self.step_run, 1)
        self.advanced = label("", "muted", True)
        layout.addWidget(self.advanced)
        layout.addLayout(row(button("Add job", self.add_job), button("Delete job",
                                                                     lambda: self.delete_job(self.job)), None))
        self.inspector = panel
        scroll = W.QScrollArea(objectName="inspector-scroll", widgetResizable=True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFixedWidth(380)
        scroll.setWidget(panel)
        return scroll

    @staticmethod
    def _tip(widget, tip):
        widget.setToolTip(tip)
        return widget

    # ------------------------------------------------------------ files
    def refresh_files(self, names=None):
        names = self.store.list() if names is None else names
        self.files.blockSignals(True)
        self.files.clear()
        for name in sorted(set(names) | ({self.filename} if self.filename else set())):
            self.files.addItem(name, name)
        self.files.setCurrentIndex(max(0, self.files.findData(self.filename)))
        self.files.blockSignals(False)

    def dirty(self):
        return self.text != self.saved_text

    def confirm_discard(self):
        if not self.dirty():
            return True
        answer = W.QMessageBox.question(self, "Unsaved draft", f"Save changes to {self.filename}?",
                                        W.QMessageBox.Save | W.QMessageBox.Discard | W.QMessageBox.Cancel,
                                        W.QMessageBox.Save)
        if answer == W.QMessageBox.Save:
            return self.save()
        return answer == W.QMessageBox.Discard

    def open(self, name, ask=True):
        if ask and name == self.filename:
            return
        if not name or (ask and not self.confirm_discard()):
            self.refresh_files()
            return
        try:
            text, stamp = self.store.read(name)
        except (OSError, ValueError) as exc:
            self.report(str(exc), RED)
            self.refresh_files()
            return
        self.filename, self.stamp, self.saved_text, self.warned = name, stamp, text, False
        self.refresh_files()
        self.load_text(text)

    def start_new(self, name):
        self.filename, self.stamp, self.saved_text, self.warned = name, None, "", False
        self.refresh_files()
        self.load_text(store.dump_document(store.blank_workflow()))

    def new_file(self):
        if not self.confirm_discard():
            return
        name, ok = W.QInputDialog.getText(self, "New workflow", "File name in .kazeni/workflows/", text="new.yml")
        if ok:
            try:
                store.WorkflowStore.check_name(name)
                if name in self.store.list():
                    raise ValueError(f"{name} already exists. Choose it from the list instead.")
                self.start_new(name)
            except (OSError, ValueError) as exc:
                self.report(str(exc), RED)

    def reload(self):
        if self.stamp is None or not self.confirm_discard():
            return
        self.open(self.filename, ask=False)

    def save(self):
        ok, message, _ = store.validate(self.text)
        if not ok and W.QMessageBox.question(
                self, "Save invalid draft", f"The CI parser rejects this workflow:\n\n{message}\n\nSave the draft anyway?",
                W.QMessageBox.Save | W.QMessageBox.Cancel, W.QMessageBox.Cancel) != W.QMessageBox.Save:
            return False
        try:
            self.stamp = self.store.save(self.filename, self.text, self.stamp)
        except (OSError, ValueError) as exc:
            self.report(str(exc), RED)
            return False
        self.saved_text = self.text
        self.saved.append(self.filename)
        self.refresh_files()
        self.update_state()
        return True

    def reject(self):
        if self.confirm_discard():
            super().reject()

    # ------------------------------------------------------------ model <-> view
    def load_text(self, text):
        self.text = text
        self.loading = True
        self.source.setPlainText(text)
        self.loading = False
        try:
            self.document = store.load_document(text)
        except ValueError as exc:
            self.document = {}
            self.tabs.setCurrentIndex(1)
            self.report(str(exc), RED)
        jobs = self.jobs()
        self.job = self.job if self.job in jobs else next(iter(jobs), None)
        self.render()

    def jobs(self):
        jobs = self.document.get("jobs")
        return jobs if isinstance(jobs, dict) else {}

    def commit_visual(self):
        """Regenerate the YAML from the visual model."""
        self.warn_comments()
        self.text = store.dump_document(self.document)
        self.loading = True
        self.source.setPlainText(self.text)
        self.loading = False
        self.render()

    def warn_comments(self):
        if not self.warned and store.has_comments(self.text):
            self.warned = True
            self.report("Visual edits rewrite the YAML layout and drop comments. Use the YAML tab to keep them.", PEACH)

    def render(self):
        self.loading = True
        try:
            self.name.setText(str(self.document.get("name", "")))
            triggers = self.document.get("triggers") if isinstance(self.document.get("triggers"), list) else []
            for trigger, box in self.triggers.items():
                box.setChecked(trigger in triggers)
            self.graph.show_jobs(self.jobs(), self.job)
            self.render_job()
        finally:
            self.loading = False
        self.update_state()

    def render_job(self):
        jobs = self.jobs()
        spec = jobs.get(self.job)
        for widget in (self.job_id, self.runs_on, self.timeout, self.needs, self.steps,
                       self.step_name, self.step_run):
            widget.setEnabled(spec is not None)
        if spec is None:
            self.job_title.setText("NO JOB SELECTED")
            self.advanced.setText("")
            return
        self.job_title.setText("JOB  ·  " + self.job.upper()[:40])
        self.job_id.setText(self.job)
        self.runs_on.setCurrentText(str(spec.get("runs_on", "")))
        timeout = spec.get("timeout_minutes", 15)
        self.timeout.setValue(timeout if type(timeout) is int and 1 <= timeout <= 60 else 15)
        self.needs.clear()
        for other in jobs:
            if other == self.job:
                continue
            item = W.QListWidgetItem(other)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if other in store.needs_of(spec) else Qt.Unchecked)
            self.needs.addItem(item)
        steps = self.step_list(spec)
        self.steps.clear()
        for number, step in enumerate(steps, 1):
            self.steps.addItem(self.step_label(step, number))
        self.step = min(max(self.step, 0), len(steps) - 1)
        self.steps.setCurrentRow(self.step)
        self.render_step()
        extras = [key for key in spec if key not in store.VISUAL_JOB_KEYS]
        self.advanced.setText(("Kept as written: " + ", ".join(extras) + ". Edit these in the YAML tab (Ctrl+2).")
                              if extras else "Matrix, environment, artifacts and inputs are edited in the YAML tab.")

    @staticmethod
    def step_list(spec):
        steps = spec.get("steps")
        return [step for step in steps if isinstance(step, dict)] if isinstance(steps, list) else []

    @staticmethod
    def step_label(step, number):
        return f"{number}.  " + str(step.get("name") or str(step.get("run", "")).split("\n")[0][:40] or "Step")

    def render_step(self):
        steps = self.step_list(self.jobs().get(self.job, {}))
        step = steps[self.step] if 0 <= self.step < len(steps) else None
        was = self.loading
        self.loading = True
        self.step_name.setEnabled(step is not None)
        self.step_run.setEnabled(step is not None)
        self.step_name.setText(str(step.get("name", "")) if step else "")
        self.step_run.setPlainText(str(step.get("run", "")) if step else "")
        self.loading = was

    def update_state(self):
        ok, message, _ = store.validate(self.text)
        self.status.setText(("✓  " if ok else "✕  ") + message)
        self.status.setStyleSheet(f"color:{MINT if ok else RED}; padding:2px")
        commit, committed = self.store.committed(self.filename)
        if self.stamp is None:
            draft, colour = "New file, not saved", PEACH
        elif self.dirty():
            draft, colour = "Unsaved changes", PEACH
        else:
            draft, colour = "Saved draft in the working tree", MINT
        if commit is None:
            ref = "No commits yet. Runs need a committed workflow."
        elif committed is None:
            ref = f"Not in HEAD {commit[:8]}. Commit it before Plan workflow can run it."
        elif committed == self.text.encode("utf-8"):
            ref = f"Matches HEAD {commit[:8]}. Plan workflow runs this content."
        else:
            ref = f"Differs from HEAD {commit[:8]}. Runs use the committed version until you commit this draft."
        self.banner.setText(f"●  {draft}    ·    .kazeni/workflows/{self.filename}    ·    {ref}")
        self.banner.setStyleSheet(f"color:{colour}; background:#151f21; border:1px solid #293638;"
                                  "border-radius:8px; padding:8px 12px")
        self.save_button.setEnabled(self.dirty() or self.stamp is None)
        self.setWindowTitle(("● " if self.dirty() else "") + f"{self.filename}  ·  Kazeni workflow editor")

    def report(self, text, colour=MUTED):
        """Show the result of the last action next to the validation line."""
        self.notice.setText(text)
        self.notice.setStyleSheet(f"color:{colour}; padding:2px")

    # ------------------------------------------------------------ edits
    def edit_source(self):
        if self.loading:
            return
        self.text = self.source.toPlainText()
        try:
            self.document = store.load_document(self.text)
            jobs = self.jobs()
            self.job = self.job if self.job in jobs else next(iter(jobs), None)
            self.loading = True
            self.graph.show_jobs(jobs, self.job)
            self.loading = False
        except ValueError:
            pass
        self.update_state()

    def tab_changed(self, index):
        if index == 0:
            try:
                self.document = store.load_document(self.text)
            except ValueError as exc:
                self.tabs.blockSignals(True)
                self.tabs.setCurrentIndex(1)
                self.tabs.blockSignals(False)
                self.report("Fix the YAML before using the visual editor: " + str(exc), RED)
                return
            self.load_text(self.text)

    def edit_workflow(self, *_):
        if self.loading:
            return
        self.document["name"] = self.name.text()
        self.document["triggers"] = [name for name, box in self.triggers.items() if box.isChecked()]
        self.document.setdefault("version", 1)
        self.document.setdefault("jobs", {})
        self.commit_visual()

    def choose(self, key):
        if key in self.jobs():
            self.job, self.step = key, 0
            self.loading = True
            self.graph.show_jobs(self.jobs(), key)
            self.render_job()
            self.loading = False

    def link(self, job, need):
        try:
            added = store.toggle_need(self.document, job, need)
        except ValueError as exc:
            self.report(str(exc), RED)
            return
        self.job = job
        self.commit_visual()
        self.report(f"{job} {'now waits for' if added else 'no longer waits for'} {need}.", MINT)

    def add_job(self):
        if self.tabs.currentIndex() != 0:
            self.tabs.setCurrentIndex(0)
            if self.tabs.currentIndex() != 0:
                return
        if len(self.jobs()) >= store.workflow.MAX_JOBS:
            self.report("The pipeline has reached the job limit.", RED)
            return
        self.job = store.add_job(self.document, after=self.job)
        self.step = 0
        self.commit_visual()
        self.job_id.setFocus()
        self.job_id.selectAll()

    def delete_job(self, key):
        if key not in self.jobs():
            return
        store.remove_job(self.document, key)
        self.job = next(iter(self.jobs()), None)
        self.commit_visual()
        self.graph.setFocus()

    def rename(self):
        new = self.job_id.text().strip()
        if self.loading or self.job is None or new == self.job:
            return
        try:
            store.rename_job(self.document, self.job, new)
        except ValueError as exc:
            self.report(str(exc), RED)
            self.job_id.setText(self.job)
            return
        self.job = new
        self.commit_visual()

    def edit_job(self, *_):
        if self.loading or self.job not in self.jobs():
            return
        spec = self.jobs()[self.job]
        spec["runs_on"] = self.runs_on.currentText().strip()
        if self.timeout.value() != store.workflow.DEFAULT_TIMEOUT_MINUTES or "timeout_minutes" in spec:
            spec["timeout_minutes"] = self.timeout.value()
        self.commit_visual()

    def edit_needs(self, item):
        if self.loading:
            return
        try:
            store.toggle_need(self.document, self.job, item.text())
        except ValueError as exc:
            self.report(str(exc), RED)
            self.render()
            return
        self.commit_visual()

    def choose_step(self, index):
        if self.loading:
            return
        self.step = index
        self.render_step()

    def edit_step(self, *_):
        if self.loading:
            return
        steps = self.step_list(self.jobs().get(self.job, {}))
        if not 0 <= self.step < len(steps):
            return
        step = steps[self.step]
        name = self.step_name.text()
        if name:
            step["name"] = name
        else:
            step.pop("name", None)
        step["run"] = self.step_run.toPlainText()
        self.warn_comments()
        self.text = store.dump_document(self.document)
        self.loading = True
        self.source.setPlainText(self.text)
        item = self.steps.item(self.step)
        if item:
            item.setText(self.step_label(step, self.step + 1))
        self.graph.show_jobs(self.jobs(), self.job)
        self.loading = False
        self.update_state()

    def add_step(self):
        spec = self.jobs().get(self.job)
        if spec is None:
            return
        steps = spec.setdefault("steps", [])
        if not isinstance(steps, list):
            return
        steps.insert(self.step + 1, {"name": f"Step {len(steps) + 1}", "run": "echo ok"})
        self.step += 1
        self.commit_visual()
        self.step_run.setFocus()
        self.step_run.selectAll()

    def remove_step(self):
        spec = self.jobs().get(self.job)
        steps = spec.get("steps") if spec else None
        if isinstance(steps, list) and 0 <= self.step < len(steps):
            del steps[self.step]
            self.step = max(0, self.step - 1)
            self.commit_visual()

    def move_step(self, delta):
        spec = self.jobs().get(self.job)
        steps = spec.get("steps") if spec else None
        target = self.step + delta
        if isinstance(steps, list) and 0 <= self.step < len(steps) and 0 <= target < len(steps):
            steps[self.step], steps[target] = steps[target], steps[self.step]
            self.step = target
            self.commit_visual()


def screenshot(repo, filename, output, job=None):
    """Render the editor offscreen to a PNG for documentation and review."""
    from .mission_ui import application
    app = application()
    editor = Editor(None, repo, filename)
    if job:
        editor.choose(job)
    editor.show()
    app.processEvents()
    editor.grab().save(os.fspath(output))
    editor.saved_text = editor.text
    editor.close()
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description="Render the Kazeni workflow editor to a PNG")
    parser.add_argument("--repo", default=".")
    parser.add_argument("--file", default="verify.yml")
    parser.add_argument("--job")
    parser.add_argument("--screenshot", required=True)
    args = parser.parse_args(argv)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    print(screenshot(Path(args.repo).resolve(), args.file, args.screenshot, args.job))


if __name__ == "__main__":
    sys.exit(main())
