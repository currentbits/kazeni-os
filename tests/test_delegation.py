"""Owner-reviewed follow-ups, with no real provider or VM."""
from contextlib import ExitStack
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from kazeni import agent, controller, delegation, fleet, worker
from kazeni.controller import Controller, read, record


class DelegationTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        self.base = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.owner = Controller(self.base, state_dir=self.base / "state")
        self.task = self.owner.tasks / ("a" * 24)
        self.task.mkdir()
        for filename in ("owner", "agent.lock"):
            self.assertTrue(controller.acquire(stack.enter_context((self.task / filename).open("xb"))))
        self.info = dict(state="approval", can_delegate=True, events=[],
                         delegation={"prompt": "Run a review", "id": "request"})
        (self.task / "agent.json").write_text(json.dumps(self.info))
        self.data = dict(id=self.task.name, commit="b"*40, state="running", mode="coding",
                         expires_at=time.time()+180)
        record(self.task, self.data)
        self.settings = dict(provider="openai", key="test-secret", model="selected", limit=3,
                             prompt="Run a review")
        self.start = stack.enter_context(patch.object(agent, "start"))
        self.prepare = stack.enter_context(patch.object(Controller, "prepare", return_value=self.data["commit"]))
        stack.enter_context(patch("kazeni.controller.subprocess.Popen"))

    def decide(self):
        with patch.object(Controller, "_start", autospec=True) as launch:
            def create(control, commit, reservation, *, fleet, expires_at):
                self.child = control.tasks / ("c"*24)
                self.child.mkdir()
                self.assertTrue(controller.acquire(self.enterContext((self.child / "owner").open("xb"))))
                child = dict(id=self.child.name, state="queued", commit=commit, mode="coding", created_at=time.time(),
                             expires_at=expires_at, **fleet)
                record(self.child, child)
                return child
            launch.side_effect = create
            return delegation.decide(self.owner, self.task.name, "request", self.settings)

    def test_owner_approval_binds_revision_deadline_and_specific_child(self):
        record(self.task, self.data, workspace_id="f"*32)
        self.info["prompt"] = "Source task with private notes"
        (self.task / "agent.json").write_text(json.dumps(self.info))
        result = self.decide()
        self.assertEqual(result["child"], self.child.name)
        self.prepare.assert_called_once_with(self.data["commit"])
        self.assertEqual(self.start.call_args.kwargs["model"], "selected")
        self.assertNotIn("can_delegate", self.start.call_args.kwargs)
        child = read(self.child)
        self.assertEqual(child["workspace_id"], "f"*32)
        self.assertNotIn("private notes", self.start.call_args.kwargs["prompt"])
        self.assertEqual(child["expires_at"], self.data["expires_at"])
        self.assertNotIn("test-secret", str(child) + (self.task / delegation.DECISION).read_text())
        scoped = Controller(self.base, state_dir=self.base/"state", coding=True, task_id=self.child.name)
        self.assertNotIn("delegated_from", scoped.status(self.child.name))
        self.assertNotIn("delegation_id", scoped.status(self.child.name))
        with self.assertRaises(PermissionError):
            scoped.status(self.task.name)
        with self.assertRaisesRegex(ValueError, "no longer pending"):
            delegation.decide(self.owner, self.task.name, "request")
        with self.assertRaisesRegex(RuntimeError, "unavailable"):
            fleet.integrate(self.child, child, self.fail, lambda: None)
        with self.assertRaisesRegex(ValueError, "Mismatched"):
            delegation.source(self.child, dict(child, commit="d"*40))
        with self.assertRaisesRegex(ValueError, "approval"):
            delegation.source(self.child, dict(child, delegation_id="other"))
        record(self.task, self.data, state="closed", outcome="success")
        (self.task / "report.patch").write_bytes(b"test bytes")
        delegation.wait_for_source(self.child, child, time.monotonic()+2, worker.check)
        send = Mock(return_value={"ok": True, "exit_code": 0})
        fleet.integrate(self.child, child, send, lambda: None)
        self.assertEqual(send.call_count, 2)
        self.assertEqual(read(self.child)["integrated"], 1)

    def test_denial_stale_review_and_scoped_client_cannot_start_agents(self):
        scoped = Controller(self.base, state_dir=self.base/"state", coding=True, task_id=self.task.name)
        with self.assertRaises(PermissionError):
            delegation.decide(scoped, self.task.name, "request", self.settings)
        with self.assertRaises(ValueError):
            delegation.decide(self.owner, self.task.name, "old", self.settings)
        with self.assertRaises(ValueError):
            delegation.decide(self.owner, self.task.name, "request", dict(self.settings, prompt="changed"))
        record(self.task, self.data, paused=True)
        with self.assertRaises(ValueError):
            delegation.decide(self.owner, self.task.name, "request", self.settings)
        delegation.decide(self.owner, self.task.name, "request")
        self.assertEqual(delegation.read_decision(self.task), dict(id="request", child=None))
        self.prepare.assert_not_called()
        self.start.assert_not_called()

    def test_cancellation_and_failure_never_reserve_a_slot(self):
        self.decide()
        with patch("kazeni.worker.scheduler.reserve") as reserve, patch("kazeni.worker.signal.signal"):
            with patch.object(delegation.time, "sleep", side_effect=lambda _: self.owner.cancel(self.task.name)):
                worker.run(self.child, self.base, "iso", False, 0)
            reserve.assert_not_called()
        self.assertEqual(read(self.child)["outcome"], "cancelled")
        (self.task / "cancel").unlink()
        record(self.task, self.data, state="closed", outcome="failed")
        with self.assertRaisesRegex(RuntimeError, "skipped"):
            delegation.wait_for_source(self.child, read(self.child), time.monotonic()+2, worker.check)

    def test_start_failure_leaves_request_reviewable_and_cancels_child(self):
        self.start.side_effect = OSError("pipe")
        with self.assertRaisesRegex(OSError, "pipe"):
            self.decide()
        self.assertTrue((self.child / "cancel").exists())
        self.assertIsNone(delegation.read_decision(self.task))

    def test_agent_can_only_request_once_and_cannot_specify_connection(self):
        info = dict(prompt="Write", events=[], step=1, limit=4, can_delegate=False)
        runner = agent.Agent(self.owner, self.task.name, info, {})
        request = dict(name="request_delegation", arguments={"prompt": "Follow up"})
        with self.assertRaises(ValueError):
            runner.perform(request)
        info["can_delegate"] = True
        with self.assertRaises(ValueError):
            runner.perform(dict(request, arguments={"prompt": "Test", "model": "other"}))
        with patch.object(delegation.time, "sleep",
                          side_effect=lambda _: delegation.decide(self.owner, self.task.name, info["delegation"]["id"])):
            self.assertIn("Declined", runner.perform(request))
        with self.assertRaises(ValueError):
            runner.perform(request)
        self.start.assert_not_called()
