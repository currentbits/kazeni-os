"""Run scheduling, pinned Git inputs, artifact transport and relay orchestration."""
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

import guest_iso
from kazeni import ci, ci_guest, ci_cli, worker
from kazeni.controller import record

SPEC = """version: 1
name: Checks
triggers: [manual, push]
jobs:
  build:
    runs_on: linux-x64
    steps:
      - run: echo built
    artifacts:
      - name: binary
        path: result
  lint:
    runs_on: linux-x64
    steps:
      - run: echo checked
  release:
    needs: [build, lint]
    runs_on: linux-x64
    steps:
      - run: echo released
"""


class Project(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "source"
        self.workflow = self.repo / ".kazeni/workflows/verify.yml"
        self.workflow.parent.mkdir(parents=True)
        self.workflow.write_text(SPEC)
        self.git("init", "-q")
        self.git("add", ".")
        self.git("commit", "-qm", "Checks")
        self.manifest = ci.plan(self.repo)
        self.commit = self.manifest["commit"]
        self.image = self.root / "image"
        guest_iso.write(self.image)
        self.engine = ci.CI(self.repo, image=self.image, state_dir=self.root / "private")
        self.owner = self.engine.owner

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.repo, "-c", "user.name=CI",
                                       "-c", "user.email=ci@example.invalid", *args], env=ci.git_env())


