"""Offscreen schedule review and management using the project state store."""
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kazeni import agent_workflows, background
from kazeni.mission import Mission

try:
    from PySide6 import QtTest, QtWidgets as W
    from kazeni.schedules_ui import ScheduleDialog
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    ScheduleDialog = None


@unittest.skipIf(ScheduleDialog is None, "Install PySide6 to run the schedule dialog tests")
class ScheduleDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = W.QApplication.instance() or W.QApplication([])

    def test_review_create_pause_resume_and_delete_in_compact_dialog(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        repo = base / "repo"
        repo.mkdir()
        state = base / "state"
        state.mkdir(mode=0o700)
        tasks = state / "project"
        tasks.mkdir(mode=0o700)
        mission = SimpleNamespace(repo=repo, _owner=SimpleNamespace(tasks=tasks))
        agent_workflows.Templates(mission).create(dict(
            title="Project review", prompt="Review the combined patch", children=["Review docs", "Run tests"],
            needs=[[], [0]], limit=12, minutes=10,
        ))
        dialog = ScheduleDialog(None, mission)
        self.addCleanup(dialog.close)
        self.addCleanup(dialog.timer.stop)
        dialog.resize(460, 640)
        dialog.show()
        self.app.processEvents()
        self.assertIn("while this project is open", " ".join(
            label.text() for label in dialog.findChildren(W.QLabel)))
        dialog.name.setText("Monday review")
        dialog.template.setCurrentIndex(1)
        dialog.provider.setCurrentIndex(dialog.provider.findData("local"))
        dialog.model.setText("review-model")
        self.assertIn("Assignment 2 · After 1", dialog.preview.toPlainText())
        self.assertFalse(dialog.create_button.isEnabled())
        dialog.authorized.setChecked(True)
        self.assertTrue(dialog.create_button.isEnabled())
        dialog.model.setText("revised-model")
        self.assertFalse(dialog.create_button.isEnabled())
        dialog.authorized.setChecked(True)
        dialog.create_button.click()
        record, = dialog.store.list()
        self.assertIn("Pinned workflow", dialog.preview_heading.text())
        self.assertEqual(record["connection"]["model"], "revised-model")
        dialog.pause_button.click()
        self.assertTrue(dialog.store.list()[0]["paused"])
        dialog.pause_button.click()
        self.assertFalse(dialog.store.list()[0]["paused"])
        with patch.object(W.QMessageBox, "question", return_value=W.QMessageBox.Yes):
            dialog.delete_button.click()
        self.assertEqual(dialog.store.list(), [])

    def test_background_opt_in_and_opt_out(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        repo = base / "repo"
        subprocess.run(["git", "init", "--quiet", repo], check=True)
        mission = Mission(repo, state_dir=base / "state")
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(base / "config")):
            dialog = ScheduleDialog(None, mission)
            self.addCleanup(dialog.close)
            self.addCleanup(dialog.timer.stop)
            signal = QtTest.QSignalSpy(dialog.background_button.clicked)
            with (patch.object(W.QMessageBox, "question", return_value=W.QMessageBox.No),
                  patch.object(background, "install") as install):
                dialog.background_button.click()
                self.assertEqual(signal.count(), 1)
                self.assertIsNone(dialog.background_job)
                install.assert_not_called()
            with (patch.object(W.QMessageBox, "question", return_value=W.QMessageBox.Yes),
                  patch.object(background, "install") as install):
                dialog.background_button.click()
                for _ in range(100):
                    if dialog.background_job is None:
                        break
                    QtTest.QTest.qWait(20)
                self.assertTrue(dialog.background_enabled, dialog.status.text())
                install.assert_called_once_with(dialog.background_projects)
            dialog.background_button.click()
            for _ in range(100):
                if dialog.background_job is None:
                    break
                QtTest.QTest.qWait(20)
            self.assertFalse(dialog.background_enabled)
