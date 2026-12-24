"""Offscreen tests for the editable agent workflow graph and its editor integration."""
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

try:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QContextMenuEvent
    from PySide6.QtTest import QTest
    from kazeni.mission_ui import application
    from kazeni.agent_workflow_editor import WorkflowEditor
    from kazeni.workflow_canvas import LEAD, NONE, WorkflowCanvas, describe, link_state
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    WorkflowEditor = None

from kazeni import agent_workflows as model


@unittest.skipIf(WorkflowEditor is None, "PySide6 is not installed")
class LinkRulesTest(unittest.TestCase):
    def test_link_is_oriented_earlier_to_later(self):
        self.assertEqual(link_state([[], [], []], 2, 0)[:3], (2, 0, True))
        self.assertEqual(link_state([[], [], []], 0, 2)[:3], (2, 0, True))

    def test_removing_is_allowed_and_forks_are_refused(self):
        child, need, allowed, message = link_state([[], [0], []], 1, 0)
        self.assertEqual((child, need, allowed), (1, 0, True))
        self.assertIn("HEAD", message)
        child, need, allowed, message = link_state([[], [0], []], 0, 2)
        self.assertFalse(allowed)
        self.assertIn("already feeds assignment 2", message)
        self.assertFalse(link_state([[], []], 1, 1)[2])
        self.assertFalse(link_state([[], []], 0, 5)[2])

    def test_description_names_every_node(self):
        text = describe(["Fix", "", "Docs"], [[], [], [0, 1]])
        self.assertIn("Assignment 1, Fix, starts from HEAD.", text)
        self.assertIn("Assignment 2, untitled", text)
        self.assertIn("Assignment 3, Docs, waits for 1 and 2.", text)
        self.assertIn("Lead reviews the patch of assignment 3.", text)
        self.assertIn("patches of assignments 1 and 2", describe(["a", "b"], [[], []]))