class Repository(Project):
    def test_reads_real_commit_ignores_worktree_and_replacement_refs(self):
        self.workflow.write_text("invalid")
        self.assertEqual(ci.plan(self.repo), self.manifest)
        self.git("commit", "-qam", "Changed policy")
        second = ci.revision(self.repo, "HEAD")
        self.git("replace", self.commit, second)
        self.assertEqual(ci.plan(self.repo, self.commit), self.manifest)
        with self.assertRaises(ValueError):
            ci.plan(self.repo)
        self.assertEqual(ci.plan(self.repo, second, workflow_ref=self.commit)["commit"], second)
        for value in ("../workflow.yml", ".git/config", "/etc/passwd"):
            with self.assertRaises(ValueError):
                ci.plan(self.repo, self.commit, value)
        self.workflow.unlink()
        self.workflow.symlink_to("../bad")
        self.git("commit", "-qam", "Link")
        with self.assertRaisesRegex(ValueError, "regular file"):
            ci.plan(self.repo)

    def simulate(self, fail=None, notify=None):
        started = []

        def start(commit, slot, *, task_id, expires_at, ci):
            self.assertEqual(commit, self.commit)
            task = self.owner.tasks / task_id
            task.mkdir()
            name = ci["job"]
            started.append(name)
            item = dict(id=task_id, ci_run=ci["run"], ci_job=name, state="closed",
                        commit=commit, outcome="failed" if fail == name else "success",
                        steps=[dict(name="Check", exit_code=1 if fail == name else 0)],
                        cleanup="complete", artifacts=[])
            (task / "step-0.log").write_text("output")
            if name == "build":
                (task / "artifact-0.bin").write_bytes(b"hello")
                item["artifacts"] = [dict(name="binary", size=5, sha256=hashlib.sha256(b"hello").hexdigest())]
            record(task, item)

        with patch.object(self.owner, "prepare", return_value=self.commit), \
                patch.object(self.owner, "_start", side_effect=start), patch.object(ci.time, "sleep"):
            result = self.engine.run(self.manifest, notify=notify)
        return started, result

    def test_ready_jobs_run_together_and_dependents_wait_for_every_success(self):
        seen = []
        started, result = self.simulate(notify=lambda r: seen.append(ci_cli.summary(r)))
        self.assertEqual(seen[0]["jobs"], dict(build="queued", lint="queued", release="pending"))
        self.assertEqual(started, ["build", "lint", "release"])
        self.assertEqual(result["state"], "success")
        self.assertEqual(self.engine.list(), [result])
        self.assertIn("output", list(self.engine.logs(result["id"], "build")))
        self.assertEqual(self.engine.artifact(result["id"], "build", "binary"), b"hello")
        task = self.owner.path(result["jobs"]["build"]["task_id"])
        (task / "artifact-0.bin").write_bytes(b"HELLO")
        with self.assertRaisesRegex(ValueError, "integrity"):
            self.engine.artifact(result["id"], "build", "binary")
        with self.assertRaises(ValueError):
            self.engine.status("../escape")

    def test_failed_prerequisite_skips_release(self):
        started, result = self.simulate(fail="lint")
        self.assertEqual(started, ["build", "lint"])
        self.assertEqual(result["state"], "failed")
        self.assertEqual(result["jobs"]["release"]["state"], "skipped")

    def test_mixed_matrix_preflights_and_routes_distinct_images(self):
        self.workflow.write_text("""version: 1
name: Mixed
triggers: [manual]
jobs:
  check:
    matrix:
      os: [linux-x64, windows-x64]
    runs_on: "${{ matrix.os }}"
    steps:
      - run: echo ok
""")
        self.git("commit", "-qam", "Mixed matrix")
        manifest = ci.plan(self.repo)
        win = self.root / "windows.qcow2"
        win.write_bytes(b"windows")
        paths = {"linux-x64": self.image, "windows-x64": win}
        launched = []

        def start(commit, slot, *, task_id, expires_at, ci):
            platform = ci["spec"]["runs_on"]
            self.assertEqual(ci["image"], paths[platform])
            launched.append(platform)
            task = self.owner.tasks / task_id
            task.mkdir()
            record(task, {}, id=task_id, ci_run=ci["run"], ci_job=ci["job"],
                   commit=commit, state="closed", outcome="success", cleanup="complete")

        with (patch.dict(os.environ, KAZENI_WINDOWS_IMAGE=str(win)),
              patch.object(self.owner, "prepare", return_value=manifest["commit"]),
              patch.object(self.owner, "_start", side_effect=start), patch.object(ci.time, "sleep")):
            with self.assertRaisesRegex(ValueError, "qcow2"):
                self.engine.run(manifest)
            self.assertEqual(launched, [])
            with patch("kazeni.windows.check_image") as validate:
                run = self.engine.run(manifest)
                validate.assert_called_once_with(win)
        self.assertEqual(launched, ["linux-x64", "windows-x64"])
        self.assertEqual(run["images"], {k: ci.digest(v) for k, v in paths.items()})
        self.assertIsNone(run["image_sha256"])

    def test_cancel_prevents_later_dispatch(self):
        def stop(run):
            if run["state"] == "running":
                self.engine.cancel(run["id"])
        started, result = self.simulate(notify=stop)
        self.assertEqual(started, ["build", "lint"])
        self.assertEqual(result["state"], "cancelled")
        self.assertEqual(result["jobs"]["release"]["state"], "cancelled")

    def test_interrupted_coordinator_fails_closed(self):
        path = self.engine.runs / ("f"*24)
        path.mkdir()
        (path / "owner").touch()
        record(path, dict(id=path.name, state="running", jobs={"check": {"state": "pending"}}))
        result = self.engine.status(path.name)
        self.assertEqual(result["state"], "failed")
        self.assertEqual(result["jobs"]["check"]["state"], "cancelled")

    def test_worker_rechecks_image_after_queue(self):
        import time
        path = self.owner.tasks / ("e"*24)
        path.mkdir()
        record(path, dict(id=path.name, state="queued", commit=self.commit, mode="ci",
                          created_at=time.time(), expires_at=time.time()+300,
                          image_identity=ci.image_identity(self.image)))
        self.image.write_bytes(b"replacement")
        with patch.object(worker.scheduler, "reserve", return_value=(Mock(), None)), \
                patch.object(worker, "snapshot"), patch.object(worker.signal, "signal"), \
                patch.object(worker.vm, "launch") as launch:
            worker.run(path, self.repo, self.image, False, 0)
        launch.assert_not_called()
        result = ci.read(path)
        self.assertIn("image changed", result["error"])
        self.assertEqual(result["cleanup"], "complete")

    def test_signed_head_uses_protected_workflow_and_replay_is_suppressed(self):
        self.workflow.write_text("attacker-defined-policy")
        self.git("commit", "-qam", "Replace workflow")
        head = ci.revision(self.repo, "HEAD")
        body = json.dumps(dict(repository=dict(full_name="qa/demo"), after=head,
                               ref="refs/heads/test")).encode()
        secret = "sample-credential-for-test"
        headers = {"X-Forgejo-Event": "push", "X-Forgejo-Signature": hmac.digest(secret.encode(), body, "sha256").hex(),
                   "X-Forgejo-Delivery": "12345678-0000-4000-8000-012345678901"}
        args = SimpleNamespace(headers=self.root/"headers", body=self.root/"body", repository="qa/demo",
                               workflow_ref=self.commit, workflow="verify.yml", report_url=None)
        args.body.write_bytes(body)
        args.headers.write_text(json.dumps(headers))
        with patch.dict(os.environ, KAZENI_FORGEJO_SECRET=secret), patch.object(ci_cli, "show") as show:
            manifest, event = ci_cli.delivery(self.engine, args)
            self.assertEqual(manifest["commit"], head)
            self.assertEqual(manifest["workflow_commit"], self.commit)
            self.assertEqual(manifest["workflow"], self.manifest["workflow"])
            self.assertIsNone(ci_cli.delivery(self.engine, args))
            headers["X-Forgejo-Delivery"] = "12345678-0000-4000-8000-012345678902"
            args.headers.write_text(json.dumps(headers))
            self.assertIsNone(ci_cli.delivery(self.engine, args))
            self.assertEqual(show.call_count, 2)
            with self.assertRaisesRegex(ValueError, "mismatch"):
                self.engine.run(self.manifest, event=event)


