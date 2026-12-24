"""Remote fleet scheduling over the real agent_dispatch controller logic with scripted workers."""
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kazeni import agent_dispatch, peers, remote_fleet
from kazeni.controller import git_env
from kazeni.mission import Mission

TASK = "b" * 24
PATCH = b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-old\n+new\n"


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, "-c", "user.name=T", "-c", "user.email=t@example.invalid",
                                    *args], env=git_env(), stderr=subprocess.DEVNULL).decode().strip()


class Workers:
    """Scripted workers that follow the agent_* protocol, including claims and tombstones."""

    def __init__(self, commits, slots):
        self.commits = commits
        self.slots = dict(slots)          # name -> max concurrent
        self.paused = set()
        self.down = set()                 # unreachable for every op
        self.lose_submit = {}             # name -> "before" (never claimed) | "after" (claimed)
        self.jobs = {}                    # dispatch -> dict(worker, state, commit)
        self.ops = []

    def running(self, name):
        return sum(1 for j in self.jobs.values() if j["worker"] == name and j["state"] in ("running", "queued"))

    def finish(self, dispatch, state="finished"):
        self.jobs[dispatch]["state"] = state

    def call(self, _mission, name, request, **_kwargs):
        op = request["op"]
        self.ops.append((name, op))
        if name in self.down:
            raise OSError("unreachable")
        if op == "agent_capacity":
            free = max(0, self.slots[name] - self.running(name))
            return dict(ok=True, accepting=name not in self.paused, available=free,
                        reason="paused by owner" if name in self.paused else "", provider="local",
                        model="m", commits=self.commits)
        dispatch = request["dispatch"]
        if op == "agent_submit":
            mode = self.lose_submit.pop(name, None)
            if mode == "before":
                raise OSError("lost before claim")
            if name in self.paused:
                return dict(ok=False, refused=True, error="Worker owner paused agent dispatch")
            if self.running(name) >= self.slots[name]:
                return dict(ok=False, refused=True, error="Worker is at capacity")
            if dispatch in self.jobs:
                return dict(ok=False, refused=True, error="Dispatch ID already used")
            self.jobs[dispatch] = dict(worker=name, state="running", commit=request["commit"])
            if mode == "after":
                raise OSError("lost after claim")
            return dict(ok=True, accepted=True, state="running", task=TASK, dispatch=dispatch,
                        commit=request["commit"])
        job = self.jobs.get(dispatch)
        if op == "agent_status":
            if job is None:
                return dict(ok=True, dispatch=dispatch, state="absent")
            if job["worker"] != name:
                return dict(ok=False, error="not yours")
            reply = dict(ok=True, dispatch=dispatch, commit=job["commit"], state=job["state"], task=TASK)
            if job["state"] == "finished":
                reply["patch"] = dict(size=len(PATCH), sha256=hashlib.sha256(PATCH).hexdigest())
            return reply
        if op == "agent_abandon":
            if job is None:
                self.jobs[dispatch] = dict(worker=name, state="abandoned", commit=None)
                return dict(ok=True, dispatch=dispatch, state="abandoned")
            return dict(ok=True, dispatch=dispatch, commit=job["commit"], state=job["state"])
        if op == "agent_cancel":
            if job["state"] in ("running", "queued"):
                job["state"] = "cancelled"
            return dict(ok=True, dispatch=dispatch, commit=job["commit"], state=job["state"], task=TASK)
        if op == "agent_patch":
            return dict(ok=True, dispatch=dispatch, commit=job["commit"], data=base64.b64encode(PATCH).decode())
        raise AssertionError(op)

    def submits(self):
        return [name for name, op in self.ops if op == "agent_submit"]


