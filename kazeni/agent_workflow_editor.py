"""Native editor for private agent workflow templates.

Templates describe a team of two to six assignments, the order in which their
patches flow and a lead verification prompt. Saving never launches anything.
**Review launch** saves pending edits, sets ``self.workflow`` and accepts so
Mission Control can prefill **New fleet**, where models, keys and capacity are
still reviewed.

The graph above the assignment rows is a :class:`~kazeni.workflow_canvas.WorkflowCanvas`.
Links drawn there and the **After** buttons go through the same
``agent_workflows.toggle_need`` path, so both apply the launch rules.
"""
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from . import agent_workflows as model
from .mission_ui import MINT, MUTED, PEACH, RED, button, column, label, row
from .workflow_canvas import LEAD, NONE, WorkflowCanvas, link_state

EDITOR_STYLE = """
QFrame#templates {background:#151f21; border:1px solid #293638; border-radius:10px}
QFrame#templates QLabel {background:transparent}
QListWidget#template-list {background:transparent; border:none; outline:none}
QListWidget#template-list::item {padding:9px 10px; border-radius:7px; margin:1px 0}
QListWidget#template-list::item:hover {background:#1e2b2e}
QListWidget#template-list::item:selected {background:#283638; color:#ffb586}
QFrame#step {background:#172123; border:1px solid #293638; border-radius:9px}
QFrame#step QLabel {background:transparent}
QFrame#step[current="true"] {border-color:#74543f; background:#1b2527}
QFrame#step QLabel#badge {background:#243335; color:#ffb586; border-radius:11px; font-weight:750; font-size:12px}
QPushButton#after {padding:4px 10px; border-radius:12px; font-size:12px; min-height:14px}
QPushButton#after:checked {background:#3a2b22; color:#ffb586; border-color:#ffb17a}
QPushButton#tool {padding:4px 8px; min-width:14px; min-height:14px}
QLabel#problem {color:#f28e86}
QLabel#saved {color:#92d8bd}
QScrollArea#workflow-viewport {background:#0e1517}
QScrollArea#workflow-viewport QScrollBar:horizontal {background:#172123; height:12px; margin:0}
QScrollArea#workflow-viewport QScrollBar::handle:horizontal {
    background:#425558; min-width:28px; border:2px solid #172123; border-radius:5px
}
QScrollArea#workflow-viewport QScrollBar::add-line:horizontal,
QScrollArea#workflow-viewport QScrollBar::sub-line:horizontal {width:0}
QScrollArea#workflow-viewport QScrollBar::add-page:horizontal,
QScrollArea#workflow-viewport QScrollBar::sub-page:horizontal {background:transparent}
"""
HINT = ("Unlinked assignments start from HEAD. Link two assignments in the graph, or use “After”, "
        "to pass a patch on. Each patch continues in at most one later VM.")