@unittest.skipIf(WorkflowEditor is None, "PySide6 is not installed")
class CanvasTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        self.canvas = WorkflowCanvas()
        self.canvas.resize(720, 190)
        self.canvas.show_steps(["One", "Two", "Three"], [[], [], []])
        self.canvas.show()
        self.app.processEvents()
        self.links, self.notices, self.edits, self.clears = [], [], [], []
        self.canvas.linkRequested.connect(lambda c, n: self.links.append((c, n)))
        self.canvas.notice.connect(lambda text, refused: self.notices.append((text, refused)))
        self.canvas.editRequested.connect(self.edits.append)
        self.canvas.clearRequested.connect(self.clears.append)
        self.canvas.setFocus()

    def tearDown(self):
        self.canvas.close()
        self.canvas.deleteLater()
        self.app.processEvents()

    def centre(self, index):
        boxes, lead = self.canvas.nodes()
        return (lead if index == LEAD else boxes[index]).center().toPoint()

    def test_nodes_are_legible_and_do_not_overlap(self):
        for size, needs in (((420, 150), [[], [0], [1]]), ((720, 190), [[], [], []]),
                            ((1040, 260), [[], [], [0, 1]])):
            self.canvas.resize(*size)
            self.canvas.show_steps(["a", "b", "c"], needs)
            boxes, lead = self.canvas.nodes()
            rects = boxes + [lead]
            for rect in rects:
                self.assertGreaterEqual(rect.width(), 96)
                self.assertGreaterEqual(rect.height(), 40)
                self.assertTrue(self.canvas.rect().contains(rect.toRect()), (size, rect))
            for i, first in enumerate(rects):
                for second in rects[i + 1:]:
                    self.assertFalse(first.intersects(second), (size, needs))
            # Each dependency is drawn left to right toward the waiting assignment.
            for child, need in ((c, n) for c, entry in enumerate(needs) for n in entry):
                self.assertLess(boxes[need].right(), boxes[child].left())
        self.canvas.grab()   # paints without error

    def test_keyboard_selection_link_and_edit(self):
        canvas = self.canvas
        QTest.keyClick(canvas, Qt.Key_Right)
        self.assertEqual(canvas.selected, 0)
        QTest.keyClick(canvas, Qt.Key_End)
        self.assertEqual(canvas.selected, LEAD)
        QTest.keyClick(canvas, Qt.Key_Home)
        QTest.keyClick(canvas, Qt.Key_Space)
        self.assertEqual(canvas.link_from, 0)
        self.assertIn("Linking from assignment 1", canvas.accessibleDescription())
        QTest.keyClick(canvas, Qt.Key_Down)
        QTest.keyClick(canvas, Qt.Key_Down)
        QTest.keyClick(canvas, Qt.Key_Space)
        self.assertEqual(self.links, [(2, 0)])
        self.assertIsNone(canvas.link_from)
        QTest.keyClick(canvas, Qt.Key_2)
        self.assertEqual(self.links, [(2, 0), (2, 1)])
        QTest.keyClick(canvas, Qt.Key_Return)
        self.assertEqual(self.edits, [2])
        QTest.keyClick(canvas, Qt.Key_Space)
        QTest.keyClick(canvas, Qt.Key_Escape)
        self.assertIsNone(canvas.link_from)

    def test_keyboard_refusals_explain(self):
        canvas = self.canvas
        canvas.select(0)
        QTest.keyClick(canvas, Qt.Key_2)
        self.assertEqual(self.links, [])
        self.assertTrue(self.notices[-1][1])
        self.assertIn("earlier", self.notices[-1][0])
        canvas.show_steps(["a", "b", "c"], [[], [0], []])
        canvas.select(2)
        QTest.keyClick(canvas, Qt.Key_1)
        self.assertEqual(self.links, [])
        self.assertIn("already feeds", self.notices[-1][0])
        QTest.keyClick(canvas, Qt.Key_3)
        self.assertIn("itself", self.notices[-1][0])

    def test_delete_clears_node_or_selected_edge(self):
        canvas = self.canvas
        canvas.show_steps(["a", "b", "c"], [[], [0], []])
        canvas.select(1)
        QTest.keyClick(canvas, Qt.Key_Delete)
        self.assertEqual(self.clears, [1])
        # Click the middle of the arrow from 1 to 2.
        path = next(path for child, need, path, _ in canvas.edges() if (child, need) == (1, 0))
        QTest.mouseClick(canvas, Qt.LeftButton, Qt.NoModifier, path.pointAtPercent(0.5).toPoint())
        self.assertEqual(canvas.edge, (1, 0))
        self.assertEqual(canvas.selected, NONE)
        QTest.keyClick(canvas, Qt.Key_Backspace)
        self.assertEqual(self.links, [(1, 0)])
        self.assertIsNone(canvas.edge)

    def test_drag_links_and_click_selects(self):
        canvas = self.canvas
        QTest.mouseClick(canvas, Qt.LeftButton, Qt.NoModifier, self.centre(1))
        self.assertEqual(canvas.selected, 1)
        self.assertTrue(canvas.hasFocus())
        start, end = self.centre(2), self.centre(0)
        QTest.mousePress(canvas, Qt.LeftButton, Qt.NoModifier, start)
        for step in range(1, 6):
            QTest.mouseMove(canvas, start + (end - start) * step / 5)
        self.assertIsNotNone(canvas.drag)
        canvas.grab()
        QTest.mouseRelease(canvas, Qt.LeftButton, Qt.NoModifier, end)
        self.assertEqual(self.links, [(2, 0)])
        self.assertIsNone(canvas.drag)
        QTest.mouseDClick(canvas, Qt.LeftButton, Qt.NoModifier, self.centre(LEAD))
        self.assertEqual(self.edits[-1], LEAD)

    def test_hover_shows_full_card_text(self):
        self.canvas.show_steps(["A very long assignment title that is elided", "b"], [[], [0]])
        QTest.mouseMove(self.canvas, self.centre(0))
        self.assertIn("A very long assignment title that is elided", self.canvas.toolTip())
        QTest.mouseMove(self.canvas, self.centre(1))
        self.assertIn("Continues 1", self.canvas.toolTip())
        QTest.mouseMove(self.canvas, QPoint(3, 3))
        self.assertEqual(self.canvas.toolTip(), WorkflowCanvas.TIP)

    def test_selection_survives_removal(self):
        self.canvas.select(2)
        self.canvas.show_steps(["a", "b"], [[], []])
        self.assertEqual(self.canvas.selected, 1)


