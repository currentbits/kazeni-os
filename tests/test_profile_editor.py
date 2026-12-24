"""Offscreen profile management and standalone Launch prefill."""
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

try:
    from PySide6.QtWidgets import QDialog, QWidget
    from kazeni.mission_ui import Launch, application
    from kazeni.profile_editor import ProfileEditor, apply_profile
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    ProfileEditor = None

from kazeni import agent_profiles as profiles, device
from tests.test_agent_profiles import sample


@unittest.skipIf(ProfileEditor is None, "PySide6 is not installed")
class EditorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        tasks = Path(state.name) / "project"
        tasks.mkdir(mode=0o700)
        self.parent = QWidget()
        self.parent.mission = SimpleNamespace(_owner=SimpleNamespace(tasks=tasks), repo=Path("/projects/demo"),
                                              workspaces=lambda: [])
        self.store = profiles.Profiles(self.parent.mission)
        self.addCleanup(self.parent.deleteLater)

    def editor(self):
        editor = ProfileEditor(self.parent, self.parent.mission)
        self.addCleanup(editor.deleteLater)
        return editor

    def test_create_save_rename_and_review_visible_settings(self):
        editor = self.editor()
        self.assertEqual(editor.list.count(), 0)
        self.assertIsNone(editor.profile)
        self.assertFalse(editor.dirty())
        editor.name.setText("Review")
        editor.instructions.setPlainText("Check all tests.")
        editor.provider.setCurrentIndex(editor.provider.findData("openai"))
        editor.model.setEditText("custom-review-model")
        editor.limit.setValue(12)
        editor.save_button.click()
        self.assertEqual(self.store.list()[0]["profile"], sample(instructions="Check all tests."))
        self.assertEqual(editor.result(), QDialog.Rejected)
        self.assertIsNone(editor.profile)
        editor.name.setText("New name")
        editor.save_button.click()
        self.assertEqual(editor.list.currentItem().text(), "New name")
        editor.minutes.setValue(27)
        editor.review_button.click()
        self.assertEqual(editor.result(), QDialog.Accepted)
        self.assertEqual(editor.profile, sample(name="New name", instructions="Check all tests.", minutes=27))
        self.assertNotIn("minutes", self.store.list()[0]["profile"])

    def test_cancel_navigation_delete_and_handle_concurrent_changes(self):
        first, stamp = self.store.create(sample(name="A"))
        self.store.create(sample(name="B"))
        editor = self.editor()
        editor.instructions.setPlainText("Unsaved")
        with patch.object(editor, "confirm_discard", return_value=False):
            editor.list.setCurrentRow(1)
            editor.reject()
        self.assertEqual(editor.current_id, first)
        self.assertEqual(editor.list.currentItem().text(), "A")
        self.assertEqual(editor.instructions.toPlainText(), "Unsaved")
        newer = self.store.save(first, sample(name="A", limit=22), stamp)
        editor.save_button.click()
        self.assertTrue(editor.reload_button.isVisibleTo(editor))
        editor.reload_button.click()
        self.assertEqual(editor.stamp, newer)
        self.assertEqual(editor.limit.value(), 22)
        with patch.object(editor, "confirm_delete", return_value=True):
            editor.delete_button.click()
        self.assertEqual([entry["profile"]["name"] for entry in self.store.list()], ["B"])

    def test_saved_device_profile_can_be_edited_when_unavailable(self):
        self.store.create(sample(provider="device", model=device.MODEL))
        with patch.object(device, "available", return_value=False):
            editor = self.editor()
            self.assertEqual(editor.model.currentText(), device.MODEL)
            self.assertFalse(editor.review_button.isEnabled())
            self.assertIn("Set up", editor.status.text())
            editor.provider.setCurrentIndex(editor.provider.findData("local"))
            editor.model.setEditText("runner-model")
            self.assertTrue(editor.review_button.isEnabled())
            editor.review_button.click()
        self.assertEqual(editor.profile["provider"], "local")
        self.assertEqual(self.store.list()[0]["profile"]["provider"], "device")

    def test_apply_preserves_task_and_access_fields_across_profile_changes(self):
        launch = Launch(self.parent)
        launch.provider.setCurrentIndex(launch.provider.findData("openai"))
        launch.key.setText("owner-typed-key")
        launch.prompt.setPlainText("Fix the build.\n\nOwner task details.")
        launch.title.setText("Own session name")
        launch.minutes.setValue(37)
        apply_profile(launch, sample(instructions="Review first."))
        self.assertEqual(launch.key.text(), "owner-typed-key")
        self.assertEqual(launch.prompt.toPlainText(), "Review first.\n\nTask:\nFix the build.\n\nOwner task details.")
        self.assertEqual(launch.minutes.value(), 37)
        launch.endpoint.setText("http://localhost:9000/v1")
        launch.prompt.insertPlainText(" Also check CI.")
        selected = sample(provider="local", model="runner-model", instructions="Inspect CI.", limit=3, minutes=25)
        apply_profile(launch, selected)
        self.assertEqual(launch.prompt.toPlainText(),
                         "Inspect CI.\n\nTask:\nFix the build.\n\nOwner task details. Also check CI.")
        self.assertEqual(launch.provider.currentData(), "local")
        self.assertEqual(launch.model.currentText(), selected["model"])
        self.assertEqual(launch.limit.value(), 3)
        self.assertEqual(launch.minutes.value(), 25)
        self.assertEqual(launch.title.text(), "Own session name")
        self.assertEqual(launch.endpoint.text(), "http://localhost:9000/v1")
        self.assertEqual(launch.key.text(), "")
        owner_edit = "Customized rules.\n\nTask:\nFix the build."
        launch.prompt.setPlainText(owner_edit)
        apply_profile(launch, sample(instructions="New rules."))
        self.assertEqual(launch.prompt.toPlainText(), "New rules.\n\nTask:\n" + owner_edit)

    def test_unavailable_profile_leaves_launch_unchanged(self):
        with patch.object(device, "available", return_value=False):
            launch = Launch(self.parent)
            launch.prompt.setPlainText("Existing task")
            provider = launch.provider.currentData()
            limit = launch.limit.value()
            with self.assertRaisesRegex(ValueError, "unavailable"):
                apply_profile(launch, sample(provider="device", model=device.MODEL))
        self.assertEqual(launch.prompt.toPlainText(), "Existing task")
        self.assertEqual(launch.provider.currentData(), provider)
        self.assertEqual(launch.limit.value(), limit)


if __name__ == "__main__":
    unittest.main()
