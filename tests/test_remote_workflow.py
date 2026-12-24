"""Sequential remote workflows over real loopback peer TLS, agent_dispatch and remote_handoff."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

from kazeni import agent_dispatch, peers, remote_handoff, remote_workflow
from kazeni.controller import git_env
from kazeni.mission import Mission

FIRST = b"diff --git a/README b/README\n--- a/README\n+++ b/README\n@@ -1 +1,2 @@\n project\n+first\n"
SECOND = FIRST + b"diff --git a/NOTES b/NOTES\n--- /dev/null\n+++ b/NOTES\n@@ -0,0 +1 @@\n+second\n"
THIRD = SECOND + b"diff --git a/TODO b/TODO\n--- /dev/null\n+++ b/TODO\n@@ -0,0 +1 @@\n+third\n"


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, "-c", "user.name=T", "-c", "user.email=t@example.invalid",
                                    *args], env=git_env(), stderr=subprocess.DEVNULL).decode().strip()


class Sessions:
    """A worker's VM sessions without KVM or model calls."""

    def __init__(self, export):
        self.export, self.launched, self.handoffs, self.states, self.agent = export, [], [], {}, {}

    def _new(self, record):
        task_id = f"{len(self.launched) + len(self.handoffs):024x}"
        record["id"] = task_id
        self.states[task_id] = dict(state="running")
        return {"id": task_id}

    def launch_agent(self, title, lease, **kwargs):
        record = dict(kwargs, title=title, lease=lease)
        task = self._new(record)
        self.launched.append(record)
        return task

    def handoff(self, grant, claim, prompt, title, data, key=""):
        record = dict(commit=claim["commit"], prompt=prompt, title=title, patch=data, dispatch=claim["dispatch"])
        task = self._new(record)
        self.handoffs.append(record)
        return task

    def status(self, task_id):
        if task_id not in self.states:
            raise LookupError(task_id)
        return self.states[task_id]

    def cancel(self, task_id):
        self.states[task_id] = dict(state="closed", outcome="cancelled")

    def patch(self, task_id):
        if self.states[task_id] != dict(state="closed", outcome="success"):
            raise ValueError("No completed patch for this task")
        return self.export

    def finish(self, task_id=None, outcome="success"):
        task_id = task_id or (self.launched + self.handoffs)[-1]["id"]
        self.states[task_id] = dict(state="closed", outcome=outcome)
        self.agent[task_id] = "finished"

    def all(self):
        return self.launched + self.handoffs