class Step(W.QFrame):
    """One assignment with its text, dependency chips and order controls."""

    def __init__(self, editor, index):
        super().__init__(objectName="step")
        self.editor, self.index = editor, index
        self.setFixedHeight(52)
        layout = W.QHBoxLayout(self)
        layout.setContentsMargins(10, 6, 8, 6)
        layout.setSpacing(8)
        badge = label(str(index + 1), "badge")
        badge.setFixedSize(22, 22)
        badge.setAlignment(Qt.AlignCenter)
        layout.addWidget(badge)
        self.text = W.QLineEdit(maxLength=model.CHILD_LIMIT)
        self.text.setPlaceholderText(f"Assignment {index + 1}")
        self.text.setAccessibleName(f"Assignment {index + 1}")
        self.text.textEdited.connect(lambda text: editor.edit_child(index, text))
        layout.addWidget(self.text, 1)
        self.after = []
        # Keep input fields aligned and compact larger dependency rows.
        slots = max(2, len(editor.template["children"]) - 1)
        if slots > 2:
            layout.addWidget(label("After", "muted"))
        for need in range(slots):
            caption = str(need + 1) if slots > 2 else f"After {need + 1}"
            chip = W.QPushButton(caption, objectName="after", checkable=True)
            if slots > 2:
                chip.setFixedWidth(29)
                chip.setStyleSheet("padding:4px 1px")
            if need < index:
                chip.setCursor(Qt.PointingHandCursor)
                chip.setAccessibleName(f"Assignment {index + 1} waits for assignment {need + 1}")
                chip.clicked.connect(lambda _=False, n=need: editor.toggle(index, n))
                self.after.append(chip)
            else:
                policy = chip.sizePolicy()
                policy.setRetainSizeWhenHidden(True)
                chip.setSizePolicy(policy)
                chip.hide()
            layout.addWidget(chip)
        self.up = self._tool("↑", f"Move assignment {index + 1} earlier (Alt+Up)", lambda: editor.move(index, -1))
        self.down = self._tool("↓", f"Move assignment {index + 1} later (Alt+Down)", lambda: editor.move(index, 1))
        self.remove = self._tool("×", f"Remove assignment {index + 1}", lambda: editor.remove_step(index))
        for item in (self.up, self.down, self.remove):
            layout.addWidget(item)

    def _tool(self, text, tip, slot):
        item = button(text, slot, "tool")
        item.setToolTip(tip)
        item.setAccessibleName(tip.split(" (")[0])
        return item

    def show_step(self, template):
        needs, count = template["needs"], len(template["children"])
        if self.text.text() != template["children"][self.index]:
            self.text.setText(template["children"][self.index])
            self.text.setCursorPosition(0)
        for need, chip in enumerate(self.after):
            on = need in needs[self.index]
            chip.setChecked(on)
            allowed = model.can_need(needs, self.index, need)
            chip.setEnabled(allowed)
            chip.setToolTip(f"Start after assignment {need + 1} and continue its patch" if allowed else
                            f"Assignment {need + 1} already feeds another assignment")
        self.up.setEnabled(self.index > 0)
        self.down.setEnabled(self.index < count - 1)
        self.remove.setEnabled(count > 2)


