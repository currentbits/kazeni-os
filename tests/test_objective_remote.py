"""Objectives whose assignments run on scripted remote workers and combine in a scripted guest."""
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
from unittest.mock import patch

from kazeni import (agent, agent_dispatch, ci, fleet, objective_queue, objective_remote, objective_resume, objectives,
                    peers, remote, remote_fleet, studio_ops)
from kazeni.controller import Controller, acquire, finish, git_env, read, record
from tests import test_objectives, test_remote_fleet
from tests.test_objective_ci import WORKFLOW
from tests.test_studio_patch import PatchRepo

COMMIT_AS = ("-c", "user.name=T", "-c", "user.email=t@example.invalid")


class Workers(test_remote_fleet.Workers):
    """Scripted peers with reviewable grants that finish at their first status check."""

    def __init__(self, commits, slots):
        super().__init__(commits, slots)
        self.grants = {name: dict(provider="local", model=f"{name}-model", max_turns=9, lease=900, chat=False)
                       for name in slots}
        self.patches = {}                 # assignment number -> patch
        self.hold = {}                    # name -> resource hold reason
        self.outcome = {}                 # assignment number -> reply fields of its status
        self.numbers = {}                 # dispatch -> assignment number
        self.prompts = []
        self.reply_patch = None           # replaces every exported patch
        self.lost_patches = 0             # exports that fail before one succeeds

    def call(self, mission, name, request, **options):
        op, dispatch = request["op"], request.get("dispatch")
        if op == "agent_submit":
            self.numbers[dispatch] = int(request["title"].rpartition("· ")[2])
            self.prompts.append(request["prompt"])
        if op == "agent_patch":
            self.ops.append((name, op))
            if self.lost_patches:
                self.lost_patches -= 1
                raise OSError("unreachable")
            data = self.patches[self.numbers[dispatch]] if self.reply_patch is None else self.reply_patch
            return dict(ok=True, dispatch=dispatch, commit=self.jobs[dispatch]["commit"],
                        data=base64.b64encode(data).decode())
        reply = super().call(mission, name, request, **options)
        if op == "agent_capacity":
            if name in self.hold:
                reply.update(accepting=False, available=0, reason=self.hold[name])
            return dict(reply, **({"paused": True, "provider": None, "model": None} if name in self.paused
                                  else self.grants[name]))
        if op == "agent_status" and reply.get("state") == "running":
            number = self.numbers[dispatch]
            fields = self.outcome.get(number, dict(state="finished"))
            self.jobs[dispatch]["state"] = fields["state"]
            reply.update(fields)
        if reply.get("state") == "finished":
            data = self.patches[self.numbers[dispatch]]
            reply["patch"] = dict(size=len(data), sha256=hashlib.sha256(data).hexdigest())
        return reply


