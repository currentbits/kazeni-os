"""Mission Control checks for reviewed remote dispatch and live worker controls."""
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from kazeni import agent_dispatch, artifact_cache, peers
from kazeni.controller import git_env
from kazeni.mission import Mission
import subprocess

from tests.qt_cleanup import close_window

try:
    from PySide6 import QtWidgets as W
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from kazeni.ci_panel import Pipeline
    from kazeni.dispatch_panel import DispatchDialog
    from kazeni.mission_ui import Window, application
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    W = None


@unittest.skipIf(W is None, "Install PySide6 to run Mission Control")
class DispatchPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = root / "repo"
        repo.mkdir()
        self.git = ["git", "-C", repo, "-c", "user.name=Trial", "-c", "user.email=t@example.invalid"]
        for args in (["init", "-q"], ["commit", "--allow-empty", "-qm", "Start"]):
            subprocess.run(self.git + args, check=True, env=git_env())
        self.owner = Mission(repo, state_dir=root / "controller")
        self.worker = Mission(repo, state_dir=root / "worker")
        self.window = Window(self.owner)
        self.window.timer.stop()
        self.addCleanup(close_window, self.window)

    def prepare(self):
        peers.register(self.owner, "remote", *peers.identity(self.worker), address="100.64.1.1")
        dialog = DispatchDialog(self.window, self.owner)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        dialog.show()
        dialog.brief.setPlainText("Verify the change.")
        self.assertFalse(dialog.submit.isEnabled())
        dialog.pool.topLevelItem(0).setCheckState(0, Qt.Checked)
        self.assertTrue(dialog.submit.isEnabled())
        return dialog

    def settle(self, dialog):
        for _ in range(250):
            QTest.qWait(20)
            if not dialog.job:
                return
        self.fail("Dispatch work did not finish")

    def test_requires_review_and_detects_a_changed_checkout(self):
        with patch.object(peers, "call") as call:
            dialog = self.prepare()
            with patch.object(W.QDialog, "exec", return_value=W.QDialog.Rejected):
                dialog.submit.click()
            self.assertIsNone(dialog.job)
            subprocess.run(self.git + ["commit", "--allow-empty", "-qm", "Advance"], check=True, env=git_env())
            with patch.object(W.QDialog, "exec", return_value=W.QDialog.Accepted):
                dialog.submit.click()
            self.settle(dialog)
            self.assertIn("project changed", dialog.note.text())
            call.assert_not_called()

    def test_review_uses_pinned_pool_and_reconciles_uncertain_task(self):
        dialog = self.prepare()
        target = peers.destination(self.owner, "remote")
        record = dict(id="a"*32, worker="remote", state="unknown", commit=dialog.commit)
        with (patch.object(W.QDialog, "exec", return_value=W.QDialog.Accepted),
              patch.object(agent_dispatch, "records", return_value=[record]),
              patch.object(agent_dispatch, "dispatch", side_effect=agent_dispatch.Ambiguous(record)) as send):
            dialog.submit.click()
            self.settle(dialog)
            send.assert_called_once_with(self.owner, ["remote"], commit=dialog.commit,
                                         prompt="Verify the change.", expected={"remote": target})
            self.assertEqual(dialog.tabs.currentIndex(), 1)
            self.assertIn("uncertain", dialog.detail.text())
            self.assertFalse(dialog.submit.isEnabled())
            self.assertFalse(dialog.patch.isEnabled())
            with patch.object(agent_dispatch, "status") as status:
                record["state"] = "finished"
                dialog.refresh.click()
                self.settle(dialog)
                status.assert_called_once_with(self.owner, record["id"])
                self.assertTrue(dialog.patch.isEnabled())

    def test_intake_needs_confirmation_and_abandoned_claims_render(self):
        with patch.object(agent_dispatch, "inbound", return_value=[
                dict(state="abandoned", origin="a"*64, commit=None, dispatch="b"*32)]):
            dialog = self.prepare()
            self.assertEqual(dialog.incoming.topLevelItemCount(), 1)
            with patch("kazeni.dispatch_panel.confirm", return_value=False):
                dialog.toggle.click()
                self.assertTrue(agent_dispatch.accepting(self.owner))
            with patch("kazeni.dispatch_panel.confirm", return_value=True):
                dialog.toggle.click()
                self.settle(dialog)
                self.assertFalse(agent_dispatch.accepting(self.owner))
                self.assertTrue(agent_dispatch.accepting(self.worker))

    def test_cache_control_reports_usage_and_only_clears_on_click(self):
        view = Pipeline(self.window)
        self.addCleanup(view.deleteLater)
        self.addCleanup(view.close)
        data = b"example bytes"
        artifact_cache.store(view.engine, hashlib.sha256(data).hexdigest(), len(data), data)
        with patch.object(W.QDialog, "exec", return_value=W.QDialog.Rejected):
            view.open_cache()
        self.assertEqual(artifact_cache.inspect(view.engine)["entries"], 1)

        def clear(dialog):
            next(b for b in dialog.findChildren(W.QPushButton) if b.text() == "Clear cached copies").click()
            self.assertTrue(any("0 of 512" in x.text() for x in dialog.findChildren(W.QLabel)))

        with patch.object(W.QDialog, "exec", clear):
            view.open_cache()
        self.assertEqual(artifact_cache.inspect(view.engine)["entries"], 0)
