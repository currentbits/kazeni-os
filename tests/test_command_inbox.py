import os
import threading
import time
import unittest
from unittest.mock import Mock


try:
    from PySide6 import QtWidgets as W
except ImportError:
    W = None


SESSION = "1" * 24
REQUEST = "2" * 32


@unittest.skipIf(W is None, "PySide6 unavailable")
class InboxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = W.QApplication.instance() or W.QApplication([])

    def setUp(self):
        from kazeni.command_inbox import InboxPanel
        from kazeni.studio_api import Service

        self.mission = Mock()
        self.mission._owner.task_id = None
        self.mission._owner.coding = False
        self.mission._owner.status.return_value = dict(
            mode="coding", state="running", pending_package="tree", request_id=REQUEST
        )
        self.mission.decide.return_value = {"ok": True}
        self.panel = InboxPanel(None, Service(self.mission, allow_write=True, allow_private=True))
        self.addCleanup(self.panel.shutdown)
        self.row = dict(kind="package", session=SESSION, package="tree", request_id=REQUEST)
        self.panel.set_requests([self.row])
        self.finished = []
        self.panel.changed.connect(lambda: self.finished.append(True))

    def wait_for_decision(self):
        deadline = time.monotonic() + 3
        while not self.finished and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.005)
        self.assertEqual(self.finished, [True])

    def test_exact_package_decision_requires_confirmation_and_runs_off_thread(self):
        called_by = []

        def decide(*args, **kwargs):
            called_by.append(threading.get_ident())
            return {"ok": True}

        self.mission.decide.side_effect = decide
        self.panel.deny.click()
        self.mission.decide.assert_not_called()
        self.panel.cancel.click()
        self.panel.confirm.click()
        self.mission.decide.assert_not_called()
        self.panel.deny.click()
        self.panel.confirm.click()
        self.wait_for_decision()
        self.mission.decide.assert_called_once_with(SESSION, "tree", False, request_id=REQUEST)
        self.assertNotEqual(called_by, [threading.get_ident()])
        self.panel.set_requests([self.row])
        self.assertEqual(self.panel.queue.count(), 0)
        self.assertEqual(self.panel.pages.currentIndex(), 0)

    def test_refresh_replaces_review_and_service_rejects_stale_request(self):
        self.panel.approve.click()
        self.panel.set_requests([dict(self.row, request_id="3" * 32)])
        self.panel.confirm.click()
        self.mission.decide.assert_not_called()
        self.assertIn("changed", self.panel.status.text())
        self.panel.approve.click()
        self.panel.confirm.click()
        self.wait_for_decision()
        self.mission.decide.assert_not_called()
        self.assertIn("changed", self.panel.status.text())

    def test_question_routes_to_session_without_write(self):
        sessions = []
        self.panel.open_session.connect(sessions.append)
        self.panel.set_requests([dict(kind="question", session=SESSION, turn="turn")])
        self.panel.inspect.click()
        self.assertEqual(sessions, [SESSION])
        self.assertEqual(self.panel.inspect.text(), "Open conversation")
        self.mission.decide.assert_not_called()

    def test_delegation_routes_to_review_without_write(self):
        sessions = []
        self.panel.review_delegation.connect(sessions.append)
        self.panel.set_requests([dict(kind="delegation", session=SESSION, request_id=REQUEST)])
        self.panel.inspect.click()
        self.assertEqual(sessions, [SESSION])
        self.assertEqual(self.panel.inspect.text(), "Review delegation")
        self.mission.decide.assert_not_called()
