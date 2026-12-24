"""Regression tests for the per-job scheduling and recovery protocol."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from kazeni import ci, ci_dispatch, ci_distributed as scheduler, peers


class Distributed(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.engine = ci.CI(root, state_dir=root / "state")
        self.platforms = {"linux": "linux-x64", "windows": "windows-x64"}
        self.pins = {"linux": "1" * 64, "windows": "2" * 64}
        self.enterContext(patch.object(peers, "fingerprint", side_effect=lambda _, name: self.pins[name]))
        self.enterContext(patch.object(peers, "identity", return_value=(None, "3" * 64)))
        self.manifest = dict(commit="0" * 40, workflow_commit="0" * 40, workflow_sha256="0" * 64,
                             filename="verify.yml", workflow=dict(name="Verify", triggers=["manual"], jobs={}))
        self.job("build")
        self.job("windows-build", "windows-x64")
        self.job("join", needs=["build", "windows-build"])
        self.claims, self.calls, self.faults, self.busy = {}, [], {}, set()

    def job(self, name, platform="linux-x64", *, needs=()):
        self.manifest["workflow"]["jobs"][name] = dict(runs_on=platform, timeout_minutes=1, needs=list(needs), steps=[])

    def create(self):
        return scheduler.create(self.engine, self.manifest, list(self.pins))

    def advance(self, run):
        scheduler.advance(self.engine, run, call=self.call)

    def call(self, owner, worker, request, *, expected_fingerprint):
        self.assertEqual(expected_fingerprint, self.pins[worker])
        self.assertEqual(request["controller"], "3" * 64)
        op = request["op"]
        self.calls.append((worker, op, dict(request)))
        if error := self.faults.get((worker, op)):
            raise OSError(error)
        if op == "ci_job_capacity":
            if worker in self.busy:
                return dict(ok=False, refused=True, retryable=True, error="Worker busy")
            job = self.manifest["workflow"]["jobs"][request["job"]]
            if job["runs_on"] != self.platforms[worker]:
                return dict(ok=False, refused=True, error="Wrong platform")
            return dict(ok=True, accepting=True)
        dispatch = request["dispatch"]
        key = worker, dispatch
        if op == "ci_submit_job":
            self.assertNotIn(key, self.claims)
            self.claims[key] = dict(request, ok=True, accepted=True, state="starting")
        elif op == "ci_abandon":
            self.claims.setdefault(key, dict(ok=True, dispatch=dispatch, state="abandoned"))
        elif op == "ci_cancel":
            self.claims[key]["state"] = "cancelled"
        else:
            self.assertEqual(op, "ci_status")
        return dict(self.claims.get(key, dict(ok=True, dispatch=dispatch, state="absent")))

    def finish(self, item, state):
        claim = self.claims[(item["worker"], item["dispatch_id"])]
        claim.update(state=state, run=dict(id="a" * 24, jobs={claim["job"]: dict(state=state)}))

    def submissions(self):
        return [(worker, request["job"]) for worker, op, request in self.calls if op == "ci_submit_job"]

    def test_platform_placement_waits_for_all_prerequisites(self):
        run = self.create()
        jobs = run["jobs"]
        self.advance(run)
        self.assertEqual(self.submissions(), [("linux", "build"), ("windows", "windows-build")])
        self.finish(jobs["build"], "success")
        self.advance(run)
        self.assertEqual(jobs["join"]["state"], "pending")
        self.finish(jobs["windows-build"], "success")
        self.advance(run)
        self.assertEqual(self.submissions()[-1], ("linux", "join"))
        self.finish(jobs["join"], "success")
        self.advance(run)
        self.assertEqual(run["state"], "success")

    def test_refuses_jobs_that_need_files_from_other_jobs(self):
        self.manifest["workflow"]["jobs"]["join"]["inputs"] = [dict(job="build", name="app", path="app")]
        with self.assertRaisesRegex(ValueError, "Job join uses artifacts.*Dispatch the whole workflow"):
            self.create()
        self.assertEqual(self.calls, [])

    def test_refuses_jobs_with_service_containers(self):
        self.manifest["workflow"]["jobs"]["build"]["services"] = {"db": dict(image="docker.io/library/demo:1", ports=[])}
        with self.assertRaisesRegex(ValueError, "Dispatch the whole workflow to one worker"):
            self.create()

    def test_busy_worker_waits_and_failed_prerequisite_skips_dependents(self):
        run = self.create()
        self.busy.add("windows")
        self.advance(run)
        self.assertEqual(self.submissions(), [("linux", "build")])
        self.assertEqual(run["jobs"]["windows-build"]["waiting"]["windows"], "Worker busy")
        self.busy.clear()
        self.finish(run["jobs"]["build"], "failed")
        self.advance(run)
        self.assertEqual(run["jobs"]["join"]["state"], "skipped")
        self.finish(run["jobs"]["windows-build"], "success")
        self.advance(run)
        self.assertEqual(run["state"], "failed")
        self.assertEqual(self.submissions(), [("linux", "build"), ("windows", "windows-build")])

    def test_malformed_worker_reply_blocks_only_that_job(self):
        run = self.create()
        jobs = run["jobs"]
        self.advance(run)
        self.finish(jobs["build"], "success")
        self.claims[("windows", jobs["windows-build"]["dispatch_id"])].update(
            state="success", run=dict(id="a" * 24, jobs={"windows-build": "text"}))
        self.advance(run)
        self.assertEqual(jobs["build"]["state"], "success")
        self.assertEqual((run["state"], jobs["windows-build"]["state"]), ("blocked", "starting"))
        self.assertIn("invalid", jobs["windows-build"]["error"])

    def test_uncertain_job_is_reconciled_without_replay(self):
        run = self.create()
        call = self.call

        def response_lost(owner, worker, request, **kwargs):
            result = call(owner, worker, request, **kwargs)
            if request["op"] == "ci_submit_job":
                raise OSError("Lost response")
            return result

        scheduler.advance(self.engine, run, call=response_lost)
        job = run["jobs"]["build"]
        self.assertEqual(job["state"], "unknown")
        self.assertEqual(self.submissions(), [("linux", "build")])
        self.faults[("linux", "ci_status")] = "Down"
        self.advance(run)
        self.assertEqual(run["state"], "blocked")
        self.assertEqual(self.submissions(), [("linux", "build")])
        self.faults.clear()
        # A fresh coordinator uses the durable claim after an interruption.
        run = ci_dispatch.load(self.engine, run["id"])
        self.advance(run)
        self.assertEqual(self.submissions(), [("linux", "build"), ("windows", "windows-build")])
        self.assertEqual(run["jobs"]["build"]["state"], "starting")

    def test_absence_tombstone_precedes_any_new_submission(self):
        run = self.create()
        self.faults[("linux", "ci_submit_job")] = "Lost request"
        self.advance(run)
        first = run["jobs"]["build"]["dispatch_id"]
        self.faults.clear()
        self.calls.clear()
        self.advance(run)
        self.assertEqual([op for _, op, _ in self.calls][:4],
                         ["ci_status", "ci_abandon", "ci_job_capacity", "ci_submit_job"])
        self.assertEqual(self.claims[("linux", first)]["state"], "abandoned")
        self.assertNotEqual(run["jobs"]["build"]["dispatch_id"], first)

    def test_cancellation_reconciles_then_stops_accepted_jobs_without_new_work(self):
        run = self.create()
        self.advance(run)
        with patch.object(ci_dispatch, "coordinator"):
            self.assertEqual(scheduler.cancel(self.engine, run["id"])["state"], "cancelling")
        self.advance(run)
        self.assertEqual({job["state"] for job in run["jobs"].values()}, {"cancelled"})
        self.assertEqual(run["state"], "cancelled")
        self.assertEqual(self.submissions(), [("linux", "build"), ("windows", "windows-build")])

    def test_rejecting_all_workers_never_launches_locally(self):
        self.platforms = dict(linux=None, windows=None)
        with patch.object(ci.CI, "run") as local:
            run = self.create()
            self.advance(run)
        local.assert_not_called()
        self.assertEqual({name: job["state"] for name, job in run["jobs"].items()},
                         dict(build="failed", **{"windows-build": "failed", "join": "skipped"}))
        self.assertEqual(run["state"], "failed")
        self.assertEqual(self.submissions(), [])