class WorkflowEditor(W.QDialog):
    """List, edit, save, rename and delete the project's agent workflow templates."""

    def __init__(self, parent, mission):
        super().__init__(parent)
        self.mission = mission
        self.store = model.Templates(mission)
        self.workflow = None
        self.current, self.stamp, self.saved = None, None, None
        self.template = model.blank()
        self.draft_base = model.copy(self.template)
        self.loading = False
        self.setWindowTitle("Kazeni  ·  Agent workflows")
        self.resize(1080, min(760, self.screen().availableGeometry().height() - 48))
        self.setMinimumSize(900, 520)
        self.setStyleSheet(EDITOR_STYLE)
        outer = column(self, 20, 10)
        outer.addWidget(label("MISSION CONTROL    /    FLEET    /    AGENT WORKFLOWS", "caption"))
        repo = getattr(getattr(mission, "repo", None), "name", "")
        project = self.fontMetrics().elidedText(repo, Qt.ElideMiddle, 200)
        outer.addLayout(row(label("Agent workflows", "heading"), None,
                            label(f"{project}  ·  Private to this project · Models chosen at launch", "muted")))
        split = W.QHBoxLayout()
        split.setSpacing(16)
        split.addWidget(self._sidebar())
        form = W.QWidget(objectName="main")
        form.setLayout(self._form())
        form.layout().setContentsMargins(0, 0, 4, 0)
        # Keep the action row visible even on short displays.
        self.form = form
        form.setMinimumHeight(624)
        scroll = W.QScrollArea(widgetResizable=True, frameShape=W.QFrame.NoFrame)
        scroll.setWidget(form)
        split.addWidget(scroll, 1)
        outer.addLayout(split, 1)
        self.status = label("", "", True)
        self.status.setAccessibleName("Status")
        self.reload_button = button("Reload", self.reload)
        self.reload_button.hide()
        self.delete_button = button("Delete", self.delete)
        self.save_button = button("Save", self.save)
        self.save_button.setToolTip("Save this template (Ctrl+S). Nothing is launched.")
        self.review = button("Review launch", self.review_launch, "primary")
        self.review.setToolTip("Save changes, then open New fleet to choose models and check capacity "
                               "(Ctrl+Return)")
        footer = row(self.status, self.reload_button, None, self.delete_button,
                     button("Close", self.reject), self.save_button, self.review)
        footer.setStretch(0, 1)
        outer.addLayout(footer)
        for keys, slot in (("Ctrl+S", self.save), ("Ctrl+N", lambda: self.new("parallel")),
                           ("Ctrl+Return", self.review_launch), ("Alt+Up", lambda: self.move_focused(-1)),
                           ("Alt+Down", lambda: self.move_focused(1)), ("F2", self.rename)):
            G.QShortcut(G.QKeySequence(keys), self, activated=slot)
        G.QShortcut(G.QKeySequence("Ctrl+G"), self, activated=self.focus_graph)
        W.QApplication.instance().focusChanged.connect(self.follow_focus)
        entries = self.refresh()
        if entries:
            self.open(entries[0]["id"])
        else:
            self.new("parallel", ask=False)

    # ------------------------------------------------------------ layout
    def _sidebar(self):
        panel = W.QFrame(objectName="templates")
        panel.setFixedWidth(260)
        layout = column(panel, 12, 8)
        self.new_button = W.QPushButton("New workflow")
        self.new_button.setCursor(Qt.PointingHandCursor)
        menu = W.QMenu(self.new_button)
        for kind, text in (("parallel", "Parallel  ·  two at once"),
                           ("sequence", "In sequence  ·  1 → 2 → 3"),
                           ("hybrid", "Hybrid  ·  1 + 2 → 3")):
            menu.addAction(text, lambda k=kind: self.new(k))
        self.new_button.setMenu(menu)
        layout.addLayout(row(label("TEMPLATES", "caption"), None))
        self.list = W.QListWidget(objectName="template-list")
        self.list.setAccessibleName("Workflow templates")
        self.list.currentRowChanged.connect(self.choose)
        layout.addWidget(self.list, 1)
        self.empty = label("No saved workflows yet. Save this draft to reuse it.", "muted", True)
        layout.addWidget(self.empty)
        self.rename_button = button("Rename…", self.rename)
        self.rename_button.setToolTip("Rename the saved template (F2)")
        layout.addLayout(row(self.new_button, self.rename_button))
        return panel

    def _form(self):
        layout = W.QVBoxLayout()
        layout.setSpacing(9)
        self.title = W.QLineEdit(maxLength=model.TITLE_LIMIT, placeholderText="Workflow name")
        self.title.setAccessibleName("Workflow name")
        self.title.setStyleSheet("font-size:17px; font-weight:700")
        self.title.textEdited.connect(self.edit_title)
        layout.addWidget(self.title)
        self.shape = label("", "caption")
        layout.addLayout(row(label("ASSIGNMENTS", "caption"), None, self.shape))
        self.preview = self.canvas = WorkflowCanvas()
        self.canvas.linkRequested.connect(self.link)
        self.canvas.clearRequested.connect(self.clear_needs)
        self.canvas.editRequested.connect(self.edit_node)
        self.canvas.selectionChanged.connect(self.highlight)
        self.canvas.notice.connect(lambda text, refused: self.say(text, RED if refused else MUTED))
        self.canvas.edgeSelected.connect(self.show_dependency)
        self.graph_scroll = W.QScrollArea(widgetResizable=True, frameShape=W.QFrame.NoFrame)
        self.graph_scroll.setObjectName("workflow-viewport")
        self.graph_scroll.setFocusPolicy(Qt.NoFocus)
        self.graph_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.graph_scroll.setWidget(self.canvas)
        layout.addWidget(self.graph_scroll)
        self.source = W.QComboBox()
        self.target = W.QComboBox()
        self.source.setAccessibleName("Patch source assignment")
        self.target.setAccessibleName("Waiting assignment")
        self.source.currentIndexChanged.connect(self.update_dependency_action)
        self.target.currentIndexChanged.connect(self.update_dependency_action)
        self.apply_link = button("Connect", self.apply_dependency)
        self.apply_link.setMinimumWidth(110)
        layout.addLayout(row(label("Pass patch from"), self.source, label("to"), self.target,
                             self.apply_link, None))
        self.link_help = label("", "muted", True)
        self.link_help.setAccessibleName("Dependency status")
        layout.addWidget(self.link_help)
        self.steps_box = W.QVBoxLayout()
        self.steps_box.setSpacing(6)
        layout.addLayout(self.steps_box)
        self.steps = []
        self.add_button = button("Add assignment", self.add_step)
        layout.addLayout(row(self.add_button, label(HINT, "muted", True)))
        layout.itemAt(layout.count() - 1).layout().setStretch(1, 1)
        layout.addWidget(label("LEAD AGENT", "caption"))
        self.prompt = W.QPlainTextEdit(objectName="code")
        self.prompt.setPlaceholderText("How should the lead verify the combined patches?")
        self.prompt.setAccessibleName("Lead prompt")
        self.prompt.setMinimumHeight(60)
        self.prompt.setTabChangesFocus(True)
        self.prompt.textChanged.connect(self.edit_prompt)
        layout.addWidget(self.prompt, 1)
        self.limit = W.QSpinBox(minimum=model.MIN_TURNS, maximum=model.MAX_TURNS, value=model.DEFAULT_TURNS)
        self.limit.setAccessibleName("Total model turns")
        self.limit.setMinimumWidth(92)
        self.limit.valueChanged.connect(self.edit_limits)
        self.minutes = W.QSpinBox(minimum=model.MIN_MINUTES, maximum=model.MAX_MINUTES,
                                  value=model.DEFAULT_MINUTES, suffix=" min")
        self.minutes.setAccessibleName("Shared deadline")
        self.minutes.setMinimumWidth(110)
        self.minutes.valueChanged.connect(self.edit_limits)
        layout.addLayout(row(label("Total model turns"), self.limit, None, label("Shared deadline"), self.minutes))
        self.split = label("", "muted", True)
        layout.addWidget(self.split)
        return layout

    # ------------------------------------------------------------ state
    def dirty(self):
        return self.template != (self.saved if self.saved is not None else self.draft_base)

    def refresh(self, select=None):
        try:
            entries = self.store.list()
        except (OSError, ValueError) as exc:
            entries = []
            self.say(str(exc), RED)
        self.entries = entries
        self.loading = True
        self.list.clear()
        for entry in entries:
            template = entry["template"]
            item = W.QListWidgetItem(template["title"])
            item.setData(Qt.UserRole, entry["id"])
            item.setToolTip(f"{model.SHAPE_NAMES[model.shape(template['needs'])]} · "
                            f"{len(template['children'])} assignments · {template['limit']} turns · "
                            f"{template['minutes']} min")
            self.list.addItem(item)
        target = select if select is not None else self.current
        ids = [entry["id"] for entry in entries]
        self.list.setCurrentRow(ids.index(target) if target in ids else -1)
        self.loading = False
        self.empty.setVisible(not entries)
        if self.store.problems:
            self.say(f"{len(self.store.problems)} template file(s) could not be read and are hidden.", PEACH)
        return entries

    def show_template(self):
        self.loading = True
        template = self.template
        if self.title.text() != template["title"]:
            self.title.setText(template["title"])
        if self.prompt.toPlainText() != template["prompt"]:
            self.prompt.setPlainText(template["prompt"])
        self.limit.setMinimum(max(model.MIN_TURNS, len(template["children"]) + 1))
        self.limit.setValue(template["limit"])
        self.minutes.setValue(template["minutes"])
        self.rebuild_steps()
        self.loading = False
        self.update_summary()

    def rebuild_steps(self):
        focus = next((step.index for step in self.steps if step.text.hasFocus()), None)
        for step in self.steps:
            self.steps_box.removeWidget(step)
            step.hide()
            step.setParent(None)
            step.deleteLater()
        self.steps = [Step(self, index) for index in range(len(self.template["children"]))]
        for step in self.steps:
            self.steps_box.addWidget(step)
            step.show_step(self.template)
        # Rebuilt rows would otherwise join the end of the focus chain.
        chain = [self.title, self.canvas]
        for step in self.steps:
            chain += [step.text, *step.after, step.up, step.down, step.remove]
        chain += [self.add_button, self.source, self.target, self.apply_link, self.prompt]
        for first, second in zip(chain, chain[1:]):
            W.QWidget.setTabOrder(first, second)
        if focus is not None and focus < len(self.steps):
            self.steps[focus].text.setFocus()

    def update_dependency_choices(self):
        count = len(self.template["children"])
        if self.target.count() == count:
            return
        for combo, default in ((self.source, 0), (self.target, 1)):
            with C.QSignalBlocker(combo):
                previous = combo.currentIndex()
                combo.clear()
                combo.addItems([f"Assignment {i + 1}" for i in range(count)])
                combo.setCurrentIndex(previous if 0 <= previous < count else default)

    def update_dependency_action(self, *_):
        need, child = self.source.currentIndex(), self.target.currentIndex()
        needs = self.template["needs"]
        if not (0 <= need < len(needs) and 0 <= child < len(needs)):
            return
        exists = need in needs[child]
        self.apply_link.setText("Remove link" if exists else "Connect")
        if need >= child:
            allowed = False
            message = "Choose a source assignment earlier than the waiting assignment."
        else:
            _, _, allowed, message = link_state(needs, need, child)
        self.apply_link.setEnabled(allowed)
        self.link_help.setText(message)

    def apply_dependency(self):
        if self.apply_link.isEnabled():
            self.link(self.target.currentIndex(), self.source.currentIndex())

    def show_dependency(self, child, need):
        self.target.setCurrentIndex(child)
        self.source.setCurrentIndex(need)

    def highlight(self, index):
        """Mark the assignment row that matches the graph selection."""
        if index != NONE and self.canvas.hasFocus():
            boxes, lead = self.canvas.nodes()
            box = lead if index == LEAD else boxes[index]
            self.graph_scroll.ensureVisible(int(box.center().x()), int(box.center().y()),
                                            int(box.width() / 2) + 8, 0)
        for step in self.steps:
            current = step.index == index
            if step.property("current") != current:
                step.setProperty("current", current)
                step.style().unpolish(step)
                step.style().polish(step)

    def follow_focus(self, old, new):
        """Select the graph node for the assignment or lead field that gains focus."""
        try:
            if new is None or new is self.canvas or not self.isAncestorOf(new):
                return
        except RuntimeError:     # the dialog was already destroyed
            return
        index = next((step.index for step in self.steps if step.isAncestorOf(new)), None)
        if index is None and new is self.prompt:
            index = LEAD
        if index is not None:
            self.canvas.select(index, emit=False)
            self.highlight(index)

    def update_summary(self):
        template = self.template
        count = len(template["children"])
        for step in self.steps:
            step.show_step(template)
        self.add_button.setEnabled(count < model.MAX_ASSIGNMENTS)
        self.limit.setMinimum(max(model.MIN_TURNS, count + 1))
        self.shape.setText(model.SHAPE_NAMES[model.shape(template["needs"])].upper())
        self.preview.show_steps(template["children"], template["needs"])
        self.update_dependency_choices()
        self.update_dependency_action()
        self.graph_scroll.setFixedHeight(self.canvas.minimumHeight() +
                                         self.graph_scroll.horizontalScrollBar().sizeHint().height())
        self.form.setMinimumHeight(max(624, self.form.layout().minimumSize().height()))
        self.highlight(self.canvas.selected)
        share, extra = divmod(template["limit"], count + 1)
        level = model.depths(template["needs"])
        waves = max(level) + 1
        start = sum(1 for depth in level if depth == 0)
        self.split.setText(f"{share} turns per assignment · {share + extra} for lead review · "
                           f"{start} VM{'s' if start != 1 else ''} start{'s' if start == 1 else ''} first"
                           + (f", {waves} stages" if waves > 1 else "")
                           + f" · all finish within {template['minutes']} min")
        self.delete_button.setEnabled(self.current is not None)
        self.rename_button.setEnabled(self.current is not None)
        label_text = "Save" if self.current is not None else "Save as new"
        self.save_button.setText(label_text + (" •" if self.dirty() else ""))

    def say(self, text, color=MUTED):
        self.status.setText(text)
        self.status.setStyleSheet(f"color:{color}")

    def confirm_discard(self):
        answer = W.QMessageBox.question(self, "Discard changes?",
                                        "This workflow has unsaved changes. Discard them?",
                                        W.QMessageBox.Discard | W.QMessageBox.Cancel, W.QMessageBox.Cancel)
        return answer == W.QMessageBox.Discard

    def confirm_delete(self, title):
        answer = W.QMessageBox.question(self, "Delete workflow?",
                                        f"Delete “{title}”? Running fleets are not affected.",
                                        W.QMessageBox.Yes | W.QMessageBox.Cancel, W.QMessageBox.Cancel)
        return answer == W.QMessageBox.Yes

    def ask_title(self, current):
        text, ok = W.QInputDialog.getText(self, "Rename workflow", "Name", W.QLineEdit.Normal, current)
        return text if ok else None

    # ------------------------------------------------------------ navigation
    def choose(self, row_index):
        if self.loading:
            return
        item = self.list.item(row_index)
        target = item.data(Qt.UserRole) if item else None
        if target == self.current:
            return
        if target is None or not self.open(target):
            self.loading = True
            ids = [entry["id"] for entry in self.entries]
            self.list.setCurrentRow(ids.index(self.current) if self.current in ids else -1)
            self.loading = False

    def open(self, template_id, ask=True):
        if ask and self.dirty() and not self.confirm_discard():
            return False
        try:
            template, stamp = self.store.read(template_id)
        except (OSError, ValueError) as exc:
            self.say(str(exc), RED)
            self.refresh()
            return False
        self.current, self.stamp, self.saved = template_id, stamp, model.copy(template)
        self.template = model.copy(template)
        self.canvas.reset_interaction()
        self.reload_button.hide()
        self.show_template()
        self.refresh(template_id)
        if not self.store.problems:
            self.say("Saved templates prefill New fleet. Models and keys are chosen at launch.")
        return True

    def draft(self, workflow):
        """Show a planner proposal as an unsaved draft, separate from existing templates."""
        proposed = model.normalize(workflow)
        self.new(ask=False)
        self.template = proposed
        self.show_template()
        self.say("Review the proposed assignments and dependencies. This draft has not been saved.", MINT)

    def new(self, kind="parallel", ask=True):
        if ask and self.dirty() and not self.confirm_discard():
            return False
        self.current = self.stamp = self.saved = None
        self.template = model.blank(kind)
        self.draft_base = model.copy(self.template)
        self.canvas.reset_interaction()
        self.reload_button.hide()
        self.loading = True
        self.list.setCurrentRow(-1)
        self.loading = False
        self.show_template()
        self.say(f"New {model.SHAPE_NAMES[kind].lower()} workflow. Name it and save to reuse it.")
        self.title.setFocus()
        return True

    def reload(self):
        if self.current is None:
            return
        target = self.current
        if not self.open(target, ask=False):
            self.new("parallel", ask=False)
            self.say("That workflow was deleted elsewhere.", PEACH)

    # ------------------------------------------------------------ edits
    def edited(self):
        if not self.loading:
            self.update_summary()

    def edit_title(self, text):
        self.template["title"] = text
        self.edited()

    def edit_prompt(self):
        if not self.loading:
            self.template["prompt"] = self.prompt.toPlainText()
            self.edited()

    def edit_limits(self):
        if not self.loading:
            self.template["limit"], self.template["minutes"] = self.limit.value(), self.minutes.value()
            self.edited()

    def edit_child(self, index, text):
        self.template["children"][index] = text
        self.edited()

    def toggle(self, child, need):
        try:
            model.toggle_need(self.template, child, need)
        except ValueError as exc:
            self.say(str(exc), RED)
        self.update_summary()

    def link(self, child, need):
        """Toggle one dependency from the graph and report the result."""
        try:
            added = model.toggle_need(self.template, child, need)
        except ValueError as exc:
            self.say(str(exc), RED)
            return
        self.update_summary()
        self.say(f"Assignment {child + 1} now continues assignment {need + 1}’s patch." if added else
                 f"Assignment {child + 1} no longer waits for assignment {need + 1}.")

    def clear_needs(self, child):
        if not self.template["needs"][child]:
            return
        for need in self.template["needs"][child][:]:
            model.toggle_need(self.template, child, need)
        self.update_summary()
        self.say(f"Assignment {child + 1} now starts from HEAD.")

    def edit_node(self, index):
        if index == LEAD:
            self.prompt.setFocus(Qt.OtherFocusReason)
        elif 0 <= index < len(self.steps):
            field = self.steps[index].text
            field.setFocus(Qt.OtherFocusReason)
            field.selectAll()

    def focus_graph(self):
        if self.canvas.selected == NONE:
            self.canvas.select(0)
        self.canvas.setFocus(Qt.ShortcutFocusReason)
        self.highlight(self.canvas.selected)

    def add_step(self):
        try:
            model.add_step(self.template)
        except ValueError as exc:
            self.say(str(exc), RED)
            return
        self.rebuild_steps()
        self.update_summary()
        self.steps[-1].text.setFocus()

    def remove_step(self, index):
        try:
            model.remove_step(self.template, index)
        except ValueError as exc:
            self.say(str(exc), RED)
            return
        self.rebuild_steps()
        self.update_summary()

    def move(self, index, delta):
        target = model.move_step(self.template, index, delta)
        if target == index:
            return
        self.rebuild_steps()
        self.update_summary()
        self.steps[target].text.setFocus()

    def move_focused(self, delta):
        if self.canvas.hasFocus():
            index = self.canvas.selected
            if index >= 0:
                target = model.move_step(self.template, index, delta)
                if target != index:
                    self.rebuild_steps()
                    self.update_summary()
                    self.canvas.select(target)
                    self.canvas.setFocus()
            return
        for step in self.steps:
            if step.isAncestorOf(W.QApplication.focusWidget() or self):
                self.move(step.index, delta)
                return

    # ------------------------------------------------------------ persistence
    def problem(self, exc):
        self.say(str(exc), RED)
        self.reload_button.setVisible(isinstance(exc, model.Conflict) and self.current is not None)

    def save(self):
        try:
            clean = model.normalize(self.template)
            if self.current is None:
                self.current, self.stamp = self.store.create(clean)
            else:
                self.stamp = self.store.save(self.current, clean, self.stamp)
        except (OSError, ValueError) as exc:
            self.problem(exc)
            return False
        self.template, self.saved = model.copy(clean), model.copy(clean)
        self.reload_button.hide()
        self.show_template()
        self.refresh(self.current)
        self.say(f"Saved “{clean['title']}”. Nothing was launched.", MINT)
        return True

    def rename(self):
        if self.current is None:
            self.title.setFocus()
            self.title.selectAll()
            return
        title = self.ask_title(self.saved["title"])
        if title is None or title.strip() == self.saved["title"]:
            return
        try:
            title, self.stamp = self.store.rename(self.current, title, self.stamp)
        except (OSError, ValueError) as exc:
            self.problem(exc)
            return
        self.saved["title"] = self.template["title"] = title
        self.show_template()
        self.refresh(self.current)
        self.say(f"Renamed to “{title}”.", MINT)

    def delete(self):
        if self.current is None:
            return
        title = self.saved["title"]
        if not self.confirm_delete(title):
            return
        try:
            self.store.delete(self.current, self.stamp)
        except (OSError, ValueError) as exc:
            self.problem(exc)
            return
        self.current = self.stamp = self.saved = None
        entries = self.refresh()
        if entries:
            self.open(entries[0]["id"], ask=False)
        else:
            self.new("parallel", ask=False)
        self.say(f"Deleted “{title}”.", MINT)

    def review_launch(self):
        if self.dirty() or self.current is None:
            if not self.save():
                return
        self.workflow = model.copy(self.saved)
        self.accept()

    def reject(self):
        if self.dirty() and not self.confirm_discard():
            return
        super().reject()

    def done(self, result):
        try:
            W.QApplication.instance().focusChanged.disconnect(self.follow_focus)
        except (RuntimeError, TypeError):
            pass
        super().done(result)