class Workflow(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.image = self.root / "image"
        self.image.write_bytes(b"image")
        repo = self.root / "controller"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        (repo / "README").write_text("project\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "Start")
        self.commit = git(repo, "rev-parse", "HEAD")
        self.repo = repo
        self.controller = Mission(repo, image=self.image, state_dir=self.root / "controller-state")
        self.client_cert, self.client_pin = peers.identity(self.controller)
        self.sessions, self.listeners = {}, {}
        self.alpha = self.worker("alpha", FIRST)
        self.beta = self.worker("beta", SECOND)
        self.gamma = self.worker("gamma", THIRD)
        self.enterContext(patch.object(agent_dispatch, "host_available", return_value=(2, "")))
        self.enterContext(patch.object(agent_dispatch, "agent_state",
                                       lambda m, task: self.sessions[m.repo].agent.get(task)))
        self.enterContext(patch.object(remote_handoff, "launch",
                                       lambda m, *a, **k: self.sessions[m.repo].handoff(*a, **k)))
        self.grant(self.alpha, handoff=False)
        self.grant(self.beta)
        self.grant(self.gamma)

    def worker(self, name, export):
        repo = self.root / name
        subprocess.check_call(["git", "clone", "-q", self.repo, repo], env=git_env(), stderr=subprocess.DEVNULL)
        mission = Mission(repo, image=self.image, state_dir=self.root / f"{name}-state")
        sessions = Sessions(export)
        mission.launch_agent = sessions.launch_agent
        mission.patch = sessions.patch
        mission.cancel = sessions.cancel
        mission._owner.status = sessions.status
        self.sessions[mission.repo] = sessions
        cert, pin = peers.identity(mission)
        listener = self.enterContext(peers.server(mission, port=0, loopback=True))
        thread = Thread(target=listener.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(listener.shutdown)
        self.listeners[name] = (cert, pin, listener.server_address[1])
        peers.register(self.controller, name, cert, pin, address="127.0.0.1", port=listener.server_address[1],
                       loopback=True)
        peers.register(mission, "controller", self.client_cert, self.client_pin, scopes=["status"])
        return mission

    def grant(self, mission, handoff=True, **options):
        settings = dict(provider="local", model="qwen-coder", commits=[self.commit],
                        endpoint="http://127.0.0.1:11434/v1", max_agents=2)
        settings.update(options)
        return peers.grant_agents(mission, "controller", handoff=handoff, **settings)

    def stages(self, workers=("alpha", "beta", "gamma")):
        return [dict(worker=name, title=f"Stage {i + 1}", prompt=f"Do part {i + 1}") for i, name in enumerate(workers)]

    def plan(self, workers=("alpha", "beta", "gamma"), **options):
        settings = dict(commit=self.commit, title="Pipeline", automatic_transfer=True)
        settings.update(options)
        return remote_workflow.plan(self.controller, self.stages(workers), **settings)

    def step(self, workflow, **kwargs):
        return remote_workflow.step(self.controller, workflow["id"], **kwargs)

    def of(self, mission):
        return self.sessions[mission.repo]

    def states(self, workflow):
        return [s["state"] for s in workflow["stages"]]

    # Review ------------------------------------------------------------------

    def test_review_validation(self):
        plan = remote_workflow.plan
        with self.assertRaisesRegex(ValueError, "2 to 6 stages"):
            plan(self.controller, self.stages(["alpha"]), commit=self.commit)
        with self.assertRaisesRegex(ValueError, "different worker"):
            plan(self.controller, self.stages(["alpha", "beta", "beta"]), commit=self.commit)
        with self.assertRaisesRegex(ValueError, "base commit"):
            plan(self.controller, self.stages(), commit="0" * 40)
        with self.assertRaisesRegex(ValueError, "capacity wait"):
            plan(self.controller, self.stages(), commit=self.commit, wait=10)
        with self.assertRaisesRegex(ValueError, "registered worker"):
            plan(self.controller, self.stages(["alpha", "nobody"]), commit=self.commit)
        long = self.stages(["alpha", "beta"])
        long[1]["prompt"] = "x" * (remote_handoff.PROMPT_BYTES + 1)
        with self.assertRaisesRegex(ValueError, "Stage 2: enter a task"):
            plan(self.controller, long, commit=self.commit)
        with self.assertRaisesRegex(ValueError, "automatic_transfer"):
            plan(self.controller, self.stages(), commit=self.commit, automatic_transfer="yes")
        self.assertEqual(remote_workflow.workflows(self.controller), [])

    def test_successors_need_an_existing_handoff_grant(self):
        self.grant(self.gamma, handoff=False)
        rows = remote_workflow.check(self.controller, self.stages(), self.commit)
        self.assertEqual([r["ok"] for r in rows], [True, True, False])
        self.assertEqual(rows[2]["reason"], "worker does not accept patch handoffs")
        with self.assertRaisesRegex(ValueError, r"stage 3 \(gamma\): worker does not accept patch handoffs"):
            self.plan()
        # The first stage needs no handoff grant, only the commit.
        self.assertTrue(self.plan(workers=("alpha", "beta")))
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "Unreviewed")
        other = git(self.repo, "rev-parse", "HEAD")
        rows = remote_workflow.check(self.controller, self.stages(["alpha", "beta"]), other)
        self.assertEqual([r["reason"] for r in rows], ["commit not in the worker's reviewed list"] * 2)

    def test_plan_saves_pins_and_hides_prompts(self):
        workflow = self.plan()
        self.assertEqual(self.states(workflow), ["waiting", "pending", "pending"])
        self.assertEqual(workflow["state"], "running")
        self.assertTrue(workflow["automatic_transfer"])
        self.assertEqual([e["enabled"] for e in workflow["transfer_log"]], [True])
        self.assertNotIn("prompt", workflow["stages"][0])
        self.assertEqual(workflow["stages"][1]["fingerprint"], self.listeners["beta"][1])
        path = remote_workflow._path(self.controller, workflow["id"])
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(path.read_text())["stages"][2]["prompt"], "Do part 3")
        self.assertEqual(self.of(self.alpha).all(), [])

    # Coordination ------------------------------------------------------------

    def test_three_stages_transfer_cumulative_patches(self):
        workflow = self.plan()
        workflow = self.step(workflow)
        self.assertEqual(self.states(workflow), ["running", "pending", "pending"])
        first, = self.of(self.alpha).launched
        self.assertEqual((first["expected_commit"], first["prompt"], first["title"]), (self.commit, "Do part 1", "Stage 1"))
        record = agent_dispatch.load(self.controller, workflow["stages"][0]["dispatch"])
        self.assertEqual((record["workflow"], record["workflow_stage"]), (workflow["id"], 0))
        self.assertEqual(self.states(self.step(workflow)), ["running", "pending", "pending"])

        self.of(self.alpha).finish()
        workflow = self.step(workflow)
        self.assertEqual(self.states(workflow), ["finished", "running", "pending"])
        second, = self.of(self.beta).handoffs
        self.assertEqual((second["commit"], second["patch"], second["prompt"]), (self.commit, FIRST, "Do part 2"))
        stage = workflow["stages"][1]
        handoff = remote_handoff.load(self.controller, stage["handoff"])
        self.assertEqual(handoff["workflow_id"], workflow["id"])
        self.assertEqual(stage["transferred"]["size"], len(FIRST))
        self.assertEqual(handoff["source"], workflow["stages"][0]["dispatch"])

        self.of(self.beta).finish()
        workflow = self.step(workflow)
        self.assertEqual(self.states(workflow), ["finished", "finished", "running"])
        third, = self.of(self.gamma).handoffs
        self.assertEqual(third["patch"], SECOND)

        self.of(self.gamma).finish()
        workflow = self.step(workflow)
        self.assertEqual((workflow["state"], workflow["current"], workflow["progress"]["finished"]),
                         ("finished", None, 3))
        self.assertEqual(remote_workflow.patch(self.controller, workflow["id"]), THIRD)
        self.assertEqual(remote_workflow.patch(self.controller, workflow["id"], 0), FIRST)
        self.assertEqual(len(self.of(self.beta).handoffs) + len(self.of(self.gamma).handoffs), 2)

    def test_holds_without_opt_in_until_enabled(self):
        workflow = self.plan(automatic_transfer=False)
        self.step(workflow)
        self.of(self.alpha).finish()
        workflow = self.step(workflow)
        self.assertEqual(workflow["state"], "held")
        self.assertEqual(self.states(workflow), ["finished", "held", "pending"])
        self.assertEqual(remote_handoff.records(self.controller), [])  # nothing fetched or sent
        self.assertEqual(remote_workflow.run(self.controller, workflow["id"], sleep=lambda _: None)["state"], "held")

        started = []

        class Process:
            pid = 42

            def wait(self):
                return 0

        def popen(command, **kwargs):
            started.append(command)
            return Process()

        workflow = remote_workflow.set_transfer(self.controller, workflow["id"], True, popen=popen)
        self.assertEqual(started[0][-4:], ["--state-dir", str(self.controller._owner.tasks.parent), "run",
                                           workflow["id"]])
        self.assertEqual([e["enabled"] for e in workflow["transfer_log"]], [False, True])
        workflow = self.step(workflow)
        self.assertEqual(self.states(workflow), ["finished", "running", "pending"])

    def test_revoking_transfer_stops_the_next_submission(self):
        workflow = self.plan()
        self.step(workflow)
        remote_workflow.set_transfer(self.controller, workflow["id"], False)
        self.of(self.alpha).finish()
        workflow = self.step(workflow)
        self.assertEqual(self.states(workflow)[1], "held")
        self.assertEqual(self.of(self.beta).handoffs, [])

    def test_revoked_after_fetch_never_submits(self):
        workflow = self.plan()
        self.step(workflow)
        self.of(self.alpha).finish()
        original = remote_handoff.capacity

        def revoke_then_probe(*args, **kwargs):
            remote_workflow.set_transfer(self.controller, workflow["id"], False)
            return original(*args, **kwargs)

        with patch.object(remote_handoff, "capacity", revoke_then_probe):
            workflow = self.step(workflow)
        self.assertEqual(self.states(workflow)[1], "waiting")
        self.assertEqual(self.of(self.beta).handoffs, [])
        self.assertEqual(self.states(self.step(workflow))[1], "held")

    def test_waits_for_paused_worker_then_continues(self):
        workflow = self.plan()
        self.step(workflow)
        agent_dispatch.set_accepting(self.beta, False)
        self.of(self.alpha).finish()
        workflow = self.step(workflow)
        self.assertEqual(self.states(workflow), ["finished", "waiting", "pending"])
        self.assertIn("beta", workflow["stages"][1]["error"])
        self.assertEqual(self.of(self.beta).handoffs, [])
        # A paused worker still passes the review check: the coordinator waits.
        self.assertTrue(all(r["ok"] for r in remote_workflow.check(self.controller, self.stages(), self.commit)))
        agent_dispatch.set_accepting(self.beta, True)
        self.assertEqual(self.states(self.step(workflow))[1], "running")

    def test_wait_is_bounded_and_stops_the_workflow(self):
        workflow = self.plan(wait=60)
        self.step(workflow)
        self.grant(self.beta, max_agents=1)
        busy = agent_dispatch.dispatch(self.controller, ["beta"], commit=self.commit, prompt="Occupy")
        self.of(self.alpha).finish()
        workflow = self.step(workflow)
        stage = workflow["stages"][1]
        self.assertEqual(stage["state"], "waiting")
        self.assertIn("Grant concurrency limit reached", stage["error"])
        workflow = self.step(workflow, now=stage["waiting_since"] + 61)
        self.assertEqual(self.states(workflow), ["finished", "expired", "skipped"])
        self.assertEqual(workflow["state"], "failed")
        # The workflow's unsent review is released, so the owner may continue manually.
        with self.assertRaises(LookupError):
            remote_handoff.load(self.controller, stage["handoff"])
        manual = remote_handoff.fetch(self.controller, workflow["stages"][0]["dispatch"])
        self.assertIsNone(manual["workflow_id"])
        self.assertEqual(self.of(self.beta).handoffs, [])
        self.assertTrue(busy)

    def test_failed_stage_stops_the_workflow(self):
        workflow = self.plan()
        self.step(workflow)
        self.of(self.alpha).finish(outcome="failure")
        workflow = self.step(workflow)
        self.assertEqual(self.states(workflow), ["failed", "skipped", "skipped"])
        self.assertEqual(workflow["state"], "failed")
        self.assertEqual(remote_handoff.records(self.controller), [])
        with self.assertRaises(ValueError):
            remote_workflow.patch(self.controller, workflow["id"])

    def test_uncertain_handoff_is_reconciled_never_resubmitted(self):
        workflow = self.plan()
        self.step(workflow)
        self.of(self.alpha).finish()

        def lost_before_claim(mission, name, request, **kwargs):
            if request["op"] == "agent_submit":
                raise OSError("connection lost")
            return peers.call(mission, name, request, **kwargs)

        workflow = self.step(workflow, call=lost_before_claim)
        stage = workflow["stages"][1]
        self.assertEqual((stage["state"], stage["attempts"]), ("unknown", 1))
        lost = stage["dispatch"]
        # The worker confirms it never claimed the ID: the attempt is tombstoned, then sent again.
        workflow = self.step(workflow)
        self.assertEqual(workflow["stages"][1]["state"], "waiting")
        self.assertEqual(agent_dispatch.load(self.controller, lost)["state"], "not-started")
        workflow = self.step(workflow)
        self.assertEqual((workflow["stages"][1]["state"], workflow["stages"][1]["attempts"]), ("running", 2))
        self.assertEqual(len(self.of(self.beta).handoffs), 1)

    def test_reply_lost_after_acceptance_runs_once(self):
        workflow = self.plan()
        self.step(workflow)
        self.of(self.alpha).finish()

        def lost_reply(mission, name, request, **kwargs):
            reply = peers.call(mission, name, request, **kwargs)
            if request["op"] == "agent_submit":
                raise OSError("reply lost")
            return reply

        self.assertEqual(self.states(self.step(workflow, call=lost_reply))[1], "unknown")
        self.assertEqual(self.states(self.step(workflow))[1], "running")
        self.assertEqual(len(self.of(self.beta).handoffs), 1)

    def test_first_stage_ambiguity_is_not_resubmitted(self):
        workflow = self.plan()

        def lost_reply(mission, name, request, **kwargs):
            reply = peers.call(mission, name, request, **kwargs)
            if request["op"] == "agent_submit":
                raise OSError("reply lost")
            return reply

        self.assertEqual(self.states(self.step(workflow, call=lost_reply))[0], "unknown")
        self.assertEqual(self.states(self.step(workflow))[0], "running")
        self.assertEqual(len(self.of(self.alpha).launched), 1)

    def test_restart_after_crash_mid_submit_reconciles(self):
        workflow = self.plan()
        self.step(workflow)
        self.of(self.alpha).finish()
        with patch.object(remote_handoff, "submit", side_effect=RuntimeError("coordinator killed")):
            with self.assertRaises(RuntimeError):
                self.step(workflow)
        workflow = remote_workflow.load(self.controller, workflow["id"])
        self.assertEqual(workflow["stages"][1]["state"], "submitting")
        handoff = workflow["stages"][1]["handoff"]
        # The handoff shows nothing was sent, so the restarted coordinator may submit it.
        workflow = self.step(workflow)
        self.assertEqual(workflow["stages"][1]["state"], "waiting")
        workflow = self.step(workflow)
        self.assertEqual((workflow["stages"][1]["state"], workflow["stages"][1]["handoff"]), ("running", handoff))
        self.assertEqual(len(self.of(self.beta).handoffs), 1)

    def test_missing_linked_dispatch_stays_unknown(self):
        workflow = self.plan()
        self.step(workflow)
        self.of(self.alpha).finish()

        def vanish(mission, name, request, **kwargs):
            if request["op"] == "agent_submit":
                for path in agent_dispatch._records(mission).glob("*.json"):
                    if json.loads(path.read_bytes()).get("handoff"):
                        path.unlink()
                raise RuntimeError("controller crashed mid-submit")
            return peers.call(mission, name, request, **kwargs)

        with self.assertRaises(RuntimeError):
            self.step(workflow, call=vanish)
        self.assertEqual(self.states(remote_workflow.load(self.controller, workflow["id"]))[1], "submitting")
        workflow = self.step(workflow)
        self.assertEqual(workflow["stages"][1]["state"], "unknown")
        for _ in range(3):
            workflow = self.step(workflow)
        self.assertEqual(workflow["stages"][1]["state"], "unknown")
        self.assertEqual(self.of(self.beta).handoffs, [])
        submits = []
        self.step(workflow, call=lambda m, n, r, **k: submits.append(r["op"]) or peers.call(m, n, r, **k))
        self.assertNotIn("agent_submit", submits)

    def test_changed_registration_fails_closed(self):
        workflow = self.plan()
        self.step(workflow)
        cert, pin, port = self.listeners["beta"]
        peers.revoke(self.controller, "beta")
        peers.register(self.controller, "beta", cert, pin, address="127.0.0.1",
                       port=port + 1 if port < 65535 else port - 1, loopback=True)
        self.of(self.alpha).finish()
        workflow = self.step(workflow)
        self.assertEqual(self.states(workflow), ["finished", "failed", "skipped"])
        self.assertIn("registration changed since review", workflow["stages"][1]["error"])
        self.assertEqual(self.of(self.beta).handoffs, [])

    def test_revoked_handoff_grant_fails_closed(self):
        workflow = self.plan()
        self.step(workflow)
        self.grant(self.beta, handoff=False)
        self.of(self.alpha).finish()
        workflow = self.step(workflow)
        self.assertEqual(self.states(workflow), ["finished", "failed", "skipped"])
        self.assertIn("does not accept patch handoffs", workflow["stages"][1]["error"])

    # Manual handoffs ---------------------------------------------------------

    def test_manual_handoff_of_a_stage_is_never_adopted(self):
        workflow = self.plan()
        workflow = self.step(workflow)
        self.of(self.alpha).finish()
        source = agent_dispatch.status(self.controller, workflow["stages"][0]["dispatch"])
        manual = remote_handoff.fetch(self.controller, source["id"])
        workflow = self.step(workflow)
        self.assertEqual(self.states(workflow), ["finished", "failed", "skipped"])
        self.assertIn("handoff", workflow["stages"][1]["error"])
        self.assertIsNone(workflow["stages"][1]["handoff"])
        self.assertEqual(remote_handoff.load(self.controller, manual["id"])["state"], "review")
        self.assertEqual(self.of(self.beta).handoffs, [])

    def test_workflow_handoff_cannot_be_taken_manually(self):
        workflow = self.plan()
        self.step(workflow)
        agent_dispatch.set_accepting(self.beta, False)
        self.of(self.alpha).finish()
        workflow = self.step(workflow)
        stage = workflow["stages"][1]
        self.assertEqual(stage["state"], "waiting")
        with self.assertRaises(ValueError):
            remote_handoff.fetch(self.controller, workflow["stages"][0]["dispatch"])
        with self.assertRaises(ValueError):
            remote_handoff.submit(self.controller, stage["handoff"], ["beta"], prompt="Manual",
                                  reviewed_sha256=stage["transferred"]["sha256"])
        with self.assertRaises(ValueError):
            remote_handoff.discard(self.controller, stage["handoff"])
        self.assertEqual(self.of(self.beta).handoffs, [])
        # Cancelling the workflow removes its own unsent review.
        workflow = remote_workflow.cancel(self.controller, workflow["id"])
        self.assertEqual(self.states(workflow), ["finished", "cancelled", "skipped"])
        with self.assertRaises(LookupError):
            remote_handoff.load(self.controller, stage["handoff"])

    # Cancel and coordinator --------------------------------------------------

    def test_cancel_active_stage(self):
        workflow = self.plan()
        self.step(workflow)
        workflow = remote_workflow.cancel(self.controller, workflow["id"])
        self.assertEqual(self.states(workflow), ["cancelled", "skipped", "skipped"])
        self.assertEqual(workflow["state"], "cancelled")
        task = self.of(self.alpha).launched[0]["id"]
        self.assertEqual(self.of(self.alpha).states[task]["outcome"], "cancelled")
        with self.assertRaises(ValueError):
            remote_workflow.set_transfer(self.controller, workflow["id"], True)

    def test_cancel_while_coordinating_is_left_for_the_coordinator(self):
        workflow = self.plan()
        self.step(workflow)
        with remote_workflow._coordinator(self.controller, workflow["id"]):
            self.assertTrue(remote_workflow.coordinating(self.controller, workflow["id"]))
            view = remote_workflow.cancel(self.controller, workflow["id"])
            self.assertTrue(view["cancel_requested"])
            self.assertEqual(self.states(view)[0], "running")
            self.assertEqual(self.states(self.step(workflow))[0], "running")  # refresh sends nothing
        self.assertEqual(self.states(self.step(workflow)), ["cancelled", "skipped", "skipped"])

    def test_run_loop_completes(self):
        workflow = self.plan(workers=("alpha", "beta"))

        def tick(_seconds):
            for mission in (self.alpha, self.beta):
                for record in self.of(mission).all():
                    if self.of(mission).states[record["id"]]["state"] == "running":
                        self.of(mission).finish(record["id"])

        result = remote_workflow.run(self.controller, workflow["id"], interval=0, sleep=tick, timeout=30)
        self.assertEqual(result["state"], "finished")
        self.assertIsNone(result["coordinator"])
        self.assertEqual(remote_workflow.patch(self.controller, workflow["id"]), SECOND)
        with remote_workflow._coordinator(self.controller, workflow["id"]):
            with self.assertRaises(OSError):
                remote_workflow.run(self.controller, workflow["id"])

    def test_run_timeout_is_bounded(self):
        workflow = self.plan()
        result = remote_workflow.run(self.controller, workflow["id"], interval=0, sleep=lambda _: None, timeout=0)
        self.assertEqual(result["state"], "running")

    def test_start_detaches(self):
        workflow = self.plan()
        seen = {}

        class Process:
            pid = 7

            def wait(self):
                return 0

        def popen(command, **kwargs):
            seen.update(kwargs, command=command)
            return Process()

        self.assertEqual(remote_workflow.start(self.controller, workflow["id"], popen=popen),
                         dict(started=True, pid=7))
        self.assertTrue(seen["start_new_session"])
        self.assertIn("remote-workflow", seen["command"])
        with remote_workflow._coordinator(self.controller, workflow["id"]):
            self.assertFalse(remote_workflow.start(self.controller, workflow["id"], popen=popen)["started"])

    # Automatic recovery -------------------------------------------------------

    def popen_recorder(self):
        calls = []

        class Process:
            pid = 9

            def wait(self):
                return 0

        def popen(command, **kwargs):
            calls.append(command)
            return Process()

        return calls, popen

    def recover(self, popen, now):
        return {r["id"]: r for r in remote_workflow.recover(self.controller, now=now, popen=popen)}

    def test_recovery_needs_both_opt_ins(self):
        calls, popen = self.popen_recorder()
        workflow = self.plan(automatic_recovery=True)
        self.assertEqual(remote_workflow.recover(self.controller, popen=popen), [])  # mission setting off
        self.assertFalse(remote_workflow.recovery_settings(self.controller)["enabled"])
        settings = remote_workflow.set_recovery_setting(self.controller, True)
        self.assertTrue(settings["enabled"] and settings["log"][-1]["enabled"])
        other = self.plan()  # per-run toggle off by default
        result = self.recover(popen, 1000)
        self.assertEqual(result[workflow["id"]]["action"], "started")
        self.assertEqual(result[other["id"]]["action"], "skipped")
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(remote_workflow.workflows(self.controller)), 2)  # recovery.json is not a run
        remote_workflow.set_recovery(self.controller, other["id"], True)
        self.assertEqual(self.recover(popen, 1000)[other["id"]]["action"], "started")
        remote_workflow.set_recovery_setting(self.controller, False)
        self.assertEqual(remote_workflow.recover(self.controller, popen=popen), [])

    def test_prior_records_are_never_recovered(self):
        _, popen = self.popen_recorder()
        workflow = self.plan()
        path = remote_workflow._path(self.controller, workflow["id"])
        record = json.loads(path.read_text())
        del record["automatic_recovery"], record["recovery"]
        path.write_text(json.dumps(record))
        remote_workflow.set_recovery_setting(self.controller, True)
        self.assertEqual(self.recover(popen, 0)[workflow["id"]]["action"], "skipped")
        self.assertEqual(remote_workflow.load(self.controller, workflow["id"])["state"], "running")

    def test_recovery_skips_live_held_and_ended_runs(self):
        calls, popen = self.popen_recorder()
        remote_workflow.set_recovery_setting(self.controller, True)
        live = self.plan(automatic_recovery=True)
        held = self.plan(workers=("alpha", "beta"), automatic_transfer=False, automatic_recovery=True)
        self.step(held)
        self.of(self.alpha).finish()
        self.assertEqual(self.states(self.step(held)), ["finished", "held"])
        ended = self.plan(automatic_recovery=True)
        remote_workflow.cancel(self.controller, ended["id"])
        with remote_workflow._coordinator(self.controller, live["id"]):
            result = self.recover(popen, 0)
        self.assertEqual(result[live["id"]]["reason"], "coordinator is running")
        self.assertEqual(result[held["id"]]["reason"], "workflow is held")
        self.assertEqual(result[ended["id"]]["reason"], "workflow is cancelled")
        self.assertEqual(calls, [])

    def test_recovery_backs_off_and_is_bounded(self):
        calls, popen = self.popen_recorder()
        remote_workflow.set_recovery_setting(self.controller, True)
        workflow = self.plan(automatic_recovery=True)
        key, now, actions = workflow["id"], 0, []
        for _ in range(12):
            actions.append(self.recover(popen, now)[key]["action"])
            now += 50
        self.assertEqual(actions[:3], ["started", "backoff", "started"])
        state = remote_workflow.load(self.controller, key)["recovery"]
        self.assertLessEqual(len(calls), remote_workflow.MAX_RECOVERIES)
        now = 10 ** 6
        while self.recover(popen, now)[key]["action"] != "exhausted":
            now += remote_workflow.RECOVERY_BACKOFF_MAX
        state = remote_workflow.load(self.controller, key)["recovery"]
        self.assertTrue(state["exhausted"])
        self.assertEqual(len(calls), remote_workflow.MAX_RECOVERIES)
        self.assertIn("Resume", state["note"])
        # Turning the run's recovery off and on again restores the budget.
        remote_workflow.set_recovery(self.controller, key, False)
        remote_workflow.set_recovery(self.controller, key, True)
        self.assertEqual(self.recover(popen, now)[key]["action"], "started")

    def test_progress_resets_the_retry_budget(self):
        _, popen = self.popen_recorder()
        remote_workflow.set_recovery_setting(self.controller, True)
        workflow = self.plan(automatic_recovery=True)
        self.recover(popen, 0)
        self.recover(popen, 100)
        self.assertEqual(remote_workflow.load(self.controller, workflow["id"])["recovery"]["attempts"], 2)
        self.step(workflow)  # the stage moved on: progress
        self.assertEqual(self.recover(popen, 101)[workflow["id"]]["action"], "started")
        self.assertEqual(remote_workflow.load(self.controller, workflow["id"])["recovery"]["attempts"], 1)

    def test_recovered_coordinator_reconciles_uncertain_delivery(self):
        remote_workflow.set_recovery_setting(self.controller, True)
        workflow = self.plan(automatic_recovery=True)
        self.step(workflow)
        path = remote_workflow._path(self.controller, workflow["id"])
        record = json.loads(path.read_text())
        record["stages"][0]["state"] = "unknown"  # a crash left delivery uncertain
        path.write_text(json.dumps(record))

        def popen(command, **kwargs):  # run the restarted coordinator in-process for one pass
            remote_workflow.step(self.controller, workflow["id"])
            return type("P", (), dict(pid=1, wait=lambda self: 0))()

        self.assertEqual(self.recover(popen, 0)[workflow["id"]]["action"], "started")
        self.assertEqual(len(self.of(self.alpha).launched), 1)  # never resubmitted
        self.assertEqual(self.states(remote_workflow.load(self.controller, workflow["id"]))[0], "running")

    def test_cancel_requested_run_is_recovered_only_to_cancel(self):
        remote_workflow.set_recovery_setting(self.controller, True)
        workflow = self.plan(automatic_recovery=True)
        self.step(workflow)
        with remote_workflow._coordinator(self.controller, workflow["id"]):
            remote_workflow.cancel(self.controller, workflow["id"])

        def popen(command, **kwargs):
            remote_workflow.step(self.controller, workflow["id"])
            return type("P", (), dict(pid=1, wait=lambda self: 0))()

        self.recover(popen, 0)
        self.assertEqual(self.states(remote_workflow.load(self.controller, workflow["id"])),
                         ["cancelled", "skipped", "skipped"])
        self.assertEqual(len(self.of(self.beta).all()), 0)

    def test_concurrent_recover_returns_immediately(self):
        calls, popen = self.popen_recorder()
        remote_workflow.set_recovery_setting(self.controller, True)
        self.plan(automatic_recovery=True)
        import fcntl
        with open(remote_workflow._directory(self.controller) / "recovery.lock", "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            self.assertEqual(remote_workflow.recover(self.controller, popen=popen), [])
        self.assertEqual(calls, [])

    def test_recovery_toggle_validation(self):
        workflow = self.plan()
        with self.assertRaises(ValueError):
            remote_workflow.set_recovery(self.controller, workflow["id"], "yes")
        with self.assertRaises(ValueError):
            remote_workflow.set_recovery_setting(self.controller, 1)
        with self.assertRaises(ValueError):
            self.plan(automatic_recovery="yes")
        remote_workflow.cancel(self.controller, workflow["id"])
        with self.assertRaises(ValueError):
            remote_workflow.set_recovery(self.controller, workflow["id"], True)

    def test_cli(self):
        import argparse
        import contextlib
        import io

        parser = argparse.ArgumentParser()
        parser.add_argument("--repo", type=Path)
        remote_workflow.configure(parser.add_subparsers(dest="action"))
        stage_file = self.root / "stages.json"
        stage_file.write_text(json.dumps(self.stages(["alpha", "beta"])))
        state = str(self.controller._owner.tasks.parent)

        def cli(*argv):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = remote_workflow.main(parser.parse_args(["--repo", str(self.repo), *argv]))
            return code, out.getvalue()

        code, out = cli("remote-workflow", "--state-dir", state, "check", "--stage-file", str(stage_file),
                        "--commit", self.commit)
        self.assertEqual((code, [r["ok"] for r in json.loads(out)]), (0, [True, True]))
        with patch.object(remote_workflow, "start", return_value=dict(started=True, pid=1)) as started:
            code, out = cli("remote-workflow", "--state-dir", state, "launch", "--stage-file", str(stage_file),
                            "--commit", self.commit, "--title", "CLI")
        workflow = json.loads(out)
        self.assertEqual((code, workflow["automatic_transfer"], started.call_count), (0, False, 1))
        code, out = cli("remote-workflow", "--state-dir", state, "transfer", workflow["id"], "--disable")
        self.assertEqual(code, 0)
        with patch.object(remote_workflow, "start") as started:
            cli("remote-workflow", "--state-dir", state, "transfer", workflow["id"], "--enable")
        self.assertTrue(json.loads(cli("remote-workflow", "--state-dir", state, "status", workflow["id"])[1])
                        ["automatic_transfer"])
        self.assertEqual(len(json.loads(cli("remote-workflow", "--state-dir", state, "list")[1])), 1)
        self.assertFalse(workflow["automatic_recovery"])
        self.assertFalse(json.loads(cli("remote-workflow", "--state-dir", state, "recovery-setting")[1])["enabled"])
        self.assertTrue(json.loads(cli("remote-workflow", "--state-dir", state, "recovery-setting", "--enable")[1])
                        ["enabled"])
        self.assertTrue(json.loads(cli("remote-workflow", "--state-dir", state, "recovery", workflow["id"],
                                       "--enable")[1])["automatic_recovery"])
        with patch.object(remote_workflow, "start", return_value=dict(started=True, pid=1)):
            self.assertEqual(json.loads(cli("remote-workflow", "--state-dir", state, "recover")[1])[0]["action"],
                             "started")
        code, out = cli("remote-workflow", "--state-dir", state, "cancel", workflow["id"])
        self.assertEqual(json.loads(out)["state"], "cancelled")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli("remote-workflow", "--state-dir", state, "patch", workflow["id"])[0], 1)
            self.assertEqual(cli("remote-workflow", "--state-dir", state, "status", "f" * 32)[0], 1)


if __name__ == "__main__":
    unittest.main()
