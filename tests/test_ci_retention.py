"""Disposable CI state fixtures for the owner's output retention policy."""
from dataclasses import replace
import hashlib
import os
from pathlib import Path
import tempfile
import time
import unittest

from kazeni.ci import CI
from kazeni import ci_retention as retention
from kazeni.controller import acquire, read, record

COMMIT = "b" * 40
LOG = "step-0.log"
ARTIFACT = "artifact-0.bin"
WORKER = "worker.log"


class Retention(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.state = self.root / "state"
        self.engine = CI(self.repo, state_dir=self.state)
        self.policy = retention.Policy(enabled=True, days=30, keep=1)
        self.now = time.time()
        self.number = 0

    def run_fixture(self, age, *, state="success", task_state="closed", origin=None, closed_age=None):
        self.number += 1
        run_id = f"{self.number:024x}"
        task_id = f"{self.number + 100:024x}"
        created_at = self.now - age * 86400
        closed_at = self.now - (age if closed_age is None else closed_age) * 86400 + 10
        path, task = self.engine.runs / run_id, self.engine.owner.tasks / task_id
        for directory in path, task:
            directory.mkdir(mode=0o700)
            (directory / "owner").touch()
        content = b"approved output"
        output = [dict(name="result", sha256=hashlib.sha256(content).hexdigest(), size=len(content))]
        steps = [dict(name="Build", finished_at=closed_at, exit_code=0, log_bytes=8)]
        record(task, {}, id=task_id, mode="ci", state=task_state, outcome="success", closed_at=closed_at,
               cleanup="complete", ci_run=run_id, ci_job="build", commit=COMMIT, steps=steps, artifacts=output)
        job = dict(task_id=task_id, state="success", steps=steps, artifacts=output, closed_at=closed_at)
        run = dict(id=run_id, commit=COMMIT, state=state, created_at=created_at, closed_at=closed_at,
                   jobs={"build": job}, dependencies={"compiler": "d" * 64})
        if origin is not None:
            run["origin"] = origin
        record(path, run)
        (task / LOG).write_text("finished")
        (task / WORKER).write_text("worker diagnostics")
        (task / ARTIFACT).write_bytes(content)
        (task / "desktop.png").write_bytes(b"diagnostic screenshot")
        (task / "artifact-notes.bin").write_text("user export")
        return path, task

    def save(self, policy=None, engine=None):
        engine = engine or self.engine
        retention.save_settings(engine, policy or self.policy, previous=retention.settings(engine))

    def test_preview_is_read_only_until_enabled_then_enforcement_preserves_status(self):
        old, task = self.run_fixture(90)
        latest, latest_task = self.run_fixture(60)
        run_record = (old / "status.json").read_bytes()
        task_record = (task / "status.json").read_bytes()
        estimated_bytes = sum((task / name).stat().st_blocks * 512 for name in (LOG, ARTIFACT, WORKER))
        dependency = self.state / "ci-cache" / ("d" * 64)
        dependency.parent.mkdir()
        dependency.write_bytes(b"input")
        uncommitted = self.repo / LOG
        uncommitted.write_text("work in progress")

        self.assertFalse(retention.settings(self.engine).enabled)
        report = retention.preview(self.engine, self.policy)
        self.assertEqual((report.files, report.run_count, report.estimated_bytes), (3, 1, estimated_bytes))
        self.assertEqual(report.runs[0].run_id, old.name)
        self.assertFalse((self.engine.owner.tasks / retention.SETTINGS).exists())
        self.assertEqual(retention.enforce(self.engine).files, 0)
        self.assertTrue((task / ARTIFACT).exists())
        self.save()
        self.assertEqual(retention.enforce(self.engine), report)
        self.assertEqual(retention.enforce(self.engine).files, 0)
        for name in (LOG, ARTIFACT, WORKER):
            self.assertFalse((task / name).exists())
            self.assertTrue((latest_task / name).exists())
        self.assertEqual((old / "status.json").read_bytes(), run_record)
        self.assertEqual((task / "status.json").read_bytes(), task_record)
        self.assertEqual([run["id"] for run in self.engine.list()], [latest.name, old.name])
        self.assertIn("[Step output file is unavailable]", list(self.engine.logs(old.name)))
        self.assertIn("[build] [Step output file is unavailable]", list(self.engine.follow(old.name)))
        with self.assertRaisesRegex(ValueError, "hash and size remain"):
            self.engine.artifact(old.name, "build", "result")
        self.assertTrue((task / "desktop.png").exists())
        self.assertEqual((task / "artifact-notes.bin").read_text(), "user export")
        self.assertEqual(dependency.read_bytes(), b"input")
        self.assertEqual(uncommitted.read_text(), "work in progress")

    def test_age_uses_completion_and_cleanup_respects_active_jobs_and_owner_locks(self):
        _, active = self.run_fixture(90, state="running")
        _, live = self.run_fixture(85, task_state="cleaning")
        locked_run, locked_run_task = self.run_fixture(80)
        _, locked_worker = self.run_fixture(70)
        _, peer = self.run_fixture(60, origin={"kind": "peer"})
        _, young = self.run_fixture(50, closed_age=3)
        _, removable = self.run_fixture(40)
        _, latest = self.run_fixture(2)
        self.save()
        with (locked_run / "owner").open("rb") as coordinator, (locked_worker / "owner").open("rb") as worker:
            self.assertTrue(acquire(coordinator))
            self.assertTrue(acquire(worker))
            self.assertEqual(retention.enforce(self.engine).files, 3)
        self.assertFalse((removable / LOG).exists())
        for task in (active, live, locked_run_task, locked_worker, peer, young, latest):
            self.assertTrue((task / LOG).exists())

    def test_service_logs_expire_with_the_other_logs(self):
        self.save()
        path, task = self.run_fixture(60)
        self.run_fixture(1)
        record(task, read(task), services=[dict(name="db", log_bytes=3)])
        for name in ("service-0.log", "service-1.log"):
            (task / name).write_text("log")
        retention.enforce(self.engine)
        self.assertFalse((task / "service-0.log").exists())
        self.assertTrue((task / "service-1.log").exists())  # The job does not name this file.

    def test_ignores_links_unknown_job_files_and_mismatched_tasks(self):
        _, task = self.run_fixture(85)
        _, coding = self.run_fixture(80)
        record(coding, read(coding), mode="coding")
        _, mismatched = self.run_fixture(75)
        record(mismatched, read(mismatched), ci_job="other")
        _, redirected = self.run_fixture(70)
        redirected.rename(self.root / "moved")
        redirected.symlink_to(self.root / "moved", target_is_directory=True)
        self.run_fixture(2)
        work = self.repo / "personal.txt"
        work.write_text("keep this")
        (task / LOG).unlink()
        (task / LOG).symlink_to(work)
        (task / ARTIFACT).unlink()
        os.link(work, task / ARTIFACT)
        self.save()
        self.assertEqual(retention.enforce(self.engine).files, 1)
        self.assertEqual(work.read_text(), "keep this")
        self.assertTrue((task / LOG).is_symlink())
        self.assertTrue((task / ARTIFACT).exists())
        for other in (coding, mismatched, redirected):
            self.assertTrue((other / LOG).exists())

    def test_policy_is_private_per_project_and_rejects_stale_saves(self):
        _, old = self.run_fixture(40)
        self.run_fixture(8)
        other = self.root / "other"
        other.mkdir()
        other_engine = CI(other, state_dir=self.state)
        self.save(replace(self.policy, artifacts=False))
        self.assertTrue(retention.settings(self.engine).enabled)
        self.assertFalse(retention.settings(other_engine).enabled)
        self.assertEqual(retention.enforce(other_engine).files, 0)
        self.assertEqual(retention.enforce(self.engine).files, 2)
        self.assertTrue((old / ARTIFACT).exists())
        self.assertFalse((old / LOG).exists())
        with self.assertRaisesRegex(ValueError, "settings changed"):
            retention.save_settings(self.engine, self.policy, previous=retention.Policy())
        policy_path = self.engine.owner.tasks / retention.SETTINGS
        self.assertEqual(policy_path.stat().st_mode & 0o777, 0o600)
        policy_path.chmod(0o644)
        with self.assertRaises(PermissionError):
            retention.enforce(self.engine)
        self.assertTrue((old / ARTIFACT).exists())

    def test_artifacts_can_expire_independently_and_disabling_stops_cleanups(self):
        _, old = self.run_fixture(90)
        self.run_fixture(70)
        self.save(replace(self.policy, logs=False))
        self.assertEqual(retention.enforce(self.engine).files, 1)
        self.assertTrue((old / LOG).exists())
        self.assertFalse((old / ARTIFACT).exists())
        _, another_old = self.run_fixture(60)
        self.run_fixture(2)
        self.save(replace(self.policy, enabled=False))
        self.assertEqual(retention.enforce(self.engine).files, 0)
        self.assertTrue((another_old / ARTIFACT).exists())

    def test_dialog_requires_preview_to_enable_automatic_cleanup(self):
        try:
            from PySide6 import QtWidgets as W
        except ModuleNotFoundError:
            self.skipTest("PySide6 is unavailable")
        from kazeni.ci_retention_ui import CIRetentionDialog

        app = W.QApplication.instance() or W.QApplication([])
        _, old = self.run_fixture(90)
        self.run_fixture(60)
        dialog = CIRetentionDialog(None, self.engine)
        dialog.keep.setValue(1)
        dialog.enabled.setChecked(True)
        self.assertFalse(dialog.save_button.isEnabled())
        dialog.preview_button.click()
        self.assertIn("3 files", dialog.report.toPlainText())
        self.assertTrue(dialog.save_button.isEnabled())
        dialog.logs.setChecked(False)
        self.assertFalse(dialog.save_button.isEnabled())
        dialog.preview_button.click()
        dialog.save_button.click()
        self.assertTrue(dialog.saved)
        self.assertTrue((old / ARTIFACT).exists())
        self.assertEqual(retention.settings(self.engine), replace(self.policy, logs=False))
        app.processEvents()

    def test_mission_maintenance_uses_only_open_project_with_saved_policy(self):
        try:
            from PySide6 import QtWidgets as W
        except ModuleNotFoundError:
            self.skipTest("PySide6 is unavailable")
        from types import SimpleNamespace
        from kazeni.mission_ui import Window
        from kazeni.mission import Mission
        import subprocess

        app = W.QApplication.instance() or W.QApplication([])
        _, old = self.run_fixture(90)
        _, recent = self.run_fixture(60)
        work = []
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        mission = Mission(self.repo, state_dir=self.state)
        window = SimpleNamespace(mission=mission, jobs={}, next_worktree=0, next_maintenance=0,
                                 dispatch=lambda action, fn, callback, task_id: work.append((action, fn, callback)),
                                 findChildren=lambda cls: [])
        Window.maintain(window, [])
        self.assertEqual(work, [])
        self.save()
        window.next_maintenance = 0
        Window.maintain(window, [])
        Window.maintain(window, [])
        (action, enforce, notify), = work
        self.assertEqual(action, "maintenance")
        self.assertTrue((old / LOG).exists())
        notify(enforce())
        self.assertFalse((old / LOG).exists())
        self.assertTrue((recent / LOG).exists())
        app.processEvents()
