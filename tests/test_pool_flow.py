"""From a registered peer to an approved task, with real TLS and simulated VM sessions."""
import os
import time
import unittest
from unittest.mock import patch

from kazeni import agent, compute_pool, pool_jobs, pool_placement
from kazeni.controller import Controller, read
from tests.qt_cleanup import close_window
from tests.test_agent_dispatch import DispatchFixture

try:
    from PySide6 import QtWidgets as W
    from PySide6.QtTest import QTest
    from kazeni.mission_ui import Launch, application
    from kazeni.pool_panel import ComputePoolDialog
    from kazeni.pool_setup import PoolSetupDialog
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    W = None


@unittest.skipIf(W is None, "Install PySide6 to run Mission Control")
class PoolFlow(DispatchFixture):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def settle(self, dialog):
        deadline = time.monotonic() + 10
        while dialog.job is not None and time.monotonic() < deadline:
            QTest.qWait(20)
        self.assertIsNone(dialog.job, "Pool operation timed out")

    def test_setup_then_review_coding_draft_on_busy_host(self):
        def spawn(path, *args, **kwargs):
            self.sessions.states[path.name] = read(path)

        self.grant()
        self.enterContext(patch.object(Controller, "prepare", return_value=self.commit))
        boot = self.enterContext(patch.object(Controller, "_spawn", side_effect=spawn))
        launch = self.enterContext(patch.object(agent, "start"))
        self.enterContext(patch.object(pool_jobs, "_wake"))
        self.enterContext(patch.object(pool_placement, "local_capacity", return_value=dict(
            blocked=False, available=0, reason="Waiting for CPU pressure to ease", queued=0)))
        owner = W.QWidget()
        owner.mission = self.controller
        self.addCleanup(close_window, owner)
        panel = ComputePoolDialog(owner, self.controller)
        panel.show()
        self.settle(panel)
        self.assertFalse(panel.new_button.isEnabled())
        panel.setup_button.click()
        setup = panel.findChild(PoolSetupDialog)
        self.settle(setup)
        setup.mode.setCurrentIndex(setup.mode.findData("remote"))
        self.assertEqual(setup.choices.currentText(), "builder")
        setup.add.click()
        setup.model.setText("controller-model")
        setup.review_button.click()
        self.settle(setup)
        self.assertIn(self.worker_pin, setup.details.toPlainText(), setup.note.text())
        self.assertFalse(compute_pool.status(self.controller)["enabled"])
        setup.enable_button.click()
        self.settle(setup)
        self.assertTrue(panel.new_button.isEnabled(), panel.note.text())
        panel.close()

        form = Launch(owner)
        form.offer_pool_review(self.controller)
        form.title.setText("Check the README")
        form.prompt.setPlainText("Update the documentation")
        form.key.setText("private-form-credential")
        form.show()
        review = next(b for b in form.findChildren(W.QPushButton) if b.text() == "Review pool placement…")
        result = []

        def run(dialog):
            dialog.show()
            self.settle(dialog)
            self.assertIsNotNone(dialog.review, dialog.note.text())
            self.assertEqual(dialog.review.prompt.toPlainText(), form.prompt.toPlainText())
            self.assertEqual(dialog.review.title.text(), form.title.text())
            boot.assert_not_called()
            launch.assert_not_called()
            request_id = dialog.review.request_id
            dialog.review.send.click()
            self.settle(dialog)
            self.assertTrue(dialog.draft_submitted)
            result.append(dialog.records[request_id])
            dialog.close()

        # Keep the real dialog and threaded operations. Only replace its nested event loop.
        with patch.object(ComputePoolDialog, "exec", run):
            review.click()
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["worker"], "builder", result)
        self.assertEqual(result[0]["state"], "running")
        self.assertFalse(form.isVisible())
        boot.assert_called_once()
        launch.assert_called_once()
        self.assertEqual(launch.call_args.kwargs["model"], "qwen-coder")
        self.assertEqual(launch.call_args.kwargs["prompt"], "Update the documentation")
        self.assertNotIn("private-form-credential", str(launch.call_args))
