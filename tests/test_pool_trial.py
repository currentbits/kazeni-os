"""VM-free checks of the handoff trial fixture, observations and TLS faults."""
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from kazeni import compute_pool, pool_jobs, pool_placement, pool_worker
from kazeni.controller import Controller
from kazeni.mission import Mission
from scripts import pool_trial as trial
from tests.test_agent_dispatch import DispatchFixture

REQUEST = "8" * 32


class TrialFixture(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.root / "project"
        self.commit = trial.make_project(self.repo)
        self.mission = Mission(self.repo, state_dir=self.root / "state")

    def test_independently_created_checkouts_match(self):
        other = self.root / "second"
        self.assertEqual(self.commit, trial.make_project(other))
        self.assertTrue(trial.clean_checkout(self.repo, self.commit))
        self.assertEqual(trial.git(self.repo, "ls-files", "--stage"), trial.git(other, "ls-files", "--stage"))

    def test_verification_checks_the_fixture_in_a_separate_clone(self):
        greeting = self.repo / "greeting.sh"
        for label, script in (("ready", trial.READY), ("unexpected", "echo different\n")):
            with self.subTest(label=label):
                greeting.write_text(script)
                data = trial.git(self.repo, "diff")
                greeting.write_text(trial.GREETING)
                record = dict(patch=data.decode(), size=len(data), sha256=sha256(data).hexdigest(),
                              commit=self.commit, stale=False)
                if label == "ready":
                    trial.verify_patch(self.mission, record, self.root / label)
                else:
                    with self.assertRaisesRegex(RuntimeError, "Unexpected fixture contents"):
                        trial.verify_patch(self.mission, record, self.root / label)
                self.assertTrue(trial.clean_checkout(self.repo, self.commit))

    def test_evidence_and_queue_observation_do_not_advance_the_journal(self):
        review = compute_pool.review(self.mission, [], local_model=trial.MODEL)
        compute_pool.enable(self.mission, review["review"])
        with patch.object(pool_placement, "local_capacity", return_value=dict(
                blocked=False, available=0, reason="Private local detail", queued=0)), patch.object(pool_jobs, "_wake"):
            pool_jobs.submit(self.mission, REQUEST, "Private prompt", title="Private title", commit=self.commit)
        with patch.object(pool_jobs, "_advance") as advance, patch.object(pool_jobs, "_wake") as wake:
            observed = trial.evidence(self.mission, "controller", REQUEST, self.commit)
            self.assertGreaterEqual(observed.pop("request_age_s"), 0)
            self.assertEqual(observed, dict(role="controller", state="queued", placement=None, sessions=0,
                                             fixture_unchanged=True, all_clean=True, vm_starts=0, total_vm_starts=0))
            with pool_jobs._directory(self.mission) as fd:
                job = pool_jobs._read(fd, REQUEST)
                job.update(worker="local", task="c" * 24)
                pool_jobs._save(fd, job, "running", "Private local detail")
            self.assertEqual(trial.wait_for_placement(self.mission, REQUEST)["worker"], "local")
            advance.assert_not_called()
            wake.assert_not_called()


class TrialTransport(DispatchFixture):
    def test_incompatible_listener_disqualifies_only_the_worker_forecast(self):
        self.grant()
        with trial.worker_faults(self.worker, incompatible=True):
            row = self.pool_capacity()
        self.assertFalse(row["compatible"])
        self.assertEqual(row["reason"], "Unsupported pool capability")
        self.assertTrue(self.pool_capacity()["compatible"])
        self.assertFalse(trial.agent_dispatch.inbound(self.worker))

    def test_lost_reply_and_reconciliation_hold_preserve_one_claim_across_restart(self):
        self.grant()
        review = compute_pool.review(self.controller, ["builder"], local_model=trial.MODEL)
        compute_pool.enable(self.controller, review["review"])

        def start(_mission, _control, _settings, claim, *_slots):
            self.sessions.states[claim["task"]] = dict(
                id=claim["task"], commit=claim["commit"], pool_dispatch=claim["assignment_sha256"], state="running",
            )

        capacity = dict(blocked=False, available=0, reason="Controller slot occupied", queued=0)
        with patch.object(pool_worker, "_start", side_effect=start) as launch, \
                patch.object(pool_placement, "local_capacity", return_value=capacity), \
                patch.object(Controller, "prepare", return_value=self.commit), patch.object(pool_jobs, "_wake"):
            with trial.worker_faults(self.worker, drop_id=REQUEST, hold_reconciliation=True) as dropped:
                row = pool_jobs.submit(self.controller, REQUEST, trial.PROMPT, commit=self.commit)
                self.assertEqual((row["state"], row["worker"], row["task"]), ("checking", "builder", None))
                capacity["available"] = 1
                reopened = Mission(self.controller.repo, image=self.controller.image,
                                   state_dir=self.controller.state_dir)
                self.assertEqual(pool_jobs.status(reopened, REQUEST)["state"], "checking")
                self.assertEqual(len(dropped), 1)
            task = dropped[0][1]["task"]
            replay = pool_jobs.submit(reopened, REQUEST, trial.PROMPT, commit=self.commit)
            self.assertEqual((replay["state"], replay["worker"], replay["task"]), ("running", "builder", task))
            self.sessions.states[task].update(state="closed", outcome="expired")
            expired = pool_jobs.status(reopened, REQUEST)
            self.assertEqual((expired["state"], expired["worker"], expired["task"]), ("failed", "builder", task))
            launch.assert_called_once()
            self.assertEqual(len(trial.agent_dispatch.inbound(self.worker)), 1)
