"""Opt-in distributed CI over pinned peer TLS: grants, binding, routing and reconciliation."""
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from threading import Thread
import unittest
from unittest.mock import patch

import guest_iso
from kazeni import artifact_cache, ci, ci_containers, ci_dispatch, ci_distributed, peers
from kazeni.controller import acquire, record
from kazeni.mission import Mission
from tests.test_ci_containers import Fake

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
"""
PUSH_ONLY = SPEC.replace("[manual, push]", "[push]")


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, "-c", "user.name=CI", "-c", "user.email=ci@example.invalid",
                                    *args], env=ci.git_env(), stderr=subprocess.DEVNULL).decode().strip()


class Dispatch(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.image = self.root / "image"
        guest_iso.write(self.image)
        self.worker_repo = self.root / "worker"
        self.worker_repo.mkdir()
        git(self.worker_repo, "init", "-q", "-b", "main")
        self.write(self.worker_repo, SPEC)
        git(self.worker_repo, "add", ".")
        git(self.worker_repo, "commit", "-qm", "Checks")
        self.controller_repo = self.root / "controller"
        subprocess.check_call(["git", "clone", "-q", self.worker_repo, self.controller_repo],
                              env=ci.git_env(), stderr=subprocess.DEVNULL)
        self.worker = Mission(self.worker_repo, image=self.image, state_dir=self.root / "worker-state")
        self.controller = Mission(self.controller_repo, image=self.image,
                                  state_dir=self.root / "controller-state")
        self.engine = ci.CI(self.controller_repo, image=self.image, state_dir=self.root / "controller-state")
        self.worker_engine = ci.CI(self.worker_repo, image=self.image, state_dir=self.root / "worker-state")
        self.client_cert, self.client_pin = peers.identity(self.controller)
        worker_cert, self.worker_pin = peers.identity(self.worker)
        self.listener = self.enterContext(peers.server(self.worker, port=0, loopback=True))
        thread = Thread(target=self.listener.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.listener.shutdown)
        peers.register(self.controller, "builder", worker_cert, self.worker_pin, address="127.0.0.1",
                       port=self.listener.server_address[1], loopback=True)
        peers.register(self.worker, "controller", self.client_cert, self.client_pin,
                       scopes=["view", "manage", "approve", "control"])
        self.spawned, self.held = [], {}
        self.addCleanup(lambda: [os.close(fd) for fd in self.held.values()])
        self.real_spawn = ci_dispatch.spawn
        self.enterContext(patch.object(ci_dispatch, "admission", return_value=None))
        self.enterContext(patch.object(ci_dispatch, "spawn", self.spawn))

    @staticmethod
    def write(repo, text):
        path = repo / ".kazeni/workflows/verify.yml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def spawn(self, engine, claim_name, lock):
        # The claim lock is held for the coordinator while it is started.
        with (engine.owner.tasks / "dispatch-in" / claim_name).with_suffix(".lock").open("rb") as other:
            self.assertFalse(acquire(other))
        # Like an inherited descriptor, a duplicate keeps the flock after the caller closes its copy.
        self.held[claim_name] = os.dup(lock.fileno())
        self.spawned.append(claim_name)

    def exit_coordinator(self, claim_name):
        os.close(self.held.pop(claim_name))

    def grant(self, **options):
        peers.grant_ci(self.worker, "controller", options.get("workflows", ["verify.yml"]),
                       options.get("ref", "refs/heads/main"), options.get("max_runs", 1),
                       job_commits=options.get("job_commits", []))

    def manifest(self, ref="HEAD", workflow_ref=None):
        return ci.plan(self.controller_repo, ref, "verify.yml", workflow_ref=workflow_ref)

    def coordinate(self, state="success"):
        """Run the worker coordinator with a fake engine that records a real run and task."""
        claim = self.spawned[-1]

        def run(engine, manifest, *, notify, cancelled, origin, **_):
            self.executed_jobs = manifest["workflow"]["jobs"]
            task_id, run_id = "1" * 24, "2" * 24
            task = engine.owner.tasks / task_id
            task.mkdir(mode=0o700)
            (task / "step-0.log").write_text("built\nok\n")
            (task / "artifact-0.bin").write_bytes(b"\x00binary")
            digest = hashlib.sha256(b"\x00binary").hexdigest()
            record(task, dict(state="closed", outcome=state, commit=manifest["commit"], created_at=0))
            path = engine.runs / run_id
            path.mkdir(mode=0o700)
            data = dict(manifest, id=run_id, state=state, created_at=1, origin=origin, images={},
                        jobs={"build": dict(state=state, task_id=task_id, steps=[{"name": "echo", "exit_code": 0}],
                                            artifacts=[dict(name="binary", size=7, sha256=digest)])})
            record(path, data)
            notify(data)
            self.origin = origin
            return data

        try:
            with patch.object(ci.CI, "run", run):
                return ci_dispatch.run_dispatched(self.worker_engine, claim)
        finally:
            self.exit_coordinator(claim)

    def test_requires_explicit_ci_grant_separate_from_desktop_scopes(self):
        reply = peers.call(self.controller, "builder", {"op": "ci_capacity"})
        self.assertEqual(reply, {"ok": False, "refused": True, "error": "Permission denied"})
        with self.assertRaises(ci_dispatch.NoWorker) as caught:
            ci_dispatch.dispatch(self.engine, self.manifest(), ["builder"])
        self.assertEqual(caught.exception.attempts, [("builder", "Permission denied")])
        self.assertEqual(self.spawned, [])
        with self.assertRaises(ValueError):
            peers.grant_ci(self.controller, "builder", ["verify.yml"], "main")  # outbound entry
        with self.assertRaises(ValueError):
            peers.grant_ci(self.worker, "controller", ["../x.yml"], "main")
        with self.assertRaises(ValueError):
            peers.grant_ci(self.worker, "controller", ["verify.yml"], "-main")
        with self.assertRaises(ValueError):
            peers.grant_ci(self.worker, "controller", ["verify.yml"], "main", 5)

    def test_end_to_end_status_logs_artifact_and_cancel_over_mtls(self):
        self.grant()
        record_ = ci_dispatch.dispatch(self.engine, self.manifest(), ["missing", "builder"])
        self.assertEqual((record_["worker"], record_["state"], record_["fingerprint"]),
                         ("builder", "starting", self.worker_pin))
        self.assertEqual(record_["workflow_commit"], git(self.worker_repo, "rev-parse", "main"))
        self.assertEqual(len(self.spawned), 1)
        self.assertEqual(self.coordinate(), 0)
        self.assertEqual(self.origin, dict(kind="peer", fingerprint=self.client_pin, dispatch=record_["id"]))
        status = ci_dispatch.status(self.engine, record_["id"])
        self.assertEqual(status["state"], "success")
        self.assertEqual(status["run"]["jobs"]["build"]["state"], "success")
        self.assertEqual(list(ci_dispatch.logs(self.engine, record_["id"])),
                         ["=== build [success] ===", "--- echo (exit 0) ---", "built", "ok"])
        self.assertEqual(ci_dispatch.artifact(self.engine, record_["id"], "build", "binary"), b"\x00binary")
        with self.assertRaises(ValueError):
            ci_dispatch.artifact(self.engine, record_["id"], "build", "other")
        self.assertEqual(ci_dispatch.cancel(self.engine, record_["id"])["state"], "success")
        self.assertEqual([r["id"] for r in ci_dispatch.records(self.engine)], [record_["id"]])
        audit = [json.loads(line) for line in
                 (self.worker_engine.owner.tasks / "access.jsonl").read_text().splitlines()]
        self.assertEqual([(e["op"], e["result"]) for e in audit],
                         [("ci_submit", "accepted"), ("ci_cancel", "requested")])

    def test_worker_uses_trusted_workflow_and_exact_commit(self):
        self.grant()
        # A controller commit that rewrites its own workflow cannot change the worker's checks.
        self.write(self.controller_repo, SPEC.replace("echo built", "curl attacker"))
        git(self.controller_repo, "commit", "-qam", "Rewrite workflow")
        with self.assertRaises(ci_dispatch.NoWorker) as caught:
            ci_dispatch.dispatch(self.engine, self.manifest(), ["builder"])
        self.assertEqual(caught.exception.attempts, [("builder", "Commit not available on this worker")])
        git(self.worker_repo, "fetch", "-q", self.controller_repo, "HEAD:refs/heads/topic")
        with self.assertRaises(ci_dispatch.NoWorker) as caught:
            ci_dispatch.dispatch(self.engine, self.manifest(), ["builder"])
        self.assertEqual(caught.exception.attempts,
                         [("builder", "Workflow differs from the worker's trusted revision")])
        accepted = ci_dispatch.dispatch(self.engine, self.manifest(workflow_ref="origin/main"), ["builder"])
        self.assertEqual(accepted["commit"], git(self.controller_repo, "rev-parse", "HEAD"))
        claim = json.loads((self.worker_engine.owner.tasks / "dispatch-in" / self.spawned[0]).read_text())
        self.assertEqual(claim["workflow_commit"], git(self.worker_repo, "rev-parse", "main"))

    def test_capacity_limits_and_lost_coordinator(self):
        self.grant()
        first = ci_dispatch.dispatch(self.engine, self.manifest(), ["builder"])
        capacity = peers.call(self.controller, "builder", {"op": "ci_capacity"})
        self.assertEqual((capacity["accepting"], capacity["reason"], capacity["active"]),
                         (False, "Remote run limit reached", 1))
        with self.assertRaises(ci_dispatch.NoWorker) as caught:
            ci_dispatch.dispatch(self.engine, self.manifest(), ["builder"])
        self.assertEqual(caught.exception.attempts, [("builder", "Remote run limit reached")])
        self.assertEqual(ci_dispatch.cancel(self.engine, first["id"])["state"], "starting")
        claim = self.worker_engine.owner.tasks / "dispatch-in" / self.spawned[0]
        self.assertTrue(claim.with_suffix(".cancel").exists())
        # A coordinator that exits before creating a run is reported, never left pending.
        self.exit_coordinator(self.spawned[0])
        self.assertEqual(ci_dispatch.status(self.engine, first["id"])["state"], "failed")
        self.assertTrue(peers.call(self.controller, "builder", {"op": "ci_capacity"})["accepting"])
        with patch.object(ci_dispatch, "admission", return_value="All worker VM slots are busy"):
            with self.assertRaises(ci_dispatch.NoWorker) as caught:
                ci_dispatch.dispatch(self.engine, self.manifest(), ["builder"])
        self.assertEqual(caught.exception.attempts, [("builder", "All worker VM slots are busy")])

    def test_cancel_before_start_and_untriggerable_workflow(self):
        self.grant()
        record_ = ci_dispatch.dispatch(self.engine, self.manifest(), ["builder"])
        claim = self.worker_engine.owner.tasks / "dispatch-in" / self.spawned[0]
        claim.with_suffix(".cancel").touch()
        self.assertEqual(ci_dispatch.run_dispatched(self.worker_engine, self.spawned[0]), 1)
        self.exit_coordinator(self.spawned[0])
        self.assertEqual(ci_dispatch.status(self.engine, record_["id"])["state"], "cancelled")
        self.write(self.worker_repo, PUSH_ONLY)
        git(self.worker_repo, "commit", "-qam", "Push only")
        with self.assertRaises(ci_dispatch.NoWorker) as caught:
            ci_dispatch.dispatch(self.engine, self.manifest(workflow_ref="HEAD"), ["builder"])
        self.assertEqual(caught.exception.attempts,
                         [("builder", "Workflow differs from the worker's trusted revision")])

    def test_idempotent_claims_isolation_and_reconciliation(self):
        self.grant()
        manifest = self.manifest()
        request = dict(op="ci_submit", dispatch="a" * 32, commit=manifest["commit"], workflow="verify.yml",
                       workflow_sha256=manifest["workflow_sha256"])
        first = peers.call(self.controller, "builder", request)
        self.assertTrue(first["accepted"])
        again = peers.call(self.controller, "builder", request)
        self.assertTrue(again["duplicate"])
        self.assertEqual(len(self.spawned), 1)
        changed = peers.call(self.controller, "builder", dict(request, workflow_sha256="0" * 64))
        self.assertEqual(changed["error"], "Dispatch ID already used for a different workflow")
        # Another registered controller cannot see or cancel this dispatch.
        entry = dict(ci=dict(workflows=["verify.yml"], workflow_ref="main", max_runs=1))
        other = ci_dispatch.handle(self.worker, {"op": "ci_status", "dispatch": "a" * 32}, entry, "f" * 64)
        self.assertEqual(other["state"], "absent")
        denied = ci_dispatch.handle(self.worker, {"op": "ci_cancel", "dispatch": "a" * 32}, entry, "f" * 64)
        self.assertEqual(denied["error"], "Unknown dispatch")

        # An uncertain submission is tombstoned on reconciliation so it can never start later.
        unknown = dict(id="b" * 32, worker="builder", fingerprint=self.worker_pin, commit=manifest["commit"],
                       workflow="verify.yml", workflow_sha256=manifest["workflow_sha256"],
                       created_at=0, state="unknown")
        ci_dispatch._save(self.engine, unknown)
        self.assertEqual(ci_dispatch.status(self.engine, "b" * 32)["state"], "not-started")
        late = peers.call(self.controller, "builder", dict(request, dispatch="b" * 32))
        self.assertEqual(late["error"], "Dispatch was abandoned by the controller")
        self.assertEqual(len(self.spawned), 1)

    def test_revoking_grant_or_changing_worker_certificate_blocks_requests(self):
        self.grant()
        record_ = ci_dispatch.dispatch(self.engine, self.manifest(), ["builder"])
        peers.revoke_ci(self.worker, "controller")
        with self.assertRaises(PermissionError):
            ci_dispatch.status(self.engine, record_["id"])
        with self.assertRaises(LookupError):
            peers.revoke_ci(self.worker, "controller")
        self.grant()
        ci_dispatch._save(self.engine, dict(record_, fingerprint="0" * 64, state="running"))
        with self.assertRaises(PermissionError):
            ci_dispatch.status(self.engine, record_["id"])

    def test_real_detached_coordinator_inherits_lock_and_fails_closed(self):
        self.grant()
        # Incomplete firmware settings stop the coordinator before any VM or run exists.
        with patch.object(ci_dispatch, "spawn", self.real_spawn), \
                patch.dict(os.environ, {"OVMF_CODE": str(self.root / "missing.fd")}):
            os.environ.pop("OVMF_VARS", None)
            record_ = ci_dispatch.dispatch(self.engine, self.manifest(), ["builder"])
        deadline = time.monotonic() + 60
        while (state := ci_dispatch.status(self.engine, record_["id"]))["state"] == "starting":
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.2)
        self.assertEqual(state["state"], "failed")
        self.assertEqual(state["error"], "Set both OVMF_CODE and OVMF_VARS to matching firmware files")
        self.assertEqual(list(self.worker_engine.runs.glob("*/status.json")), [])

    def test_rejects_malformed_requests_without_claiming(self):
        self.grant()
        for request in ({"op": "ci_submit"}, {"op": "ci_status", "dispatch": "../x"},
                        {"op": "ci_status", "dispatch": "a" * 32, "extra": 1},
                        dict(op="ci_submit", dispatch="c" * 32, commit="HEAD", workflow="verify.yml",
                             workflow_sha256="0" * 64),
                        dict(op="ci_submit", dispatch="c" * 32, commit="0" * 40, workflow="other.yml",
                             workflow_sha256="0" * 64)):
            with self.subTest(request=request):
                reply = peers.call(self.controller, "builder", request)
                self.assertEqual((reply["ok"], reply["refused"]), (False, True))
        self.assertEqual(list((self.worker_engine.owner.tasks / "dispatch-in").glob("*.json")), [])

    def test_individual_job_requires_a_separate_exact_commit_grant_and_trusted_job(self):
        mixed = SPEC.replace("runs_on: linux-x64", "runs_on: linux-x64\n    needs: [seed]") + """
  seed:
    runs_on: windows-x64
    steps:
      - run: Write-Output seed
