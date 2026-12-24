"""Integration boundaries between reviewed project context and agent sessions."""
import os
import unittest
from unittest.mock import patch

from kazeni import fleet, workspaces
from kazeni.agent_memory import MemoryLibrary
from tests.test_studio_agents import Project, StudioDialog

if StudioDialog:
    from PySide6.QtCore import Qt
    from kazeni.memory_editor import MemoryEditor
    from kazeni.mission_ui import Launch, Window, application


@unittest.skipIf(StudioDialog is None, "Install PySide6 to run Studio integration tests")
class MemoryLaunchTests(Project):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        super().setUp()
        self.window = Window(self.mission)
        self.window.timer.stop()
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.close)
        self.library = MemoryLibrary(self.repo, self.mission.state_dir)
        self.saved = self.library.create("Build", "Use the test target.", "Private origin")
        self.context = self.library.render([self.saved.id])

    def launch(self, **kwargs):
        dialog = Launch(self.window, **kwargs)
        self.addCleanup(dialog.deleteLater)
        dialog.provider.setCurrentIndex(dialog.provider.findData("local"))
        dialog.model.setEditText("local-demo")
        dialog.prompt.setPlainText("Check the result.")
        return dialog

    def choose(self, dialog):
        def review(picker):
            self.assertEqual(picker.preview.toPlainText(), "")
            picker.entries.item(0).setCheckState(Qt.Checked)
            self.assertEqual(picker.preview.toPlainText(), self.context)
            picker.use.click()
            return picker.result()
        with patch.object(MemoryEditor, "exec", review):
            dialog.choose_memories()

    def test_pins_persist_across_launches_but_require_confirmation_and_current_text(self):
        self.library.update(self.saved.id, self.saved.title, self.saved.text, pinned=True)
        dialog = self.launch()
        self.assertEqual(dialog.memory_ids, (self.saved.id,))
        self.assertIn("Pinned", dialog.memories.text())
        with patch.object(dialog, "confirm_memory", return_value=False) as confirm:
            dialog.accept()
            confirm.assert_called_once_with(self.context)
        self.assertFalse(dialog.settings)
        self.library.update(self.saved.id, "Changed", "Use the new target.")
        with patch.object(dialog, "confirm_memory") as confirm:
            dialog.accept()
            confirm.assert_not_called()
        self.assertFalse(dialog.result())
        self.assertIn("changed", dialog.problem.text())
        fresh = self.launch()
        with patch.object(fresh, "confirm_memory", return_value=True) as confirm:
            fresh.accept()
            confirm.assert_called_once_with(self.library.render([self.saved.id]))
        self.assertIn("Use the new target.", fresh.settings["prompt"])
        self.assertNotIn("Private origin", fresh.settings["prompt"])
        manual = self.launch()
        manual.mode.setCurrentIndex(manual.mode.findData("coding"))
        with patch.object(manual, "confirm_memory") as confirm:
            manual.accept()
            confirm.assert_not_called()
        self.assertFalse(manual.settings)

    def test_select_review_cancel_then_share_original_snapshot(self):
        dialog = self.launch()
        self.assertFalse(dialog.automatic_recovery.isChecked())
        self.choose(dialog)
        self.library.update(self.saved.id, "Changed", "New instructions")
        dialog.automatic_recovery.setChecked(True)
        with patch.object(dialog, "confirm_memory", side_effect=[False, True]) as confirm:
            dialog.accept()
            self.assertEqual(dialog.settings, {})
            self.assertFalse(dialog.result())
            dialog.accept()
            confirm.assert_called_with(self.context)
        self.assertTrue(dialog.settings["automatic_recovery"])
        self.assertEqual(dialog.settings["prompt"], "Check the result.\n\n" + self.context)
        fresh = self.launch()
        fresh.accept()
        self.assertNotIn("automatic_recovery", fresh.settings)
        self.assertEqual(fresh.settings["prompt"], "Check the result.")

    def test_manual_launch_and_oversize_prompt_do_not_share_context(self):
        dialog = self.launch()
        self.choose(dialog)
        dialog.prompt.setPlainText("a"*16384)
        dialog.accept()
        self.assertFalse(dialog.result())
        self.assertIn("16 KiB", dialog.problem.text())
        dialog.mode.setCurrentIndex(dialog.mode.findData("coding"))
        with patch.object(dialog, "confirm_memory") as confirm:
            dialog.accept()
            confirm.assert_not_called()
        self.assertTrue(dialog.result())
        self.assertEqual(dialog.settings, {})

    def test_team_gets_one_copy_each_and_workspace_notes_still_checked(self):
        workspace = workspaces.create(self.mission, "Build")
        notes = "Use today's configuration."
        workspaces.save_memory(self.mission, workspace["id"], notes, workspace["revision"])
        dialog = self.launch(team=True, workspace_id=workspace["id"])
        self.choose(dialog)
        dialog.memory.setChecked(True)
        for index, field in enumerate(dialog.assignments[:2]):
            field.setText(f"Check area {index}")
        expected = self.context + "\n\nOwner-provided workspace notes:\n" + notes
        with patch.object(dialog, "confirm_memory", return_value=True) as confirm:
            dialog.accept()
            confirm.assert_called_once_with(expected)
        self.assertTrue(dialog.result(), dialog.problem.text())
        settings = dialog.settings.copy()
        self.assertEqual(settings.pop("workspace_id"), workspace["id"])
        assignments = fleet.plan(**settings)
        self.assertEqual(len(assignments), 3)
        for prompt, _ in assignments:
            self.assertTrue(prompt.endswith(expected))
            self.assertEqual(prompt.count(self.context), 1)
            self.assertNotIn("Private origin", prompt)

    def test_remember_opens_review_for_selection_or_finish_summary(self):
        studio = StudioDialog(self.window, self.mission)
        self.addCleanup(studio.deleteLater)
        panel = studio.agents
        task = dict(id="c"*24, commit=self.commit, state="closed", mode="coding",
                    agent=dict(conversation=True, prompt="Hello", model="demo", provider="local",
                               state="finished", step=1, limit=3,
                               events=[dict(kind="finish", text="Summary of edits.")]))
        panel.update_tasks([task], focus=task["id"])
        with patch.object(panel, "manage_memory") as show:
            panel.remember.click()
            self.assertEqual(show.call_args.kwargs["draft"], "Summary of edits.")
            panel.chat.thread.find("edits")
            panel.remember.click()
            self.assertEqual(show.call_args.kwargs["draft"], "edits")
        self.assertEqual(self.library.list(), [self.saved])
