"""Offscreen agent workflow editor: list, edit, save, rename, delete and review launch."""
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

try:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QPainterPathStroker
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QDialog
    from kazeni.mission_ui import application
    from kazeni.agent_workflow_editor import WorkflowEditor
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    WorkflowEditor = None

from kazeni import agent_workflows as model


def sample(**changes):
    template = {"title": "Fix and verify", "prompt": "Run the tests on the combined patch.",
                "children": ["Fix the parser", "Add regression tests", "Update docs"],
                "needs": [[], [], [0, 1]], "limit": 24, "minutes": 30}
    template.update(changes)
    return template


@unittest.skipIf(WorkflowEditor is None, "PySide6 is not installed")
class EditorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        tasks = Path(self.temp.name)
        self.mission = types.SimpleNamespace(_owner=types.SimpleNamespace(tasks=tasks),
                                             repo=Path("/projects/demo"))
        self.store = model.Templates(self.mission)
        self.editors = []

    def tearDown(self):
        for editor in self.editors:
            editor.saved = editor.template
            editor.close()
            editor.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def editor(self):
        editor = WorkflowEditor(None, self.mission)
        self.editors.append(editor)
        editor.show()
        self.app.processEvents()
        return editor

    def type_into(self, widget, text):
        widget.setFocus()
        widget.selectAll() if hasattr(widget, "selectAll") else None
        QTest.keyClicks(widget, text)

    def test_starts_with_new_draft_and_saves_without_launching(self):
        editor = self.editor()
        self.assertIsNone(editor.current)
        self.assertEqual(editor.shape.text(), "PARALLEL")
        self.assertEqual(len(editor.steps), 2)
        self.assertTrue(editor.empty.isVisible())
        self.assertEqual((editor.limit.value(), editor.minutes.value()), (24, 30))
        self.assertEqual((editor.limit.minimum(), editor.limit.maximum()), (4, 40))
        self.assertEqual((editor.minutes.minimum(), editor.minutes.maximum()), (1, 60))
        self.assertFalse(editor.save())
        self.assertIn("title", editor.status.text().lower())
        self.type_into(editor.title, "Docs pass")
        self.type_into(editor.steps[0].text, "Edit README ")
        self.type_into(editor.steps[1].text, "Edit install guide")
        editor.prompt.setPlainText("Check links")
        editor.minutes.setValue(20)
        self.assertTrue(editor.dirty())
        self.assertTrue(editor.save_button.text().endswith("•"))
        QTest.keyClick(editor, Qt.Key_S, Qt.ControlModifier)
        self.assertFalse(editor.dirty())
        self.assertIsNotNone(editor.current)
        self.assertIn("Nothing was launched", editor.status.text())
        stored, _ = self.store.read(editor.current)
        self.assertEqual(stored, {"title": "Docs pass", "prompt": "Check links",
                                  "children": ["Edit README", "Edit install guide"], "needs": [[], []],
                                  "limit": 24, "minutes": 20})
        self.assertEqual(editor.list.count(), 1)
        self.assertEqual(editor.list.currentItem().text(), "Docs pass")
        # Closing after a save neither prompts nor reports a workflow.
        with patch.object(editor, "confirm_discard", side_effect=AssertionError("asked")):
            editor.reject()
        self.assertEqual(editor.result(), QDialog.Rejected)
        self.assertIsNone(editor.workflow)

    def test_dependency_chips_block_forks_and_moves_remap(self):
        editor = self.editor()
        editor.new("sequence", ask=False)
        self.assertEqual(editor.shape.text(), "IN SEQUENCE")
        self.assertEqual(editor.template["needs"], [[], [0], [1]])
        third = editor.steps[2]
        self.assertTrue(third.after[1].isChecked())
        self.assertFalse(third.after[0].isEnabled())
        self.assertIn("already feeds", third.after[0].toolTip())
        editor.steps[1].after[0].click()   # 2 no longer waits for 1
        self.assertEqual(editor.template["needs"], [[], [], [1]])
        self.assertTrue(editor.steps[2].after[0].isEnabled())
        editor.steps[2].after[0].click()   # 3 joins 1 and 2
        self.assertEqual(editor.template["needs"], [[], [], [0, 1]])
        self.assertEqual(editor.shape.text(), "HYBRID")
        self.assertFalse(editor.steps[1].after[0].isEnabled())
        self.assertTrue(editor.add_button.isEnabled())
        for i, step in enumerate(editor.steps):
            step.text.setText(f"task {i + 1}")
            editor.edit_child(i, step.text.text())
        editor.steps[2].up.click()
        self.assertEqual(editor.template["children"], ["task 1", "task 3", "task 2"])
        # The join keeps its input that is still earlier and drops the one now later.
        self.assertEqual(editor.template["needs"], [[], [0], []])
        self.assertEqual(editor.steps[1].text.text(), "task 3")
        self.assertTrue(editor.steps[1].text.hasFocus())
        QTest.keyClick(editor.steps[1].text, Qt.Key_Down, Qt.AltModifier)
        self.assertEqual(editor.template["children"], ["task 1", "task 2", "task 3"])
        self.assertEqual(editor.template["needs"], [[], [], [0]])
        editor.steps[0].remove.click()
        self.assertEqual(len(editor.steps), 2)
        self.assertFalse(editor.steps[0].remove.isEnabled())
        editor.add_button.click()
        self.assertEqual(len(editor.steps), 3)
        self.assertEqual(editor.template["needs"], [[], [], []])
        model.validate_needs(editor.template["needs"], 3)
        for count in range(4, 7):
            editor.add_button.click()
            self.assertEqual(len(editor.steps), count)
        self.assertFalse(editor.add_button.isEnabled())
        self.assertEqual(editor.limit.minimum(), 7)
        editor.steps[5].after[4].click()
        self.assertEqual(editor.template["needs"][-1], [4])

    def test_dependency_controls_remove_selected_edge_and_explain_forks(self):
        editor = self.editor()
        editor.new("hybrid", ask=False)
        canvas = editor.canvas
        path = next(path for child, need, path, _ in canvas.edges() if (child, need) == (2, 1))
        QTest.mouseClick(canvas, Qt.LeftButton, Qt.NoModifier, path.pointAtPercent(0.5).toPoint())
        self.assertEqual((editor.source.currentIndex(), editor.target.currentIndex()), (1, 2))
        self.assertIn("still wait for 1", editor.link_help.text())
        editor.apply_link.setFocus()
        QTest.keyClick(editor.apply_link, Qt.Key_Space)
        self.assertEqual(editor.template["needs"], [[], [], [0]])
        self.assertTrue(editor.dirty())

        editor.target.setCurrentIndex(1)
        editor.source.setCurrentIndex(0)
        self.assertFalse(editor.apply_link.isEnabled())
        self.assertIn("already feeds assignment 3", editor.link_help.text())
        editor.target.setCurrentIndex(2)
        editor.source.setCurrentIndex(1)
        self.assertEqual(editor.apply_link.text(), "Connect")
        self.assertTrue(editor.apply_link.isEnabled())
        editor.apply_link.click()
        self.assertEqual(editor.template["needs"], [[], [], [0, 1]])
        self.assertFalse(editor.dirty())

    def test_link_that_skips_a_stage_runs_around_intermediate_cards(self):
        editor = self.editor()
        editor.draft(sample(children=["Prepare", "Review", "Check", "Combine"],
                            needs=[[], [0], [], [1, 2]]))
        boxes, _ = editor.canvas.nodes()
        path = next(path for child, need, path, _ in editor.canvas.edges() if (child, need) == (3, 2))
        self.assertFalse(QPainterPathStroker().createStroke(path).intersects(boxes[1]))

    def test_six_stage_graph_scrolls_without_widening_assignment_form(self):
        editor = self.editor()
        editor.resize(900, 600)
        editor.draft(sample(children=[f"Task {i}" for i in range(1, 7)],
                            needs=[[], [0], [1], [2], [3], [4]]))
        self.app.processEvents()
        scrollbar = editor.graph_scroll.horizontalScrollBar()
        self.assertGreater(scrollbar.maximum(), 0)
        self.assertLess(editor.form.width(), editor.canvas.width())
        editor.focus_graph()
        QTest.keyClick(editor.canvas, Qt.Key_End)
        _, lead = editor.canvas.nodes()
        self.assertGreater(scrollbar.value(), 0)
        self.assertLessEqual(lead.right(), scrollbar.value() + editor.graph_scroll.viewport().width())
        self.assertTrue(editor.review.isVisible())

    def test_list_switches_with_discard_prompt_and_rename_delete(self):
        first, _ = self.store.create(sample())
        second, _ = self.store.create(sample(title="Another", children=["a", "b"], needs=[[], [0]]))
        editor = self.editor()
        self.assertEqual([editor.list.item(i).text() for i in range(editor.list.count())],
                         ["Another", "Fix and verify"])
        self.assertEqual(editor.current, second)
        self.assertEqual(editor.shape.text(), "IN SEQUENCE")
        editor.limit.setValue(10)
        with patch.object(editor, "confirm_discard", return_value=False):
            editor.list.setCurrentRow(1)
        self.assertEqual(editor.current, second)
        self.assertEqual(editor.list.currentRow(), 0)
        self.assertEqual(editor.limit.value(), 10)
        with patch.object(editor, "confirm_discard", return_value=True):
            editor.list.setCurrentRow(1)
        self.assertEqual(editor.current, first)
        self.assertEqual(editor.shape.text(), "HYBRID")
        self.assertEqual(self.store.read(second)[0]["limit"], 24)
        editor.prompt.setPlainText("Unsaved lead change")
        with patch.object(editor, "ask_title", return_value="Zed workflow"):
            editor.rename()
        self.assertEqual(self.store.read(first)[0]["title"], "Zed workflow")
        self.assertEqual(self.store.read(first)[0]["prompt"], sample()["prompt"])
        self.assertEqual(editor.title.text(), "Zed workflow")
        self.assertTrue(editor.dirty())
        self.assertEqual(editor.list.currentItem().text(), "Zed workflow")
        with patch.object(editor, "ask_title", return_value="another"):
            editor.rename()
        self.assertIn("already exists", editor.status.text())
        with patch.object(editor, "confirm_delete", return_value=False):
            editor.delete()
        self.assertEqual(len(self.store.list()), 2)
        with patch.object(editor, "confirm_delete", return_value=True):
            editor.delete()
        self.assertEqual([entry["id"] for entry in self.store.list()], [second])
        self.assertEqual(editor.current, second)
        self.assertIn("Deleted", editor.status.text())

    def test_conflict_offers_reload(self):
        template_id, stamp = self.store.create(sample())
        editor = self.editor()
        self.store.save(template_id, sample(minutes=5), stamp)
        editor.limit.setValue(12)
        self.assertFalse(editor.save())
        self.assertIn("changed elsewhere", editor.status.text())
        self.assertTrue(editor.reload_button.isVisibleTo(editor))
        editor.reload_button.click()
        self.assertEqual((editor.minutes.value(), editor.limit.value()), (5, 24))
        self.assertFalse(editor.dirty())
        self.assertFalse(editor.reload_button.isVisibleTo(editor))

    def test_review_launch_saves_and_reports_workflow(self):
        template_id, _ = self.store.create(sample())
        editor = self.editor()
        editor.minutes.setValue(45)
        editor.review.click()
        self.assertEqual(editor.result(), QDialog.Accepted)
        self.assertEqual(editor.workflow, sample(minutes=45))
        self.assertEqual(set(editor.workflow), set(model.KEYS))
        self.assertEqual(self.store.read(template_id)[0]["minutes"], 45)

    def test_review_launch_refuses_invalid_and_credentials(self):
        editor = self.editor()
        editor.title.setText("Keyed")
        editor.edit_title("Keyed")
        editor.prompt.setPlainText("Use sk-ant-api03-abcdefghijklmnopqrstuvwxyz")
        for i, step in enumerate(editor.steps):
            editor.edit_child(i, f"task {i}")
        editor.review.click()
        self.assertIsNone(editor.workflow)
        self.assertNotEqual(editor.result(), QDialog.Accepted)
        self.assertIn("credential", editor.status.text())
        self.assertEqual(self.store.list(), [])

    def test_unsaved_close_asks(self):
        editor = self.editor()
        editor.edit_title("Draft")
        with patch.object(editor, "confirm_discard", return_value=False) as ask:
            editor.reject()
        ask.assert_called_once()
        self.assertTrue(editor.isVisible())
        with patch.object(editor, "confirm_discard", return_value=True):
            editor.close()
        self.assertFalse(editor.isVisible())


if __name__ == "__main__":
    unittest.main()
