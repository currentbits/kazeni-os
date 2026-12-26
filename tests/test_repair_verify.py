"""Verify an opted-in repair without changing the owner checkout."""
from contextlib import contextmanager
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import guest_iso
from kazeni import ci, ci_guest, repair_verify
from kazeni.controller import Controller, acquire, atomic, record
from kazeni.mission import Mission


WORKFLOW = """version: 1
name: Original workflow
triggers: [push]
jobs:
  warmup:
    runs_on: linux-x64
    steps:
      - run: echo ready
  verify:
    runs_on: linux-x64
    needs: [warmup]
    steps:
      - run: grep -qx fixed note
"""

PATCH = b"""diff --git a/note b/note
index 321ba87..eaaa2f8 100644
--- a/note
+++ b/note
@@ -1 +1 @@
-broken
+fixed
"""


class RepairVerification(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        root = Path(private.name)
        self.repo = root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        state = root / "state"
        self.image = root / "iso"
        guest_iso.write(self.image)
        self.mission = Mission(self.repo, image=self.image, state_dir=state)
        self.engine = ci.CI(self.repo, image=self.image, state_dir=state)
        self.owner = self.engine.owner
        self.workflow = self.repo / ".kazeni/workflows/verify.yml"
        self.workflow.parent.mkdir(parents=True)
        self.workflow.write_text(WORKFLOW)
        self.note = self.repo / "note"
        self.note.write_text("broken\n")
        self.git("add", ".")
        self.git("commit", "-qm", "Original failure")
        self.manifest = ci.plan(self.repo)
        self.commit = self.manifest["commit"]
        self.source = dict(run_id="a"*24, job="verify")
        self.source_dir = self.engine.runs / self.source["run_id"]
        self.source_dir.mkdir(mode=0o700)
        self.original = dict(self.manifest, id=self.source["run_id"], state="failed", created_at=1,
                             event={"event": "push", "commit": self.commit},
                             jobs={"warmup": {"state": "success"}, "verify": {"state": "failed"}})
        record(self.source_dir, self.original)
        self.workflow.write_text(WORKFLOW.replace("grep -qx fixed note", "echo updated workflow"))
        self.note.write_text("later\n")
        self.git("commit", "-qam", "Advance owner checkout")
        self.note.write_text("unsaved\n")

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", self.repo, "-c", "user.name=CI", "-c", "user.email=ci@example.invalid", *args],
            env=ci.git_env(),
        )

    def launch(self, verify=True):
        with (patch.object(Controller, "prepare", return_value=self.commit),
              patch.object(Controller, "_spawn"), patch("kazeni.agent.start")):
            return self.mission.launch_agent(
                "Repair", 120, expected_commit=self.commit, repair_source=self.source, verify_repair=verify,
                prompt="Repair the test", provider="local", model="fixture",
            )

    def complete(self, task, export=PATCH, agent_state="finished"):
        directory = self.owner.path(task["id"])
        (directory / "agent.lock").touch()
        atomic(directory / "agent.json", json.dumps(dict(state=agent_state, events=[])).encode())
        session = ci_guest.coding.Session(directory, task, Mock(), Mock(), Mock())
        with (patch.object(session, "ping", return_value=False),
              patch.object(session, "send", return_value=dict(ok=True, patch=base64.b64encode(export)))):
            self.assertTrue(session.handle({"op": "finish"})["ok"])
        record(directory, task, state="closed", outcome="success", cleanup="complete")
        return directory

    def test_pins_original_commit_job_and_patch_and_persists_result(self):
        task = self.launch()
        with (self.owner.path(task["id"]) / "owner").open("rb") as lock:
            self.assertTrue(acquire(lock))
            self.assertEqual(repair_verify.status(self.owner, task["id"])["state"], "pending")
        directory = self.complete(task)
        head, refs, index = self.git("rev-parse", "HEAD"), self.git("show-ref"), self.git("ls-files", "-s")
        dispatched = []

        def fake_dispatch(owner, commit, slot, *, task_id, expires_at, ci, restore):
            dispatched.append(ci["job"])
            self.assertEqual(commit, self.commit)
            self.assertEqual(restore, PATCH)
            self.assertEqual(ci["patch_sha256"], hashlib.sha256(PATCH).hexdigest())
            self.assertEqual(ci["spec"]["needs"], [])
            self.assertEqual(ci["spec"]["steps"][0]["run"], "grep -qx fixed note")
            vm = owner.tasks / task_id
            vm.mkdir(mode=0o700)
            record(vm, {}, id=task_id, mode="ci", state="closed", outcome="success",
                   cleanup="complete", commit=commit, ci_run=ci["run"], ci_job=ci["job"])

        with (patch.object(Controller, "prepare", return_value=self.commit),
              patch.object(Controller, "_start", fake_dispatch), patch("kazeni.ci.time.sleep")):
            repair_verify.run(directory, self.repo, self.image, cancelled=lambda: False)
        self.assertEqual(dispatched, ["verify"])
        result = repair_verify.status(self.owner, task["id"])
        self.assertEqual(result["state"], "success")
        repair, = self.mission.tasks()
        self.assertEqual(repair["repair_verification"], result)
        rerun = self.engine.status(result["run_id"])
        self.assertEqual(rerun["origin"], dict(self.source, kind="repair-verification", task_id=task["id"],
                                               patch_sha256=hashlib.sha256(PATCH).hexdigest()))
        self.assertEqual(rerun["commit"], self.commit)
        self.assertEqual(rerun["workflow_sha256"], self.manifest["workflow_sha256"])
        with self.assertRaisesRegex(ValueError, "reviewed repair launch"):
            self.engine.run(self.manifest, retry_of=rerun["id"])
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("show-ref"), self.git("ls-files", "-s")),
                         (head, refs, index))
        self.assertEqual(self.note.read_text(), "unsaved\n")

    def test_a_repair_cannot_pass_by_skipping_what_failed(self):
        def run(state, *steps):
            return {"jobs": {"verify": dict(state=state, steps=[
                dict(skipped=True) if code is None else dict(exit_code=code) for code in steps])}}

        before = run("failed", 0, 1, None)
        self.assertIsNone(repair_verify.evaded(before, run("success", 0, 0, 0)))
        self.assertIsNone(repair_verify.evaded(run("skipped"), run("skipped")))
        self.assertIn("the job verify", repair_verify.evaded(before, run("skipped")))
        self.assertIn("step 2 of the job verify", repair_verify.evaded(before, run("success", 0, None, 0)))
        self.assertIn("step 2 of the job verify", repair_verify.evaded(before, run("success", 0)))
        task = self.launch()
        directory = self.complete(task)
        path = self.owner.tasks / "runs" / self.source["run_id"]
        original = json.loads((path / "status.json").read_bytes())
        original["jobs"]["verify"].update(run("failed", 1)["jobs"]["verify"])
        record(path, original)

        def rerun(*args, started, **kwargs):
            started({"id": "e" * 24})
            return run("success", None)

        with patch.object(ci.CI, "_run", side_effect=rerun):
            repair_verify.run(directory, self.repo, self.image, cancelled=lambda: False)
        result = repair_verify.status(self.owner, task["id"])
        self.assertEqual(result["state"], "failed")
        self.assertIn("skip step 1", result["error"])

    def test_requires_opt_in_and_successful_agent_completion(self):
        manual_task = self.launch(verify=False)
        manual_dir = self.complete(manual_task)
        task = self.launch()
        directory = self.complete(task, agent_state="stopped")
        with patch.object(ci.CI, "_run") as scheduler:
            repair_verify.run(manual_dir, self.repo, self.image, cancelled=lambda: False)
            repair_verify.run(directory, self.repo, self.image, cancelled=lambda: False)
            scheduler.assert_not_called()
        self.assertIsNone(repair_verify.status(self.owner, manual_task["id"]))
        self.assertEqual(repair_verify.status(self.owner, task["id"])["state"], "skipped")

    def test_excludes_peer_secret_and_unvalidated_jobs(self):
        for change in ({"origin": {"kind": "peer"}}, {"origin": {"kind": "repair-verification"}},
                       {"workflow_sha256": "1"*64}, {"secrets": ["KEY"]},
                       {"jobs": {"verify": {"state": "expired"}, "warmup": {"state": "expired"}}},
                       {"jobs": {"verify": {"state": "failed", "dependencies": {"private": "pin"}},
                                 "warmup": {"state": "success"}}}):
            with self.subTest(change=change):
                record(self.source_dir, dict(self.original, **change))
                with self.assertRaises(ValueError):
                    self.launch()

    def test_rejects_forge_automation_paths(self):
        for path in (".github/workflows/x.yml", ".github/actions/x/action.yml", ".forgejo/workflows/x.yml",
                     ".Gitea/Workflows/x.yml", ".forgejo/actions/x/action.yml"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                repair_verify.validate_patch(PATCH.replace(b"note", path.encode()))
        repair_verify.validate_patch(PATCH.replace(b"note", b".forgejo/template.md"))

    def test_rejects_bad_exports_and_rechecks_original_before_dispatch(self):
        for export in (b"", PATCH.replace(b"note", b".kazeni/workflows/verify.yml"),
                       PATCH.replace(b"note", b"../note"), PATCH.replace(b"100644", b"120000")):
            with self.subTest(export=export):
                task = self.launch()
                directory = self.complete(task, export)
                with patch.object(ci.CI, "_run") as scheduler:
                    repair_verify.run(directory, self.repo, self.image, cancelled=lambda: False)
                    scheduler.assert_not_called()
                self.assertEqual(repair_verify.status(self.owner, task["id"])["state"], "failed")
        task = self.launch()
        directory = self.complete(task)
        record(self.source_dir, dict(self.original, workflow_sha256="1"*64))
        with patch.object(ci.CI, "_run") as scheduler:
            repair_verify.run(directory, self.repo, self.image, cancelled=lambda: False)
            scheduler.assert_not_called()
        self.assertEqual(repair_verify.status(self.owner, task["id"])["state"], "failed")

    def test_guest_applies_patch_before_original_steps_and_rejects_changed_copy(self):
        task = self.launch()
        directory = self.complete(task)
        spec = self.manifest["workflow"]["jobs"]["verify"]
        atomic(directory / "job.json", json.dumps(spec).encode())
        atomic(directory / "restore.patch", PATCH)
        session = Mock()
        calls = []

        @contextmanager
        def connect(*_):
            yield session

        task["ci_patch_sha256"] = hashlib.sha256(PATCH).hexdigest()
        with (patch.object(ci_guest.coding, "connect_guest", connect),
              patch.object(ci_guest.vm, "capture", return_value=b"frame"),
              patch("kazeni.fleet.apply_patch", side_effect=lambda *args: calls.append(("patch", args[0]))),
              patch.object(ci_guest, "run_steps",
                           side_effect=lambda _, task, data, job, container: calls.append(("job", job, container)))):
            ci_guest.supervise(directory, task, None, None, None)
            self.assertEqual(calls, [("patch", PATCH), ("job", spec, None)])
            atomic(directory / "restore.patch", PATCH + b"\n")
            with self.assertRaisesRegex(ValueError, "changed"):
                ci_guest.supervise(directory, task, None, None, None)
            self.assertEqual(len(calls), 2)

    def test_rejects_export_replaced_before_dispatch(self):
        task = self.launch()
        directory = self.complete(task)
        atomic(directory / "report.patch", PATCH.replace(b"+fixed", b"+changed"))
        with patch.object(ci.CI, "_run") as scheduler:
            repair_verify.run(directory, self.repo, self.image, cancelled=lambda: False)
            scheduler.assert_not_called()
        result = repair_verify.status(self.owner, task["id"])
        self.assertEqual(result["state"], "failed")
        self.assertIn("exported patch changed", result["error"])

    def test_records_interrupted_coordinator(self):
        task = self.launch()
        directory = self.complete(task)
        self.assertFalse((directory / repair_verify.RESULT).exists())
        result = repair_verify.status(self.owner, task["id"])
        self.assertEqual(result["state"], "interrupted")
        self.assertEqual(json.loads((directory / repair_verify.RESULT).read_bytes()), result)
