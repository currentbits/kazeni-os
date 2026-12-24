import os
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

try:
    from PySide6.QtCore import QThreadPool
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QDialog
    from kazeni.mission_ui import application
    from kazeni.task_planner_ui import Planner
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    Planner = None

from kazeni import task_planner


@unittest.skipIf(Planner is None, "PySide6 is not installed")
class PlannerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        self.planner = Planner(None, SimpleNamespace(_owner=object()))
        self.planner.show()
        self.planner.goal.setPlainText("Fix the window title and update its tests.")

    def tearDown(self):
        self.planner.close()
        self.planner.deleteLater()
        self.app.processEvents()

    def test_offline_path_accepts_a_draft_without_a_provider(self):
        with patch.object(task_planner, "model_plan") as model:
            self.planner.generate.click()
            model.assert_not_called()
        self.assertEqual(self.planner.result(), QDialog.Accepted)
        self.assertEqual(self.planner.workflow["needs"], [[], [0]])

    def test_model_selection_is_local_until_owner_requests_draft(self):
        with patch.object(task_planner, "model_plan") as model:
            self.planner.method.setCurrentIndex(1)
            self.planner.provider.setCurrentIndex(1)
            self.planner.model.setText("test")
            self.planner.goal.setPlainText("Add a keyboard shortcut")
            self.planner.key.setText("test-key")
            self.app.processEvents()
            model.assert_not_called()
        self.assertIn("OpenAI", self.planner.disclosure.text())
        self.assertIn("charges", self.planner.disclosure.text())

    def test_model_request_yields_to_gui_and_accepts_result(self):
        entered, release = Event(), Event()
        draft = task_planner.offline_plan(self.planner.goal.toPlainText())

        def perform(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise TimeoutError
            return draft

        self.planner.method.setCurrentIndex(1)
        self.planner.model.setText("test")
        with patch.object(task_planner, "model_plan", side_effect=perform) as model:
            try:
                self.planner.generate.click()
                self.assertTrue(entered.wait(2))
                self.assertFalse(self.planner.generate.isEnabled())
                self.assertIn("Waiting", self.planner.status.text())
                self.assertIsNone(self.planner.workflow)
            finally:
                release.set()
                self.assertTrue(QThreadPool.globalInstance().waitForDone(3000))
            self.app.processEvents()
            model.assert_called_once()
        self.assertEqual(self.planner.result(), QDialog.Accepted)
        self.assertEqual(self.planner.workflow, draft)

    def test_cancelling_discards_already_queued_model_reply(self):
        draft = task_planner.offline_plan(self.planner.goal.toPlainText())
        self.planner.method.setCurrentIndex(1)
        self.planner.model.setText("test")
        with patch.object(task_planner, "model_plan", return_value=draft):
            self.planner.generate.click()
            self.assertTrue(QThreadPool.globalInstance().waitForDone(3000))
            self.planner.reject()
            QTest.qWait(20)
        self.assertEqual(self.planner.result(), QDialog.Rejected)
        self.assertIsNone(self.planner.workflow)
