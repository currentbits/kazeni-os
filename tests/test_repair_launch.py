"""Owner launch, cancellation, and revalidation of the failed revision."""
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kazeni.ci import CI, revision
from kazeni.controller import Controller, record
from kazeni.mission import Mission
from kazeni.repair_launch import verify

try:
    from kazeni.mission_ui import Launch, Window, application
    from kazeni.ci_diagnostics_panel import FailureReview
    from kazeni.ci_panel import Pipeline
    from kazeni.operations import OperationsDialog
    from PySide6 import QtWidgets as W
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    W = None


class RepairLaunch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        repo = root / "repo"
        repo.mkdir()

        def git(*args):
            subprocess.run(["git", "-C", repo, "-c", "user.name=Trial", "-c", "user.email=t@example.invalid",
                            *args], check=True)

        git("init", "-q")
        git("commit", "--allow-empty", "-qm", "job base")
        self.base = revision(repo, "HEAD")
        git("commit", "--allow-empty", "-qm", "new work")
        self.mission = Mission(repo, state_dir=root / "state")
        self.source = dict(run_id="a"*24, job="verify")
        self.directory = CI(repo, state_dir=root / "state").runs / self.source["run_id"]
        self.directory.mkdir(mode=0o700)
        self.run = dict(id=self.directory.name, commit=self.base, state="failed", created_at=1,
                        workflow={"name": "Trial", "jobs": {}}, event=None,
                        jobs={"build": {"state": "success"}, "verify": {"state": "failed", "steps": []}})
        record(self.directory, self.run)

    def test_submit_checks_job_again_and_uses_original_revision(self):
        with patch.object(Controller, "prepare", return_value=self.base) as prepare, \
                patch.object(Controller, "_spawn"):
            task = self.mission.launch("coding", "Trial", 120, expected_commit=self.base, repair_source=self.source)
            prepare.assert_called_once_with(self.base)
            self.assertEqual(task["repair_source"], self.source)
            self.assertNotEqual(task["commit"], revision(self.mission.repo, "HEAD"))
            self.run["jobs"]["verify"]["state"] = "success"
            record(self.directory, self.run)
            with self.assertRaisesRegex(ValueError, "changed"):
                self.mission.launch("coding", "Trial", 120, expected_commit=self.base, repair_source=self.source)
            prepare.assert_called_once_with(self.base)

    def test_refuses_unrelated_or_malformed_sources(self):
        for source, commit in ((self.source, "b"*40), (dict(self.source, job="build"), self.base),
                               (dict(self.source, run_id="../bad"), self.base), (self.source, None),
                               (dict(self.source, run_id="b"*24), self.base)):
            with self.assertRaises(ValueError):
                verify(self.mission._owner, source, commit)

    @unittest.skipIf(W is None, "PySide6 unavailable")
    def test_operations_selects_specific_failed_job_and_review_can_cancel(self):
        app = application()
        window = Window(self.mission)
        window.timer.stop()
        self.addCleanup(window.close)
        reviewed = []

        def operations(dialog):
            dialog._runs = [self.run]
            dialog._refresh()
            dialog.metrics[1].click()
            self.assertEqual(dialog.filter.currentText(), "CI failures")
            dialog.action.click()

        def pipeline(dialog):
            self.assertEqual(dialog.jobs.currentRow(), 1)
            dialog.show_diagnostics()

        def diagnostics(dialog):
            next(b for b in dialog.findChildren(W.QPushButton) if b.text().startswith("Review agent task")).click()

        def launch(dialog):
            reviewed.append(dialog.prompt.toPlainText())
            self.assertIn(self.base, reviewed[-1])
            self.assertIn("verify", reviewed[-1])
            return W.QDialog.Rejected

        with (patch.object(OperationsDialog, "exec", operations), patch.object(Pipeline, "exec", pipeline),
              patch.object(FailureReview, "exec", diagnostics), patch.object(Launch, "exec", launch),
              patch.object(window, "launch") as start):
            window.show_operations()
            self.assertEqual(len(reviewed), 1)
            start.assert_not_called()
        app.processEvents()