"""
        self.write(self.worker_repo, mixed)
        git(self.worker_repo, "commit", "-qam", "Add Windows prerequisite")
        git(self.controller_repo, "fetch", "-q", "origin")
        manifest = self.manifest("origin/main")
        request = dict(op="ci_submit_job", dispatch="6" * 32, commit=manifest["commit"],
                       workflow="verify.yml", workflow_sha256=manifest["workflow_sha256"], job="build",
                       controller=self.client_pin)
        self.grant()
        self.assertEqual(peers.call(self.controller, "builder", request)["error"],
                         "Commit not granted for individual jobs")
        self.grant(job_commits=[manifest["commit"]])
        self.enterContext(patch("kazeni.vm.find_firmware"))
        self.enterContext(patch("kazeni.ci_dispatch.shutil.which", return_value="/usr/bin/qemu-system-x86_64"))
        for changes, error in [
                (dict(commit="9" * 40), "Commit not granted for individual jobs"),
                (dict(job="unknown"), "Unknown job in the trusted workflow"),
                (dict(workflow_sha256="0" * 64), "Workflow differs from the worker's trusted revision"),
                (dict(controller="0" * 64), "Controller certificate changed"),
                (dict(job=None), "Invalid job")]:
            with self.subTest(changes=changes):
                reply = peers.call(self.controller, "builder", dict(request, **changes))
                self.assertEqual(reply["error"], error)
        accepted = peers.call(self.controller, "builder", request)
        self.assertEqual((accepted["accepted"], accepted["job"]), (True, "build"))
        self.assertTrue(peers.call(self.controller, "builder", request)["duplicate"])
        whole = {key: value for key, value in request.items() if key != "job"}
        self.assertEqual(peers.call(self.controller, "builder", dict(whole, op="ci_submit"))["error"],
                         "Dispatch ID already used for a different workflow")
        unapproved = dict(whole, op="ci_submit", dispatch="7" * 32, commit="9" * 40)
        self.assertEqual(peers.call(self.controller, "builder", unapproved)["error"],
                         "Commit not granted to this controller")
        self.assertEqual(self.coordinate(), 0)
        self.assertEqual(self.origin["job"], "build")
        self.assertEqual(list(self.executed_jobs), ["build"])
        self.assertEqual(self.executed_jobs["build"]["needs"], [])

    def test_services_need_the_whole_workflow_and_the_workers_own_approval(self):
        self.approval_by_the_worker("services: {db: {image: 'demo:1'}}", "need a dispatch of the whole workflow")

    def test_a_job_container_needs_the_whole_workflow_and_the_workers_own_approval(self):
        self.approval_by_the_worker("container: demo:1", "needs a dispatch of the whole workflow")

    def approval_by_the_worker(self, field, refusal):
        self.write(self.worker_repo, SPEC.replace("    steps:", f"    {field}\n    steps:"))
        git(self.worker_repo, "commit", "-qam", "Add a service")
        git(self.controller_repo, "fetch", "-q", "origin")
        manifest = self.manifest("origin/main")
        self.grant(job_commits=[manifest["commit"]])
        self.enterContext(patch("kazeni.vm.find_firmware"))
        self.enterContext(patch("kazeni.ci_dispatch.shutil.which", return_value="/usr/bin/qemu-system-x86_64"))
        request = dict(op="ci_submit", dispatch="6" * 32, commit=manifest["commit"], workflow="verify.yml",
                       workflow_sha256=manifest["workflow_sha256"], controller=self.client_pin)
        reply = peers.call(self.controller, "builder", dict(request, op="ci_submit_job", job="build"))
        self.assertIn(refusal, reply["error"])
        with self.assertRaisesRegex(ValueError, "each worker approves for itself"):
            ci_distributed.create(self.engine, manifest, ["builder"])
        reply = peers.call(self.controller, "builder", request)
        self.assertIn("has not approved every container image", reply["error"])
        self.assertNotIn("demo", reply["error"])
        archive = self.root / "image.tar"
        archive.write_bytes(Fake().oci())
        ci_containers.add(self.worker_engine.owner.tasks, "demo:1", archive)
        self.assertTrue(peers.call(self.controller, "builder", request)["accepted"])

    def test_detached_scheduler_drives_the_peer_and_retrieves_the_artifact(self):
        manifest = self.manifest()
        self.grant(job_commits=[manifest["commit"]])
        self.enterContext(patch("kazeni.vm.find_firmware"))
        self.enterContext(patch("kazeni.ci_dispatch.shutil.which", return_value="/usr/bin/qemu-system-x86_64"))
        run = ci_distributed.create(self.engine, manifest, ["builder"])
        ci_distributed.resume(self.engine, run["id"])
        deadline = time.monotonic() + 15
        while not self.spawned:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.05)
        self.assertEqual(self.coordinate(), 0)
        while (result := ci_distributed.status(self.engine, run["id"]))["state"] == "running":
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.05)
        self.assertEqual(result["state"], "success")
        self.assertEqual(ci_distributed.artifact(self.engine, run["id"], "build", "binary"), b"\x00binary")


class Routing(unittest.TestCase):
    """Routing decisions with a scripted transport."""

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = root / "repo"
        repo.mkdir()
        git(repo, "init", "-q")
        Dispatch.write(repo, SPEC)
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "Checks")
        self.engine = ci.CI(repo, image=root / "image", state_dir=root / "state")
        self.manifest = ci.plan(repo)
        self.enterContext(patch.object(peers, "fingerprint", side_effect=lambda _o, n: n[0] * 64))
        self.calls = []

    def transport(self, script):
        def call(_owner, name, request, *, expected_fingerprint):
            self.assertEqual(expected_fingerprint, name[0] * 64)
            self.calls.append((name, request["op"]))
            outcome = script[(name, request["op"])]
            if isinstance(outcome, Exception):
                raise outcome
            if "state" in outcome:  # Workers echo the claim they are describing.
                return dict(dict(dispatch=request["dispatch"], commit=self.manifest["commit"]), **outcome)
            return outcome
        return call

    @staticmethod
    def capacity(**changes):
        return dict(ok=True, accepting=True, reason=None, platforms=["linux-x64"], workflows=["verify.yml"],
                    **changes)

    def test_skips_unreachable_full_and_refusing_workers_in_order(self):
        script = {("alpha", "ci_capacity"): OSError("down"),
                  ("beta", "ci_capacity"): dict(self.capacity(), accepting=False, reason="Worker is busy"),
                  ("gamma", "ci_capacity"): dict(self.capacity(), platforms=["windows-x64"]),
                  ("delta", "ci_capacity"): self.capacity(),
                  ("delta", "ci_submit"): dict(ok=False, refused=True, error="Commit not available on this worker"),
                  ("epsilon", "ci_capacity"): self.capacity(),
                  ("epsilon", "ci_submit"): dict(ok=True, accepted=True, state="starting", workflow_commit="w")}
        record_ = ci_dispatch.dispatch(self.engine, self.manifest,
                                       ["alpha", "beta", "gamma", "delta", "epsilon", "alpha"],
                                       call=self.transport(script))
        self.assertEqual(record_["worker"], "epsilon")
        self.assertEqual(self.calls, [("alpha", "ci_capacity"), ("beta", "ci_capacity"), ("gamma", "ci_capacity"),
                                      ("delta", "ci_capacity"), ("delta", "ci_submit"),
                                      ("epsilon", "ci_capacity"), ("epsilon", "ci_submit")])
        self.assertEqual([r["worker"] for r in ci_dispatch.records(self.engine)], ["epsilon"])

    def test_uncertain_submission_stops_routing(self):
        for outcome in (OSError("timeout"), dict(ok=False, error="Worker request failed")):
            with self.subTest(outcome=outcome):
                self.calls.clear()
                script = {("alpha", "ci_capacity"): self.capacity(), ("alpha", "ci_submit"): outcome,
                          ("beta", "ci_capacity"): self.capacity()}
                with self.assertRaises(ci_dispatch.Ambiguous) as caught:
                    ci_dispatch.dispatch(self.engine, self.manifest, ["alpha", "beta"],
                                         call=self.transport(script))
                self.assertEqual(caught.exception.record["state"], "unknown")
                self.assertEqual(ci_dispatch.load(self.engine, caught.exception.record["id"])["state"], "unknown")
                self.assertNotIn(("beta", "ci_capacity"), self.calls)

    def test_all_refused_never_runs_locally(self):
        script = {("alpha", "ci_capacity"): dict(ok=False, refused=True, error="Permission denied")}
        with patch.object(ci.CI, "run") as local:
            with self.assertRaises(ci_dispatch.NoWorker):
                ci_dispatch.dispatch(self.engine, self.manifest, ["alpha"], call=self.transport(script))
        local.assert_not_called()
        self.assertEqual(ci_dispatch.records(self.engine), [])

    def test_artifact_digest_is_verified_against_status(self):
        data = b"payload"
        run = dict(jobs={"build": dict(state="success", artifacts=[dict(name="binary", size=len(data),
                                                                       sha256=hashlib.sha256(data).hexdigest())])})
        ci_dispatch._save(self.engine, dict(id="d" * 32, worker="alpha", fingerprint="a" * 64,
                                            commit=self.manifest["commit"], created_at=0, state="running"))
        script = {("alpha", "ci_status"): dict(ok=True, state="success", run=run),
                  ("alpha", "ci_artifact"): dict(ok=True, data=base64.b64encode(b"tampered").decode())}
        with self.assertRaises(ValueError):
            ci_dispatch.artifact(self.engine, "d" * 32, "build", "binary", call=self.transport(script))

    def test_artifacts_above_the_peer_limit_are_refused_before_a_transfer(self):
        entry = dict(name="binary", size=artifact_cache.ARTIFACT_BYTES + 1, sha256="a" * 64)
        with self.assertRaisesRegex(ValueError, "4 MiB limit.*Download it on the worker"):
            ci_dispatch.worker_artifact(self.engine, dict(worker="alpha"), "build", "binary", entry,
                                        call=self.transport({}))
        run = dict(jobs={"build": dict(artifacts=[entry])})
        with patch.object(ci_dispatch, "_state", return_value=({}, run)), patch.object(ci_dispatch, "_permitted"):
            for check_only in (False, True):
                with self.assertRaisesRegex(ci_dispatch.Refused, "4 MiB limit"):
                    ci_dispatch._artifact(self.engine, None, None, "build", "binary", check_only=check_only)

    def test_malformed_worker_status_is_refused_without_changing_the_record(self):
        saved = dict(id="d" * 32, worker="alpha", fingerprint="a" * 64, commit=self.manifest["commit"],
                     created_at=0, state="running")
        for change in (dict(run=[1]), dict(run=dict(jobs={"build": "text"})), dict(run=dict(jobs=[])),
                       dict(run=dict(jobs={"build": dict(state="success", artifacts="x")})),
                       dict(run=dict(jobs={}, name="x" * ci_dispatch.RUN_BYTES)),
                       dict(commit="9" * 40), dict(dispatch="e" * 32), dict(state=["success"])):
            with self.subTest(change=str(change)[:80]):
                ci_dispatch._save(self.engine, saved)
                script = {("alpha", "ci_status"): dict(dict(ok=True, state="success"), **change)}
                with self.assertRaises(OSError):
                    ci_dispatch.status(self.engine, "d" * 32, call=self.transport(script))
                self.assertEqual(ci_dispatch.load(self.engine, "d" * 32), saved)

    def test_worker_logs_are_cleaned_and_bounded(self):
        record_ = dict(id="d" * 32, worker="alpha", fingerprint="a" * 64)

        def pages(*replies):
            source = iter(replies)
            return list(ci_dispatch.worker_logs(self.engine, record_, None,
                                                call=lambda *_a, **_k: dict(ok=True, **next(source))))

        self.assertEqual(pages(dict(entries=["\x1b]0;title\x07\x1b[2Jok\tdone"], next_offset=1),
                               dict(entries=["x" * 9000], next_offset=None)),
                         ["]0;title[2Jok\tdone", "x" * ci_dispatch.LOG_LINE_CHARS])
        for reply in (dict(entries=[], next_offset=1), dict(entries=["a"], next_offset=5000),
                      dict(entries=["a"], next_offset=True), dict(entries=[1], next_offset=None),
                      dict(entries="text", next_offset=None)):
            with self.subTest(reply=reply), self.assertRaises(ValueError):
                pages(reply)
        with patch.object(ci_dispatch, "LOG_TOTAL_CHARS", 10), self.assertRaises(ValueError):
            pages(dict(entries=["123456"], next_offset=1), dict(entries=["123456"], next_offset=2))

    def test_abandoned_claims_are_bounded_per_controller_and_expire(self):
        with patch.object(ci_dispatch, "MAX_ABANDONED", 2):
            mission = Mission(self.engine.owner.repo, image=self.engine.owner.image,
                              state_dir=self.engine.owner.tasks.parent)
            entry = dict(ci=dict(workflows=["verify.yml"], workflow_ref="main", max_runs=1))

            def abandon(digit, origin="f"):
                return ci_dispatch.handle(mission, dict(op="ci_abandon", dispatch=digit * 32), entry, origin * 64)

            self.assertEqual([abandon(d).get("state") for d in "112"], ["abandoned"] * 3)
            self.assertTrue(abandon("3")["refused"])
            self.assertEqual(abandon("3", "e")["state"], "abandoned")
            old = ci_dispatch._claim(self.engine, "f" * 64, "1" * 32)
            old.write_text(json.dumps(dict(json.loads(old.read_text()),
                                           created_at=time.time() - ci_dispatch.ABANDONED_AGE - 1)))
            self.assertEqual(abandon("3")["state"], "abandoned")
            self.assertFalse(old.exists())


if __name__ == "__main__":
    unittest.main()