class Guest(unittest.TestCase):
    def test_reader_uses_only_regular_files_beneath_checkout(self):
        # Exercise only the fixed reader against files created by this test.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "dir").mkdir()
            (root / "dir/link").symlink_to("data")
            (root / "alias").symlink_to("dir")
            raw = bytes(range(256))*100
            (root / "dir/data").write_bytes(raw)
            guest = Mock()

            def send(op, *, command):
                args = shlex.split(command)
                self.assertEqual(args[:4], ["/usr/bin/python3", "-I", "-c", ci_guest.READER])
                proc = subprocess.run(args, cwd=root, capture_output=True, timeout=5, text=True)
                return dict(ok=True, exit_code=proc.returncode, output=proc.stdout)
            guest.send.side_effect = send
            self.assertEqual(ci_guest.download(guest, "dir/data", len(raw)), raw)
            self.assertEqual(guest.send.call_count, 2)
            for path in ("dir/link", "alias/data", "..", "/absolute", "dir", "missing"):
                with self.assertRaises(ValueError):
                    ci_guest.download(guest, path, len(raw))
            with self.assertRaisesRegex(ValueError, "limit"):
                ci_guest.download(guest, "dir/data", len(raw)-1)

    def test_inconsistent_response_fails(self):
        guest = Mock()
        guest.send.return_value = dict(ok=True, exit_code=0, output="6 " + base64.b64encode(b"hello").decode())
        with self.assertRaisesRegex(ValueError, "Inconsistent"):
            ci_guest.download(guest, "payload", 100)

    def test_failure_logs_and_stops_before_next_step_and_artifact(self):
        with tempfile.TemporaryDirectory() as tmp:
            guest = Mock()
            guest.send.side_effect = lambda op, command: dict(
                ok=True, exit_code=7 if "systemd-run" in command else 0, output="\x1b[34m log\nAPI_KEY=private\n")
            task = Path(tmp)
            job = dict(steps=[dict(name="check", run="false"), dict(name="next", run="echo next")],
                       artifacts=[dict(name="never", path="secret")])
            with self.assertRaisesRegex(RuntimeError, "code 7"):
                ci_guest.run_steps(guest, task, {}, job)
            self.assertEqual(guest.send.call_count, 3)  # directory, step file and the rejected start
            output = (task / "step-0.log").read_text()
            self.assertNotIn("\x1b", output)
            self.assertNotIn("private", output)
            self.assertIn("[redacted]", output)
            steps = ci.read(task)["steps"]
            self.assertEqual(steps[0]["exit_code"], 7)
            self.assertEqual(steps[1], dict(name="next", skipped=True))