@unittest.skipIf(WorkflowEditor is None, "PySide6 is not installed")
class EditorGraphTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.mission = types.SimpleNamespace(_owner=types.SimpleNamespace(tasks=Path(self.temp.name)),
                                             repo=Path("/projects/demo"))
        self.store = model.Templates(self.mission)
        self.editor = WorkflowEditor(None, self.mission)
        self.editor.resize(1280, 672)
        self.editor.show()
        self.app.processEvents()

    def tearDown(self):
        self.editor.saved = self.editor.template
        self.editor.close()
        self.editor.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def test_graph_edits_persist_through_the_model(self):
        editor = self.editor
        editor.new("parallel", ask=False)
        editor.add_step()
        canvas = editor.canvas
        self.assertIs(editor.preview, canvas)
        # Adding focuses the new row, which selects its node.
        self.assertEqual(canvas.selected, 2)
        editor.focus_graph()
        self.assertTrue(canvas.hasFocus())
        self.assertEqual(canvas.selected, 2)
        canvas.select(2)
        QTest.keyClick(canvas, Qt.Key_1)
        QTest.keyClick(canvas, Qt.Key_2)
        self.assertEqual(editor.template["needs"], [[], [], [0, 1]])
        self.assertEqual(editor.shape.text(), "HYBRID")
        self.assertTrue(editor.steps[2].after[0].isChecked())
        self.assertIn("continues assignment 2", editor.status.text())
        # A fork is refused with the same message as the model, and nothing changes.
        canvas.select(1)
        QTest.keyClick(canvas, Qt.Key_1)
        self.assertEqual(editor.template["needs"], [[], [], [0, 1]])
        self.assertIn("already feeds", editor.status.text())
        canvas.select(2)
        QTest.keyClick(canvas, Qt.Key_Delete)
        self.assertEqual(editor.template["needs"], [[], [], []])
        self.assertIn("starts from HEAD", editor.status.text())
        canvas.request(1, 0)
        self.assertEqual(editor.template["needs"], [[], [0], []])
        editor.edit_title("Graph built")
        for i in range(3):
            editor.edit_child(i, f"task {i + 1}")
        editor.prompt.setPlainText("Check it")
        self.assertTrue(editor.save())
        stored, _ = self.store.read(editor.current)
        self.assertEqual(stored["needs"], [[], [0], []])
        model.validate_needs(stored["needs"], 3)

    def test_selection_and_editing_sync_with_rows(self):
        editor = self.editor
        editor.new("sequence", ask=False)
        canvas = editor.canvas
        canvas.setFocus()
        canvas.select(1)
        self.assertTrue(editor.steps[1].property("current"))
        self.assertFalse(editor.steps[0].property("current"))
        QTest.keyClick(canvas, Qt.Key_Return)
        self.assertTrue(editor.steps[1].text.hasFocus())
        editor.steps[2].text.setFocus()
        self.app.processEvents()
        self.assertEqual(canvas.selected, 2)
        self.assertTrue(editor.steps[2].property("current"))
        editor.prompt.setFocus()
        self.app.processEvents()
        self.assertEqual(canvas.selected, LEAD)
        canvas.setFocus()
        QTest.keyClick(canvas, Qt.Key_Return)
        self.assertTrue(editor.prompt.hasFocus())

    def test_alt_arrows_move_selected_node(self):
        editor = self.editor
        editor.new("sequence", ask=False)
        for i in range(3):
            editor.edit_child(i, f"task {i + 1}")
        editor.focus_graph()
        editor.canvas.select(2)
        QTest.keyClick(editor.canvas, Qt.Key_Up, Qt.AltModifier)
        self.assertEqual(editor.template["children"], ["task 1", "task 3", "task 2"])
        # Task 3 loses its now-later input; task 2 keeps waiting for task 1.
        self.assertEqual(editor.template["needs"], [[], [], [0]])
        self.assertEqual(editor.canvas.selected, 1)
        self.assertTrue(editor.canvas.hasFocus())

    def test_tab_order_runs_graph_then_rows(self):
        editor = self.editor
        editor.new("parallel", ask=False)
        self.app.processEvents()   # let the replaced rows be deleted, as between key presses
        editor.activateWindow()
        editor.title.setFocus(Qt.TabFocusReason)
        QTest.keyClick(editor.title, Qt.Key_Tab)
        self.assertTrue(editor.canvas.hasFocus())
        self.assertEqual(editor.canvas.selected, 0)   # Tab into the graph selects the first card
        QTest.keyClick(editor.canvas, Qt.Key_Tab)
        self.assertTrue(editor.steps[0].text.hasFocus())
        self.assertIs(editor.canvas.nextInFocusChain(), editor.steps[0].text)
        editor.add_step()
        self.assertIs(editor.steps[-1].remove.nextInFocusChain(), editor.add_button)

    def test_graph_fits_short_laptop_window(self):
        editor = self.editor
        boxes, lead = editor.canvas.nodes()
        self.assertGreaterEqual(editor.canvas.height(), 150)
        self.assertLessEqual(editor.canvas.height(), 260)
        for rect in boxes + [lead]:
            self.assertTrue(editor.canvas.rect().contains(rect.toRect()))
        self.assertTrue(editor.review.isVisible())
        self.assertLessEqual(editor.review.mapTo(editor, QPoint(0, editor.review.height())).y(),
                             editor.height())

    def test_context_menu_offers_valid_links(self):
        editor = self.editor
        editor.new("sequence", ask=False)
        menu = editor.canvas.context_menu(2)
        actions = [(a.text(), a.isChecked(), a.isEnabled()) for a in menu.actions() if a.text()]
        self.assertIn(("Wait for assignment 2", True, True), actions)
        self.assertIn(("Wait for assignment 1", False, False), actions)
        self.assertIn(("Start from HEAD", False, True), actions)
        shown = []
        editor.canvas.select(2)
        with patch.object(WorkflowCanvas, "context_menu",
                          lambda canvas, index: shown.append(index) or types.SimpleNamespace(exec=lambda pos: None)):
            editor.canvas.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Keyboard, QPoint(1, 1)))
        self.assertEqual(shown, [2])



if __name__ == "__main__":
    unittest.main()