class ObjectiveRemote(PatchRepo):
    pair = test_objectives.Objectives.pair
    call = test_objectives.Objectives.call

    def setUp(self):
        super().setUp()
        workflow = self.repo / ".kazeni/workflows/verify.yml"
        workflow.parent.mkdir(parents=True)
        workflow.write_text(WORKFLOW)
        self.git("add", ".")
        self.git("commit", "-qm", "Checks")
        self.commit = ci.revision(self.repo, "HEAD")
        self.pins = {name: (name[0] * 64, (f"100.64.0.{i}", 9457, False))
                     for i, name in enumerate(("alpha", "beta"), 1)}
        self.workers = Workers([self.commit], {"alpha": 1, "beta": 1})
        self.workers.patches = {1: self.diff({"one.txt": "one\n"}), 2: self.diff({"two.txt": "two\n"})}
        self.args = dict(title="Two files", goal="Add both files", assignments=["Add one", "Add two"],
                         strategy="parallel", turns=8, minutes=5, provider="local", model="trial")
        self.root_tasks = self.mission._owner.tasks
        self.guests = 0
        for item in (patch.object(peers, "destination", side_effect=self.destination),
                     patch.object(peers, "call", side_effect=lambda *a, **k: self.workers.call(*a, **k)),
                     patch.object(objective_remote, "INTERVAL", 0),
                     patch.object(Controller, "prepare", lambda _c, ref="HEAD", **_k: ci.revision(self.repo, ref)),
                     patch.object(Controller, "_start", self.guest),
                     patch.object(agent, "start", self.agent)):
            self.enterContext(item)

    def destination(self, _mission, name):
        if name not in self.pins:
            raise LookupError("Unknown worker peer")
        return self.pins[name]

    def clone(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "clone", "-q", self.repo, path], check=True, env=git_env())
        return path

    def diff(self, files):
        path = self.clone()
        for name, text in files.items():
            (path / name).parent.mkdir(parents=True, exist_ok=True)
            (path / name).write_text(text)
        return self.exported(path)

    def exported(self, path):
        subprocess.run(["git", "-C", path, "add", "-A"], check=True, env=git_env())
        return subprocess.check_output(["git", "-C", path, "diff", "--cached", "--no-renames"], env=git_env())

    # The scripted combining guest runs the real fleet integration in a throwaway clone.
    def guest(self, _commit, _reservation, *, task_id, fleet, expires_at):
        self.guests += 1
        task = self.root_tasks / task_id
        task.mkdir()
        (task / "owner").touch()
        record(task, dict(id=task_id, commit=self.commit, state="queued", outcome=None, mode="coding",
                          expires_at=expires_at, **fleet))

    def agent(self, _owner, task_id, *, prompt, limit, **connection):
        self.lead = dict(prompt=prompt, limit=limit, **connection)
        task, checkout = self.root_tasks / task_id, self.clone()
        data = read(task)
        (task / "agent.lock").touch()

        def send(_op, command):
            return dict(ok=True, exit_code=subprocess.run(["bash", "-c", command], cwd=checkout,
                                                          capture_output=True).returncode)
        try:
            fleet.integrate(task, data, send, lambda: None)
        except RuntimeError as exc:
            (task / "agent.json").write_text(json.dumps(dict(state="failed")))
            return finish(task, data, "failed", str(exc))
        (task / "agent.json").write_text(json.dumps(dict(state="finished")))
        (task / "report.patch").write_bytes(self.exported(checkout))
        finish(task, data, "success")

    def begin(self, **changes):
        """Start an objective but leave its coordinator to the test."""
        settings = dict(self.args, workers=["alpha", "beta"], **changes)
        plan = objectives.plan(self.mission, **settings)
        with patch.object(objectives, "_spawn"):
            session = objectives.start(self.mission, plan["token"], **settings)["session"]
        self.directory = objectives._directory(self.mission, session)
        return session

    def coordinate(self, session):
        with (self.directory / "owner").open("rb") as lock:
            self.assertTrue(acquire(lock))
            objectives._coordinate(self.mission, self.directory, read(self.directory))
        return objectives.detail(self.mission, session)

    def states(self, row):
        return [(item["worker"], item["state"]) for item in row["remote"]["assignments"]]

    def expire(self):
        key = read(self.directory)["remote"]["fleet"]
        path = self.root_tasks / "remote-fleet" / f"{key}.json"
        path.write_text(json.dumps(dict(json.loads(path.read_text()), wait_until=0)))

    # Review ------------------------------------------------------------------

    def test_local_plans_keep_their_token_and_shape(self):
        plan = objectives.plan(self.mission, **self.args)
        inner = objectives.objective_plan.plan(self.mission, **self.args)["token"]
        self.assertEqual(plan["token"], studio_ops._digest([inner, None, False, False, False]))
        self.assertEqual(plan, objectives.plan(self.mission, workers=[], **self.args))
        self.assertFalse({"workers", "notice", "remote"} & set(plan))
        self.assertEqual(self.workers.ops, [])

    def test_review_shows_each_machine_and_binds_the_token(self):
        def plan():
            return objectives.plan(self.mission, workers=["alpha", "beta"], **self.args)
        first = plan()
        self.assertEqual(first["workers"][0], dict(
            name="alpha", fingerprint="a" * 64, endpoint=["100.64.0.1", 9457, False], commit=self.commit,
            provider="local", model="alpha-model", max_turns=9, lease=900, chat=False))
        self.assertIn("receive the goal and assignments", first["notice"])
        self.assertEqual(first["token"], plan()["token"])
        self.workers.slots["alpha"] = 0  # capacity is not part of the approval
        self.assertEqual(first["token"], plan()["token"])
        self.pins["beta"] = ("9" * 64, self.pins["beta"][1])
        tokens = {first["token"], plan()["token"]}
        self.pins["beta"] = ("9" * 64, ("100.64.0.7", 9457, False))
        tokens.add(plan()["token"])
        for key, value in dict(model="other", max_turns=12, lease=1200, provider="openai", chat=True).items():
            self.workers.grants["alpha"][key] = value
            tokens.add(plan()["token"])
        self.assertEqual(len(tokens), 8)
        self.assertEqual(self.workers.submits(), [])
        with self.assertRaisesRegex(ValueError, "changed"):
            objectives.start(self.mission, first["token"], workers=["alpha", "beta"], **self.args)

    def test_review_refuses_unusable_selections(self):
        def refused(message, workers=("alpha", "beta"), **changes):
            with self.assertRaisesRegex(ValueError, message):
                objectives.plan(self.mission, workers=list(workers), **dict(self.args, **changes))
        refused("independent assignments only", strategy="sequence")
        refused("different registered", ["alpha", "alpha"])
        refused("not a registered worker", ["gamma"])
        self.workers.commits = []
        refused("alpha: its grant does not include")
        self.workers.commits = [self.commit]
        self.workers.paused.add("beta")
        refused("beta: paused by owner")
        self.workers.paused.clear()
        self.workers.down.add("beta")
        refused("beta: unreachable")
        self.workers.down.clear()
        self.workers.grants["beta"]["max_turns"] = "many"
        refused("beta: did not report a complete grant")

    def test_browser_cannot_choose_workers(self):
        self.gateway = remote.Gateway(self.mission)
        self.pair("objectives")
        body = {k: v for k, v in self.args.items() if k not in ("provider", "model")}
        body.update(workflow="", queue=False, repair=False, branch=False)
        with self.assertRaises((ValueError, PermissionError)):
            self.call("plan_objective", workers=["alpha"], **body)
        for workers, allowed in ((["alpha"], ()), (["alpha", "beta"], ("alpha",)), ("alpha", ("alpha",))):
            with self.assertRaises(PermissionError):
                objective_remote.permit(workers, allowed)
        self.assertEqual(objective_remote.permit(["alpha"], ("alpha",)), ["alpha"])
        plan = objectives.plan(self.mission, workers=["alpha"], **self.args)
        shown = json.dumps(objective_remote.browser_review(plan))
        self.assertIn("alpha-model", shown)
        self.assertNotIn("a" * 64, shown)
        self.assertNotIn("100.64.0.1", shown)

    # Execution and combination -------------------------------------------------

    def test_combines_verifies_and_creates_a_branch(self):
        session = self.begin(workflow="verify.yml", branch=True)
        self.assertEqual(self.workers.submits(), [])
        result = dict(state="success", id="d" * 24, jobs=dict(verify=dict(state="success")))
        with patch.object(ci.CI, "_run", return_value=result) as run:
            row = self.coordinate(session)
        self.assertEqual(row["state"], "ready", row)
        self.assertEqual(self.states(row), [("alpha", "finished"), ("beta", "finished")])
        self.assertEqual([m["role"] for m in row["members"]], ["lead", "worker", "worker"])
        run.assert_called_once()
        combined = objectives.review(self.mission, session)["patch"].encode()
        self.assertEqual(run.call_args.kwargs["patch"], combined)
        branch = row["local_branch"]["branch"]
        self.assertEqual(self.git("show", f"{branch}:one.txt") + self.git("show", f"{branch}:two.txt"), b"one\ntwo\n")
        self.assertEqual(self.git("status", "--porcelain"), b"")
        self.assertFalse((self.repo / "one.txt").exists())
        self.assertTrue(all("Add both files" in prompt for prompt in self.workers.prompts))
        self.assertEqual((self.lead["limit"], self.lead["model"], self.guests), (8, "trial", 1))
        self.assertIn("untrusted input", self.lead["prompt"])
        shown = json.dumps(row)
        for pin, endpoint in self.pins.values():
            self.assertNotIn(pin, shown)
            self.assertNotIn(endpoint[0], shown)

    def test_a_check_without_changes_is_accepted(self):
        self.workers.patches[2] = b""
        row = self.coordinate(session := self.begin())
        self.assertEqual(row["state"], "ready", row)
        self.assertEqual(objectives.review(self.mission, session)["patch"].encode(), self.workers.patches[1])

    def test_resource_hold_and_changed_workers_are_not_used(self):
        self.workers.slots["beta"] = 2
        self.workers.hold["alpha"] = "Waiting for host memory pressure to ease"
        row = self.coordinate(self.begin())
        self.assertEqual(self.states(row), [("beta", "finished")] * 2)
        self.assertIn("memory pressure", row["remote"]["workers"][0]["note"])
        self.workers.hold.clear()
        session = self.begin()
        self.workers.paused.add("alpha")  # a paused worker hides its grant, which is not a change
        row = self.coordinate(session)
        self.assertEqual(self.states(row), [("beta", "finished")] * 2)
        self.assertEqual(row["remote"]["workers"][0]["note"], "paused by owner")
        self.workers.paused.clear()
        for change in ("grant", "pin", "endpoint", "commit", "removed"):
            with self.subTest(change=change):
                session = self.begin()
                self.workers.ops.clear()
                pins, grant = dict(self.pins), self.workers.grants["alpha"]
                if change == "grant":
                    self.workers.grants["alpha"] = dict(grant, model="swapped")
                elif change == "pin":
                    self.pins["alpha"] = ("9" * 64, pins["alpha"][1])
                elif change == "endpoint":
                    self.pins["alpha"] = (pins["alpha"][0], ("100.64.0.9", 9457, False))
                elif change == "removed":
                    del self.pins["alpha"]
                real = self.workers.call

                def call(mission, name, request, **options):
                    reply = real(mission, name, request, **options)
                    if change == "commit" and name == "alpha" and request["op"] == "agent_capacity":
                        reply["commits"] = []
                    return reply
                with patch.object(self.workers, "call", call):
                    row = self.coordinate(session)
                self.assertEqual(row["state"], "ready", row)
                self.assertEqual(set(self.workers.submits()), {"beta"})
                self.pins, self.workers.grants["alpha"] = pins, grant

    def test_grant_change_between_scheduling_and_submission_sends_nothing(self):
        session = self.begin()
        real, probes = self.workers.call, []

        def call(mission, name, request, **options):
            if request["op"] == "agent_capacity" and name == "alpha":
                probes.append(name)
                if len(probes) == 2:  # the dispatcher's own probe just before it submits
                    self.workers.grants["alpha"] = dict(self.workers.grants["alpha"], provider="openai")
            return real(mission, name, request, **options)
        with patch.object(self.workers, "call", call):
            row = self.coordinate(session)
        self.assertEqual(self.states(row), [("beta", "finished")] * 2)
        self.assertNotIn("alpha", self.workers.submits())

    def test_untrusted_patches_are_refused_before_any_guest(self):
        digest = self.workers.patches[1]
        for data, message in ((digest.replace(b"+one", b"+two"), "integrity"),
                              (self.diff({".github/workflows/x.yml": "on: push\n"}), "workflow or runner"),
                              (b"not a patch\n", "Git text patch"), (b"x" * (512 * 1024 + 1), "No finished patch")):
            with self.subTest(message=message):
                self.workers.patches[1] = data if message != "integrity" else digest
                self.workers.reply_patch = data if message == "integrity" else None
                row = self.coordinate(session := self.begin())
                self.assertEqual(row["state"], "failed")
                self.assertIn("Assignment 1 (", row["error"])
                self.assertIn(message, row["error"])
                self.assertFalse((self.root_tasks / session).exists())
        self.assertEqual(self.guests, 0)

    def test_conflict_names_the_assignment_and_keeps_both_patches(self):
        self.workers.patches[2] = self.diff({"one.txt": "different\n"})
        row = self.coordinate(self.begin(workflow="verify.yml", repair=True, branch=True))
        self.assertEqual((row["state"], row["ci"]["state"], row["local_branch"]), ("failed", "failed", None))
        self.assertIn("Assignment 2 (beta) conflicts with an earlier assignment", row["error"])
        self.assertEqual(row["remote"]["conflict"], 1)
        kept = [m["id"] for m in row["members"] if m["role"] == "worker"]
        self.assertEqual([self.mission.patch(key) for key in kept], list(self.workers.patches.values()))
        self.assertFalse(row["recoverable"])
        self.assertEqual(self.git("status", "--porcelain"), b"")

    # Interruption --------------------------------------------------------------

    def test_failed_or_expired_worker_keeps_the_other_patch(self):
        for fields in (dict(state="failed", outcome="expired"), dict(state="failed", error="Agent stopped")):
            self.workers.outcome = {2: fields}
            row = self.coordinate(self.begin())
            self.assertEqual(row["state"], "failed")
            self.assertIn("Assignment 2 (beta) failed: " + (fields.get("outcome") or fields["error"]), row["error"])
            member, = row["members"]
            self.assertEqual(self.mission.patch(member["id"]), self.workers.patches[1])
        self.assertEqual((self.guests, len(self.workers.submits())), (0, 4))

    def test_cancel_before_and_after_placement(self):
        session = self.begin()
        with (self.directory / "owner").open("rb") as lock:  # as if its coordinator were running
            self.assertTrue(acquire(lock))
            objectives.cancel(self.mission, session)
        row = self.coordinate(session)
        self.assertEqual((row["state"], self.states(row)), ("cancelled", [(None, "cancelled")] * 2))
        self.assertEqual(self.workers.submits(), [])
        session = self.begin()
        real = self.workers.call

        def call(mission, name, request, **options):
            if request["op"] == "agent_submit":
                (self.directory / "cancel").touch()
            return real(mission, name, request, **options)
        with patch.object(self.workers, "call", call):
            row = self.coordinate(session)
        self.assertEqual(row["state"], "cancelled")
        self.assertEqual({job["state"] for job in self.workers.jobs.values()}, {"cancelled"})
        self.assertEqual(self.guests, 0)

    def test_unreachable_worker_reaches_a_bounded_uncertain_end(self):
        session = self.begin()
        real = self.workers.call

        def call(mission, name, request, **options):
            reply = real(mission, name, request, **options)
            if request["op"] == "agent_submit" and name == "beta":
                self.workers.down.add("beta")
                self.expire()
            return reply
        with patch.object(self.workers, "call", call), patch.object(objective_remote, "GRACE", 0):
            row = self.coordinate(session)
        self.assertEqual(row["state"], "failed")
        self.assertIn("Assignment 2 (beta) has no confirmed end", row["error"])
        self.assertEqual(self.workers.submits(), ["alpha", "beta"])
        self.assertEqual(self.guests, 0)

    def test_finished_patch_is_fetched_again_after_a_lost_reply(self):
        self.workers.lost_patches = 3
        self.assertEqual(self.coordinate(self.begin())["state"], "ready")
        self.assertEqual(len(self.workers.submits()), 2)

    def test_restart_reconciles_an_uncertain_launch_once(self):
        session = self.begin()
        real = self.workers.call
        self.workers.lose_submit["alpha"] = "after"

        class Crash(BaseException):
            pass

        def call(mission, name, request, **options):
            if request["op"] == "agent_status":
                raise Crash
            return real(mission, name, request, **options)
        with patch.object(self.workers, "call", call), self.assertRaises(Crash):
            self.coordinate(session)
        row = objectives.detail(self.mission, session)
        self.assertEqual((row["state"], row["recoverable"]), ("failed", True))
        self.assertEqual(self.states(row), [("alpha", "unknown"), ("beta", "running")])
        plan = objective_resume.plan(self.mission, session)
        self.assertIn("Assignment 1: unknown on alpha", plan["review"])
        self.assertIn("combining guest once", plan["review"])

        def spawn(mission, directory, _lock):
            objective_resume.coordinate(mission, directory, read(directory))
        with patch.object(objectives, "_spawn", side_effect=spawn):
            objective_resume.resume(self.mission, session, plan["token"])
        row = objectives.detail(self.mission, session)
        self.assertEqual(row["state"], "ready", row)
        self.assertEqual((len(self.workers.submits()), self.guests), (2, 1))

    def test_restart_with_the_combining_guest_present_never_launches_another(self):
        session = self.begin()

        def started(_owner, task_id, **_settings):
            raise RuntimeError("stopped")
        with patch.object(agent, "start", started), patch.object(self.mission._owner, "cancel"), \
                self.assertRaisesRegex(RuntimeError, "stopped"):
            self.coordinate(session)
        self.assertFalse(objectives.detail(self.mission, session)["recoverable"])
        with self.assertRaisesRegex(ValueError, "did not finish launching"):
            objective_resume.plan(self.mission, session)
        self.assertEqual(self.guests, 1)

    def test_queue_keeps_the_review_while_a_worker_is_away(self):
        with patch.object(objective_queue, "kick"):
            session = self.begin(queue=True)
        self.workers.down.add("alpha")
        self.workers.slots["beta"] = 2
        with patch.object(objectives, "_spawn"):
            self.assertFalse(objective_queue.tick(self.directory.parent))
        row = self.coordinate(session)
        self.assertEqual((row["state"], self.states(row)), ("ready", [("beta", "finished")] * 2))
        self.assertNotIn("internal", row)
