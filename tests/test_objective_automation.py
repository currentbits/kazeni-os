"""Integration checks across the queue, gateway, verified branch and owner publication."""
import json
import shutil
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from kazeni import objective_delivery as delivery, objective_publish, objective_queue, objectives, remote
from kazeni.controller import read, record
from tests import test_objectives
from tests.test_objective_ci import WORKFLOW
from tests.test_objective_publish import CREDENTIAL
from tests.test_studio_patch import PatchRepo


class Automation(PatchRepo):
    pair = test_objectives.Objectives.pair
    call = test_objectives.Objectives.call
    launch = test_objectives.Objectives.launch

    def setUp(self):
        super().setUp()
        workflow = self.repo / ".kazeni/workflows/verify.yml"
        workflow.parent.mkdir(parents=True)
        workflow.write_text(WORKFLOW)
        (self.repo / "note").write_text("broken\n")
        self.git("add", ".")
        self.git("commit", "-qm", "Checks")
        self.gateway = remote.Gateway(self.mission)
        self.base = self.mission._owner.tasks
        self.queue = self.base / "objectives"
        self.args = dict(title="Correct the note", goal="Fix it", assignments=[], strategy="sequence",
                         turns=12, minutes=5, workflow="verify.yml", queue=True, branch=True, repair=True)

    def enqueue(self):
        settings = dict(self.args, provider="local", model="trial")
        plan = objectives.plan(self.mission, **settings)
        with patch.object(objective_queue, "kick"):
            session = objectives.start(self.mission, plan["token"], **settings)["session"]
        row = objectives.detail(self.mission, session)
        self.assertNotIn("internal", row)
        self.assertEqual(row["state"], "queued")
        return session

    def test_queue_worker_applies_the_cleanup_policy(self):
        with (patch.object(objective_queue.storage, "maintain") as maintain,
              patch.object(objective_queue.time, "sleep", side_effect=KeyboardInterrupt),
              self.assertRaises(KeyboardInterrupt)):
            objective_queue.serve(self.base.parent)
        maintain.assert_called_once_with(self.base.parent)

    def test_expiry_cancel_and_revision_change_survive_restart(self):
        expired, cancelled, changed = self.enqueue(), self.enqueue(), self.enqueue()
        directory = self.queue / expired
        record(directory, read(directory), created_at=time.time()-86401)
        objectives.cancel(self.mission, cancelled)
        self.git("commit", "--allow-empty", "-qm", "New revision")
        subprocess.run([sys.executable, "-c", "from pathlib import Path; import sys; "
                        "from kazeni.objective_queue import tick; root=Path(sys.argv[1]); tick(root); tick(root)",
                        str(self.queue)], check=True, timeout=20)
        self.assertIn("expired", objectives.detail(self.mission, expired)["error"])
        self.assertEqual(objectives.detail(self.mission, cancelled)["state"], "cancelled")
        self.assertEqual(objectives.detail(self.mission, changed)["state"], "failed")
        for session in (expired, cancelled, changed):
            self.assertFalse((self.base / session).exists())

    def test_dispatch_once_and_never_repeat_interrupted_launch(self):
        session = self.enqueue()
        with patch.object(objectives.objective_plan, "launch", side_effect=[BlockingIOError(), dict(children=[])]) as launch, \
                patch.object(objectives, "_spawn"):
            self.assertTrue(objective_queue.tick(self.queue))
            self.assertFalse(objective_queue.tick(self.queue))
            self.assertFalse(objective_queue.tick(self.queue))
        self.assertEqual(launch.call_count, 2)
        self.assertIn("Interrupted", objectives.detail(self.mission, session)["error"])

    def test_grants_and_review_bind_automation(self):
        with self.assertRaises(ValueError):
            self.pair("objectives", "publish")
        self.pair("objectives")
        with self.assertRaises(PermissionError):
            self.call("plan_objective", **self.args)
        with self.assertRaises(PermissionError):
            self.call("plan_publish", session=self.task, title="Example", body="")
        self.pair("objectives", "branch")
        plan = self.call("plan_objective", **self.args)
        with self.assertRaises(ValueError):
            self.call("start_objective", reviewed=plan["token"], **dict(self.args, repair=False))
        self.assertFalse(self.queue.exists())

    def verified(self):
        session = self.enqueue()
        def coordinate(mission, directory, lock):
            objectives._coordinate(mission, directory, read(directory))
        result = dict(state="success", id="d"*24, jobs={"verify": dict(state="success")})
        with patch.object(objectives.Mission, "launch_fleet", side_effect=self.launch), \
                patch.object(objectives, "_spawn", side_effect=coordinate), \
                patch.object(objectives.objective_ci, "run", return_value=result):
            self.assertFalse(objective_queue.tick(self.queue))
        row = objectives.detail(self.mission, session)
        self.assertEqual(row["state"], "ready", row)
        self.assertEqual(self.git("show", row["local_branch"]["branch"] + ":note"), b"fixed\n")
        self.assertEqual((self.repo / "note").read_text(), "broken\n")
        self.pair("objectives", "branch", "publish")
        return dict(session=session, title="Merge the note", body="Review")

    @unittest.skipUnless(shutil.which("age") and shutil.which("age-keygen"), "requires age")
    def test_owner_config_review_rotation_and_single_publication(self):
        args = self.verified()
        config = (self.mission, "github", "https://github.com/example/project", "main", CREDENTIAL)
        with self.assertRaises(ValueError):
            self.call("plan_publish", **args)
        delivery.configure(*config)
        with patch.object(objective_publish._Publication, "positions"), \
                patch.object(objective_publish, "publish", return_value=dict(number=1)) as send:
            plan = self.call("plan_publish", **args)
            self.assertNotIn(CREDENTIAL, json.dumps(plan))
            delivery.configure(*config)
            with self.assertRaises(ValueError):
                self.call("publish", reviewed=plan["token"], **args)
            send.assert_not_called()
            token = self.call("plan_publish", **args)["token"]
            self.assertEqual(self.call("publish", reviewed=token, **args)["state"], "published")
            with self.assertRaises(ValueError):
                self.call("plan_publish", **args)
            send.assert_called_once()
        delivery.clear(self.mission)
        with self.assertRaises(ValueError):
            delivery._destination(self.mission)

    def test_partial_publication_blocks_replay(self):
        args = self.verified()
        config = dict(provider="github", repository="https://github.com/example/project",
                      base="main", credential=CREDENTIAL, generation="a")
        with patch.object(delivery, "_destination", side_effect=lambda _: config.copy()), \
                patch.object(objective_publish._Publication, "positions"), \
                patch.object(objective_publish, "publish", side_effect=objective_publish.PartialPublish()) as send:
            token = self.call("plan_publish", **args)["token"]
            with self.assertRaises(RuntimeError):
                self.call("publish", reviewed=token, **args)
            self.assertEqual(self.call("objective", session=args["session"])["publication"]["state"], "uncertain")
            with self.assertRaises(ValueError):
                self.call("plan_publish", **args)
            send.assert_called_once()