class RemoteFleet(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = root / "repo"
        repo.mkdir()
        git(repo, "init", "-q")
        git(repo, "commit", "-q", "--allow-empty", "-m", "Start")
        self.commit = git(repo, "rev-parse", "HEAD")
        git(repo, "commit", "-q", "--allow-empty", "-m", "Next")
        self.other = git(repo, "rev-parse", "HEAD")
        (root / "image").write_bytes(b"image")
        self.mission = Mission(repo, image=root / "image", state_dir=root / "state")
        self.pins = {name: (name[0] * 64, ("100.64.0.1", 9457, False)) for name in ("alpha", "beta", "gamma")}
        self.enterContext(patch.object(peers, "destination", side_effect=lambda _m, name: self.pins[name]))
        self.workers = Workers([self.commit], {"alpha": 2, "beta": 1, "gamma": 1})

    def assignments(self, count, commit=None):
        return [dict(title=f"Task {i}", prompt=f"Do part {i}", commit=commit or self.commit) for i in range(count)]

    def plan(self, count=3, workers=("alpha", "beta"), **options):
        return remote_fleet.plan(self.mission, self.assignments(count), list(workers), **options)

    def step(self, fleet, **kwargs):
        return remote_fleet.step(self.mission, fleet["id"], call=self.workers.call, **kwargs)

    def states(self, fleet):
        return [a["state"] for a in fleet["assignments"]]

    # Review ------------------------------------------------------------------

    def test_review_validation(self):
        with self.assertRaisesRegex(ValueError, "2 to 6"):
            remote_fleet.plan(self.mission, self.assignments(1), ["alpha"])
        with self.assertRaisesRegex(ValueError, "2 to 6"):
            remote_fleet.plan(self.mission, self.assignments(7), ["alpha"])
        with self.assertRaisesRegex(ValueError, "full commit"):
            remote_fleet.plan(self.mission, self.assignments(2, commit="f" * 40), ["alpha"])
        with self.assertRaisesRegex(ValueError, "duplicates"):
            remote_fleet.plan(self.mission, [self.assignments(2)[0]] * 2, ["alpha"])
        with self.assertRaisesRegex(ValueError, "wait"):
            self.plan(wait=5)
        with self.assertRaisesRegex(ValueError, "1 to 8"):
            remote_fleet.plan(self.mission, self.assignments(2), [])
        self.assertEqual(remote_fleet.fleets(self.mission), [])

    def test_plan_persists_pins_without_network_or_prompts_in_views(self):
        fleet = self.plan()
        self.assertEqual(self.workers.ops, [])
        self.assertEqual(fleet["state"], "running")
        self.assertEqual(fleet["progress"]["waiting"], 3)
        self.assertEqual(fleet["workers"][0]["fingerprint"], "a" * 64)
        self.assertNotIn("prompt", fleet["assignments"][0])
        path = self.mission._owner.tasks / "remote-fleet" / f"{fleet['id']}.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(remote_fleet.fleets(self.mission)[0]["id"], fleet["id"])

    # Placement ---------------------------------------------------------------

    def test_capacity_aware_placement_and_queueing(self):
        fleet = self.step(self.plan(count=4))
        placed = [a["worker"] for a in fleet["assignments"]]
        self.assertEqual(placed, ["alpha", "alpha", "beta", None])
        self.assertEqual(self.states(fleet), ["running", "running", "running", "waiting"])
        self.assertEqual(fleet["workers"][0]["available"], 2)
        # A second pass with no capacity starts nothing new.
        fleet = self.step(fleet)
        self.assertEqual(len(self.workers.submits()), 3)
        first = fleet["assignments"][0]["dispatch"]
        self.workers.finish(first)
        fleet = self.step(fleet)
        self.assertEqual(fleet["assignments"][0]["state"], "finished")
        self.assertEqual(fleet["assignments"][0]["patch"]["size"], len(PATCH))
        self.assertEqual(fleet["assignments"][3]["worker"], "alpha")
        self.assertEqual(remote_fleet.patch(self.mission, fleet["id"], 0, call=self.workers.call), PATCH)

    def test_lost_controller_record_does_not_duplicate_a_running_assignment(self):
        fleet = self.step(self.plan(count=2))
        first = fleet["assignments"][0]["dispatch"]
        agent_dispatch._record_path(self.mission, first).unlink()
        fleet = self.step(fleet)
        self.assertEqual(self.states(fleet), ["unknown", "running"])
        self.assertEqual(fleet["assignments"][0]["dispatch"], first)
        self.assertEqual(len(self.workers.submits()), 2)

    def test_paused_and_full_workers_are_skipped_and_reported(self):
        self.workers.paused.add("alpha")
        fleet = self.step(self.plan(count=2))
        self.assertEqual([a["worker"] for a in fleet["assignments"]], ["beta", None])
        alpha = fleet["workers"][0]
        self.assertEqual((alpha["available"], alpha["reason"]), (0, "paused by owner"))
        self.assertIn("free capacity", fleet["assignments"][1]["error"])
        self.workers.paused.clear()
        fleet = self.step(fleet)
        self.assertEqual(fleet["assignments"][1]["worker"], "alpha")

    def test_commit_must_be_reviewed_on_the_worker(self):
        self.workers.commits = [self.other]
        fleet = self.step(self.plan(count=2))
        self.assertEqual(self.states(fleet), ["waiting", "waiting"])
        self.assertEqual(self.workers.submits(), [])

    def test_changed_registration_is_never_used(self):
        fleet = self.plan(count=2, workers=("alpha", "beta"))
        self.pins["alpha"] = ("9" * 64, ("100.64.0.1", 9457, False))
        fleet = self.step(fleet)
        self.assertEqual([a["worker"] for a in fleet["assignments"]], ["beta", None])
        self.assertIn("changed since review", fleet["workers"][0]["reason"])

    def test_changed_grant_is_never_used_when_grants_were_reviewed(self):
        reviewed = dict(provider="local", model="m", max_turns=None, lease=None, chat=False)
        with self.assertRaisesRegex(ValueError, "grant of every selected worker"):
            self.plan(count=2, grants={"alpha": reviewed})
        fleet = self.plan(count=2, grants={"alpha": dict(reviewed, model="old"), "beta": reviewed})
        fleet = self.step(fleet)
        self.assertEqual([a["worker"] for a in fleet["assignments"]], ["beta", None])
        self.assertEqual(fleet["workers"][0]["reason"], "grant changed since review")
        self.assertNotIn("grant", self.plan(count=2)["workers"][0])

    def test_race_refusal_keeps_assignment_waiting(self):
        fleet = self.plan(count=2, workers=("beta",))
        real = self.workers.call

        def call(m, name, request, **k):
            if request["op"] == "agent_submit":
                return dict(ok=False, refused=True, error="Worker is at capacity")
            return real(m, name, request, **k)
        fleet = remote_fleet.step(self.mission, fleet["id"], call=call)
        self.assertEqual(self.states(fleet), ["waiting", "waiting"])
        self.assertEqual(fleet["assignments"][0]["attempts"], 0)
        self.assertIn("capacity", fleet["assignments"][0]["error"])

    # Uncertain delivery ------------------------------------------------------

    def test_dispatch_id_is_linked_in_the_fleet_before_the_request_is_sent(self):
        fleet = self.plan(count=2, workers=("alpha",))
        real, seen = self.workers.call, []

        def call(m, name, request, **k):
            if request["op"] == "agent_submit":
                stored = json.loads((self.mission._owner.tasks / "remote-fleet" / f"{fleet['id']}.json").read_text())
                linked = [a for a in stored["assignments"] if a["dispatch"] == request["dispatch"]]
                seen.append((len(linked), linked[0]["state"], linked[0]["attempts"]))
            return real(m, name, request, **k)
        fleet = remote_fleet.step(self.mission, fleet["id"], call=call)
        self.assertEqual(seen, [(1, "unknown", 1), (1, "unknown", 1)])
        self.assertEqual(self.states(fleet), ["running", "running"])

    def test_crash_between_link_and_send_recovers_without_duplicate(self):
        class Crash(BaseException):
            pass
        fleet = self.plan(count=2, workers=("alpha",))
        real = self.workers.call

        def crashing(m, name, request, **k):
            if request["op"] == "agent_submit":
                raise Crash()  # the coordinator process dies before anything leaves
            return real(m, name, request, **k)
        with self.assertRaises(Crash):
            remote_fleet.step(self.mission, fleet["id"], call=crashing)
        stored = remote_fleet.load(self.mission, fleet["id"])
        lost = stored["assignments"][0]["dispatch"]
        self.assertEqual(stored["assignments"][0]["state"], "unknown")
        self.assertFalse(remote_fleet.coordinating(self.mission, fleet["id"]))
        fleet = self.step(stored)
        # Reconciliation tombstoned the lost ID on the worker, then placed the work afresh.
        self.assertEqual(self.workers.jobs[lost]["state"], "abandoned")
        self.assertEqual(self.states(fleet), ["running", "running"])
        self.assertNotEqual(fleet["assignments"][0]["dispatch"], lost)
        self.assertEqual(sorted(j["state"] for j in self.workers.jobs.values()), ["abandoned", "running", "running"])

    def test_cancel_during_placement_aborts_before_send(self):
        fleet = self.plan(count=2, workers=("alpha",))
        real = self.workers.call

        def call(m, name, request, **k):
            if request["op"] == "agent_capacity" and not self.workers.submits():
                remote_fleet.cancel(self.mission, fleet["id"], 0, call=real)  # flag-only: pass holds the lock
            return real(m, name, request, **k)
        fleet = remote_fleet.step(self.mission, fleet["id"], call=call)
        self.assertEqual(self.states(fleet), ["cancelled", "running"])
        self.assertIsNone(fleet["assignments"][0]["dispatch"])
        self.assertEqual(self.workers.submits(), ["alpha"])

    def test_link_failure_sends_nothing(self):
        fleet = self.plan(count=2, workers=("alpha",))
        original, failed = remote_fleet._write, []

        def write(mission, data):
            if not failed and any(a["error"] == "Submitting" for a in data["assignments"]):
                failed.append(True)
                raise OSError("disk full")
            return original(mission, data)
        with patch.object(remote_fleet, "_write", write):
            fleet = remote_fleet.step(self.mission, fleet["id"], call=self.workers.call)
        self.assertEqual(fleet["assignments"][0]["state"], "waiting")
        self.assertIn("disk full", fleet["assignments"][0]["error"])
        self.assertEqual(fleet["assignments"][0]["attempts"], 0)
        self.assertEqual(self.workers.submits(), [])  # the callback refusal stopped the RPC
        fleet = self.step(remote_fleet.load(self.mission, fleet["id"]))
        self.assertEqual(self.states(fleet), ["running", "running"])
        self.assertEqual(len(self.workers.jobs), 2)

    def test_refresh_never_interleaves_with_a_coordinator(self):
        fleet = self.plan(count=2, workers=("alpha",))
        with remote_fleet._coordinator(self.mission, fleet["id"]):
            view = self.step(fleet)
            self.assertEqual(self.workers.ops, [])
            self.assertEqual(self.states(view), ["waiting", "waiting"])
            view = remote_fleet.cancel(self.mission, fleet["id"], call=self.workers.call)
            self.assertEqual(self.workers.ops, [])
            self.assertEqual(view["state"], "cancelled")

    def test_coordinator_applies_cancel_left_by_ui(self):
        fleet = self.step(self.plan(count=2, workers=("alpha",)))
        with remote_fleet._coordinator(self.mission, fleet["id"]):
            fleet = remote_fleet.cancel(self.mission, fleet["id"], 1, call=self.workers.call)
            self.assertEqual(fleet["assignments"][1]["state"], "running")
            self.assertTrue(fleet["assignments"][1]["cancel_requested"])
        fleet = self.step(fleet)
        self.assertEqual(self.states(fleet), ["running", "cancelled"])
        self.assertEqual(self.workers.jobs[fleet["assignments"][1]["dispatch"]]["state"], "cancelled")

    def test_lost_submission_is_tombstoned_then_safely_requeued(self):
        self.workers.lose_submit["alpha"] = "before"
        fleet = self.step(self.plan(count=2, workers=("alpha",)))
        first = fleet["assignments"][0]
        self.assertEqual(first["state"], "unknown")
        lost = first["dispatch"]
        # The second assignment still went out: alpha had another slot and only the first was uncertain.
        self.workers.down.add("alpha")
        fleet = self.step(fleet)
        self.assertEqual(fleet["assignments"][0]["state"], "unknown")
        self.workers.down.clear()
        fleet = self.step(fleet)
        # status found no claim, so the ID was tombstoned and the assignment re-placed with a new ID.
        self.assertEqual(self.workers.jobs[lost]["state"], "abandoned")
        self.assertNotEqual(fleet["assignments"][0]["dispatch"], lost)
        self.assertEqual(fleet["assignments"][0]["state"], "running")
        self.assertEqual(fleet["assignments"][0]["attempts"], 2)

    def test_claimed_unknown_reconciles_without_resubmission(self):
        self.workers.lose_submit["alpha"] = "after"
        fleet = self.step(self.plan(count=2, workers=("alpha", "beta")))
        first = fleet["assignments"][0]
        self.assertEqual((first["worker"], first["state"]), ("alpha", "unknown"))
        # Uncertainty on alpha stops further use of alpha this pass; beta takes the next one.
        self.assertEqual(fleet["assignments"][1]["worker"], "beta")
        fleet = self.step(fleet)
        self.assertEqual(fleet["assignments"][0]["state"], "running")
        self.assertEqual(fleet["assignments"][0]["dispatch"], first["dispatch"])
        self.assertEqual(self.workers.submits(), ["alpha", "beta"])

    # Bounds, failures, cancellation ----------------------------------------------

    def test_wait_bound_expires_unplaced_and_reports_partial(self):
        fleet = self.step(self.plan(count=3, workers=("beta",), wait=60))
        self.workers.finish(fleet["assignments"][0]["dispatch"])
        fleet = self.step(fleet, now=fleet["wait_until"] + 1)
        self.assertEqual(self.states(fleet), ["finished", "expired", "expired"])
        self.assertEqual(fleet["state"], "partial")
        self.assertEqual(fleet["progress"]["expired"], 2)

    def test_partial_failure(self):
        fleet = self.step(self.plan(count=2, workers=("alpha",)))
        self.workers.finish(fleet["assignments"][0]["dispatch"])
        self.workers.finish(fleet["assignments"][1]["dispatch"], "failed")
        fleet = self.step(fleet)
        self.assertEqual(self.states(fleet), ["finished", "failed"])
        self.assertEqual(fleet["state"], "partial")

    def test_cancel_one_queued_and_one_active(self):
        fleet = self.step(self.plan(count=3, workers=("beta",)))
        fleet = remote_fleet.cancel(self.mission, fleet["id"], 2, call=self.workers.call)
        self.assertEqual(fleet["assignments"][2]["state"], "cancelled")
        fleet = remote_fleet.cancel(self.mission, fleet["id"], 0, call=self.workers.call)
        self.assertEqual(fleet["assignments"][0]["state"], "cancelled")
        self.assertEqual(self.workers.jobs[fleet["assignments"][0]["dispatch"]]["state"], "cancelled")
        fleet = self.step(fleet)
        self.assertEqual(fleet["assignments"][1]["worker"], "beta")
        self.assertEqual(self.workers.submits(), ["beta", "beta"])
        with self.assertRaises(ValueError):
            remote_fleet.cancel(self.mission, fleet["id"], 9)

    def test_fleet_cancel_while_worker_unreachable_retries_in_coordinator(self):
        fleet = self.step(self.plan(count=3, workers=("alpha",)))
        self.workers.down.add("alpha")
        fleet = remote_fleet.cancel(self.mission, fleet["id"], call=self.workers.call)
        self.assertEqual(self.states(fleet), ["running", "running", "cancelled"])
        self.assertTrue(all(a["cancel_requested"] for a in fleet["assignments"]))
        self.workers.down.clear()
        fleet = self.step(fleet)
        self.assertEqual(self.states(fleet), ["cancelled"] * 3)
        self.assertEqual(fleet["state"], "cancelled")
        self.assertEqual(self.workers.submits(), ["alpha", "alpha"])

    def test_run_loop_completes_and_holds_single_coordinator(self):
        fleet = self.plan(count=2, workers=("alpha",))

        def sleep(_seconds):
            self.assertTrue(remote_fleet.coordinating(self.mission, fleet["id"]))
            with self.assertRaisesRegex(OSError, "Another coordinator"):
                remote_fleet.run(self.mission, fleet["id"], call=self.workers.call)
            for job in self.workers.jobs:
                self.workers.finish(job)
        done = remote_fleet.run(self.mission, fleet["id"], interval=0, call=self.workers.call, sleep=sleep)
        self.assertEqual(done["state"], "finished")
        self.assertIsNone(done["coordinator"])
        self.assertFalse(remote_fleet.coordinating(self.mission, fleet["id"]))

    def test_run_timeout_is_bounded(self):
        fleet = self.plan(count=2, workers=("alpha",))
        done = remote_fleet.run(self.mission, fleet["id"], interval=0, timeout=0, call=self.workers.call,
                                sleep=lambda _s: None)
        self.assertEqual(done["state"], "running")
        self.assertEqual(done["progress"]["active"], 2)

    def test_start_detaches_coordinator(self):
        fleet = self.plan()
        commands = []

        class Process:
            pid = 4242

            def wait(self):
                return 0

        def popen(command, **kwargs):
            commands.append((command, kwargs))
            return Process()
        result = remote_fleet.start(self.mission, fleet["id"], popen=popen)
        self.assertEqual(result, dict(started=True, pid=4242))
        command, kwargs = commands[0]
        self.assertEqual(command[-5:], ["remote-fleet", "--state-dir", str(self.mission._owner.tasks.parent),
                                        "run", fleet["id"]])
        self.assertEqual(command[4], str(Path(remote_fleet.__file__).resolve().parents[1]))
        self.assertIn("-I", command)
        self.assertTrue(kwargs["start_new_session"])
        self.assertEqual(kwargs["cwd"], command[4])
        with remote_fleet._coordinator(self.mission, fleet["id"]):
            self.assertEqual(remote_fleet.start(self.mission, fleet["id"], popen=popen)["started"], False)
        with self.assertRaises(LookupError):
            remote_fleet.load(self.mission, "0" * 32)
        with self.assertRaises(ValueError):
            remote_fleet.load(self.mission, "../x")

    def test_cli(self):
        import argparse
        parser = argparse.ArgumentParser()
        parser.add_argument("--repo", type=Path)
        remote_fleet.configure(parser.add_subparsers(dest="command"))
        spec = Path(self.mission.state_dir) / "fleet.json"
        spec.write_text(json.dumps(self.assignments(2)))
        args = parser.parse_args(["--repo", str(self.mission.repo), "remote-fleet", "--state-dir",
                                  str(self.mission.state_dir), "launch", "--worker", "alpha",
                                  "--assignment-file", str(spec)])
        with patch.object(remote_fleet, "start", return_value=dict(started=True, pid=1)), \
                patch("sys.stdout") as out:
            self.assertEqual(remote_fleet.main(args), 0)
        printed = json.loads("".join(c.args[0] for c in out.write.call_args_list))
        self.assertEqual(printed["progress"]["waiting"], 2)
        args = parser.parse_args(["--repo", str(self.mission.repo), "remote-fleet", "--state-dir",
                                  str(self.mission.state_dir), "cancel", printed["id"]])
        with patch("sys.stdout"):
            self.assertEqual(remote_fleet.main(args), 0)
        self.assertEqual(remote_fleet.load(self.mission, printed["id"])["state"], "cancelled")
        bad = parser.parse_args(["--repo", str(self.mission.repo), "remote-fleet", "status", "0" * 32])
        with patch("sys.stderr"):
            self.assertEqual(remote_fleet.main(bad), 1)


if __name__ == "__main__":
    unittest.main()
