"""Objective verification trusts a committed workflow and a completed fleet export."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from kazeni import ci, objective_ci
from kazeni.controller import record
from kazeni.mission import Mission


WORKFLOW = """version: 1
name: Objective checks
triggers: [manual]
jobs:
  setup:
    runs_on: linux-x64
    steps:
      - run: echo ready
  verify:
    runs_on: linux-x64
    needs: [setup]
    steps:
      - run: cat note
"""
PATCH = b"""diff --git a/note b/note
index 321ba87..eaaa2f8 100644
--- a/note
+++ b/note
@@ -1 +1 @@
-broken
+fixed
"""


class ObjectiveCI(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.repo = root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.workflow = self.repo / ".kazeni/workflows/verify.yml"
        self.workflow.parent.mkdir(parents=True)
        self.note = self.repo / "note"
        self.note.write_text("broken\n")
        self.commit = self.commit_workflow(WORKFLOW)
        self.mission = Mission(self.repo, image=root / "guest", state_dir=root / "state")
        self.session = "a" * 24
        self.directory = self.mission._owner.tasks / self.session
        self.directory.mkdir()
        self.task = dict(id=self.session, fleet_id=self.session, children=["b" * 24, "c" * 24],
                         mode="coding", state="closed", outcome="success", commit=self.commit)
        record(self.directory, self.task)
        (self.directory / "agent.json").write_text(json.dumps({"state": "finished"}))
        self.export = self.directory / "report.patch"
        self.export.write_bytes(PATCH)
        self.digest = hashlib.sha256(PATCH).hexdigest()

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", self.repo, "-c", "user.name=CI", "-c", "user.email=ci@example.invalid", *args],
            env=ci.git_env(),
        )

    def commit_workflow(self, workflow):
        self.workflow.write_text(workflow)
        self.git("add", ".")
        self.git("commit", "-qm", "Workflow revision")
        return self.git("rev-parse", "HEAD").decode().strip()

    def test_runs_pinned_workflow_and_exact_export(self):
        self.commit_workflow(WORKFLOW.replace("cat note", "echo updated"))
        self.note.write_text("unsaved\n")
        manifest = objective_ci.plan(self.mission, self.commit, "verify.yml")
        self.assertEqual(manifest["workflow"]["jobs"]["verify"]["steps"][0]["run"], "cat note")
        self.assertEqual(manifest["workflow"]["jobs"]["verify"]["needs"], ["setup"])
        started, cancelled = Mock(), Mock()
        result = {"id": "d" * 24, "state": "success"}
        with patch.object(ci.CI, "_run", return_value=result) as engine:
            self.assertIs(objective_ci.run(self.mission, self.session, manifest, self.digest,
                                           started=started, cancelled=cancelled), result)
        engine.assert_called_once_with(
            manifest, origin=dict(kind="objective", task_id=self.session, patch_sha256=self.digest),
            patch=PATCH, started=started, cancelled=cancelled,
        )
        self.assertEqual(self.note.read_text(), "unsaved\n")

    def test_rejects_unsupported_inputs_from_committed_workflows(self):
        for workflow, error in (
            (WORKFLOW.replace("[manual]", "[push]"), "manual trigger"),
            (WORKFLOW.replace("needs: [setup]", "dependencies: [private]"), "private dependency"),
            (WORKFLOW.replace("needs: [setup]", "secrets: [token]"), "secrets"),
        ):
            with self.subTest(error=error):
                commit = self.commit_workflow(workflow)
                with self.assertRaisesRegex(ValueError, error):
                    objective_ci.plan(self.mission, commit, "verify.yml")
        with self.assertRaisesRegex(ValueError, "pinned commit"):
            objective_ci.plan(self.mission, "HEAD", "verify.yml")

    def test_rejects_changed_plan_or_patch_without_running_ci(self):
        manifest = objective_ci.plan(self.mission, self.commit, "verify.yml")
        changed = deepcopy(manifest)
        changed["workflow"]["jobs"]["verify"]["steps"][0]["run"] = "echo changed"
        with patch.object(ci.CI, "_run") as engine:
            for approved, digest, error in (
                (changed, self.digest, "approved objective CI plan"),
                (manifest, "0" * 64, "export changed"),
            ):
                with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                    objective_ci.run(self.mission, self.session, approved, digest,
                                     started=None, cancelled=None)
            engine.assert_not_called()

    def test_export_requires_finished_local_leader_at_pinned_commit(self):
        for changes in ({"fleet_id": "b" * 24}, {"parent_id": "b" * 24}, {"children": []},
                        {"outcome": "failed"}, {"commit": "f" * 40}, {"remote_handoff": True}):
            with self.subTest(changes=changes):
                record(self.directory, dict(self.task, **changes))
                with self.assertRaisesRegex(ValueError, "successful local fleet leader"):
                    objective_ci.read_leader_patch(self.mission, self.session, self.commit)
        record(self.directory, self.task)
        (self.directory / "agent.json").write_text(json.dumps({"state": "failed"}))
        with self.assertRaisesRegex(ValueError, "has not finished"):
            objective_ci.read_leader_patch(self.mission, self.session, self.commit)

    def test_rejects_linked_export_and_workflow_changes(self):
        self.export.write_bytes(PATCH.replace(b"/note", b"/.kazeni/workflows/verify.yml"))
        with self.assertRaisesRegex(ValueError, "cannot change workflow"):
            objective_ci.read_leader_patch(self.mission, self.session, self.commit)
        self.export.unlink()
        self.export.symlink_to(self.note)
        with self.assertRaisesRegex(ValueError, "Unsafe file"):
            objective_ci.read_leader_patch(self.mission, self.session, self.commit)
