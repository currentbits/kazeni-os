"""Managed agents cannot select another guest, approve a package or run a host tool."""
import json
from pathlib import Path
import tempfile
import time
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from kazeni import agent, budget, providers, usage
from kazeni.controller import Controller, record


def reply(name, **args):
    return {"text": "", "calls": [{"name": name, "arguments": args}]}


class AgentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.controller = Mock()
        self.controller.tasks = self.directory
        self.controller.path.return_value = self.directory
        self.live = dict(state="running", expires_at=time.time()+180)
        self.controller.status.return_value = self.live
        self.info = dict(prompt="fix the failing test", provider="openai", model="selected", limit=4,
                         step=0, events=[], state="waiting")
        self.runner = agent.Agent(self.controller, "a"*24, self.info, {"key": "private-value"})
        for obj, name in [(providers, "complete"), (agent.coding, "action")]:
            mocker = patch.object(obj, name)
            setattr(self, name, mocker.start())
            self.addCleanup(mocker.stop)

    def retry_clock(self):
        started = time.time()
        elapsed = 0

        def advance(delay):
            nonlocal elapsed
            elapsed += delay

        clock = Mock()
        clock.time.side_effect = lambda: started + elapsed
        clock.monotonic.side_effect = lambda: elapsed
        clock.sleep.side_effect = advance
        patcher = patch.object(agent, "time", clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        return clock

    def test_runs_only_in_guest_and_reports_output_to_selected_model(self):
        self.complete.side_effect = [reply("guest_exec", command="make test"),
                                     reply("finish", summary="Tests passed")]
        self.action.side_effect = [{"ok": True, "output": "test report", "exit_code": 0}, {"ok": True}]
        self.runner.run()
        self.assertEqual(self.action.call_args_list[0].args, (self.controller, "a"*24, "exec"))
        self.assertEqual(self.action.call_args_list[0].kwargs, {"command": "make test"})
        self.assertEqual(self.action.call_args.args[-1], "finish")
        self.assertEqual(self.complete.call_args.args[:2], ("openai", "selected"))
        self.assertIn("test report", self.complete.call_args.args[2][-1]["content"])
        self.assertEqual(self.info["state"], "finished")
        self.assertNotIn("private-value", (self.directory / "agent.json").read_text())

    def test_cannot_invoke_owner_tools_or_override_task_id(self):
        self.complete.side_effect = [reply("approve", package="tree"), reply("host_exec", command="pwd"),
                                     reply("guest_exec", command="pwd", task_id="other"),
                                     reply("request_package", package="unknown")]
        self.runner.run()
        self.action.assert_not_called()
        self.assertEqual(self.info["state"], "stopped")
        self.assertEqual(self.complete.call_count, 4)

    def test_pending_package_waits_for_owner_decision(self):
        self.complete.side_effect = [reply("request_package", package="tree"), reply("finish", summary="OK")]
        self.action.return_value = {"ok": True}
        self.controller.status.side_effect = [
            self.live, self.live, dict(self.live, pending_package="tree"),
            dict(self.live, last_package="tree", decision="denied"), self.live, self.live]
        with patch("kazeni.agent.time.sleep") as sleep:
            self.runner.run()
        sleep.assert_called_once()
        self.assertIn("denied", self.complete.call_args.args[2][-1]["content"])
        self.assertEqual([c.args[-1] for c in self.action.call_args_list], ["request", "finish"])

    def test_stop_during_inference_discards_late_command(self):
        def stop(*args, **kwargs):
            (self.directory / "agent.stop").touch()
            return reply("guest_exec", command="pwd")
        self.complete.side_effect = stop
        self.runner.run()
        self.action.assert_not_called()
        self.assertEqual(self.info["state"], "stopped")

    def test_stop_does_not_wait_for_blocked_provider(self):
        release = threading.Event()
        returned = threading.Event()

        def blocked(*args, **kwargs):
            (self.directory / "agent.stop").touch()
            release.wait(10)
            returned.set()
            return reply("guest_exec", command="pwd")

        self.complete.side_effect = blocked
        try:
            self.runner.run()
            self.assertFalse(returned.is_set())
            self.assertEqual(self.info["state"], "stopped")
            self.action.assert_not_called()
        finally:
            release.set()
            returned.wait(2)

    def test_pause_then_expiry_without_provider_call(self):
        self.controller.status.side_effect = [dict(self.live, paused=True), dict(self.live, expires_at=1)]
        with patch("kazeni.agent.time.sleep") as sleep:
            self.runner.run()
        sleep.assert_called_once()
        self.complete.assert_not_called()
        self.action.assert_not_called()
        self.assertEqual(self.info["state"], "stopped")

    def test_provider_failure_does_not_finish_or_leak_details(self):
        self.complete.side_effect = RuntimeError("private-value")
        self.runner.run()
        self.assertEqual(self.info["state"], "failed")
        self.assertNotIn("private-value", json.dumps(self.info))
        self.action.assert_not_called()

    def test_recovers_without_replaying_guest_commands_or_package_requests(self):
        clock = self.retry_clock()
        self.info["limit"] = 5
        self.complete.side_effect = [
            reply("guest_exec", command="make test"),
            providers.TransientProviderError("Model provider returned HTTP 429.", retry_after=3),
            reply("request_package", package="tree"),
            providers.TransientProviderError("The model provider refused the connection."),
            reply("finish", summary="Tests passed"),
        ]
        self.action.side_effect = [{"ok": True, "output": "result", "exit_code": 0},
                                   {"ok": True}, {"ok": True}]
        self.runner.run()
        self.assertEqual(self.info["step"], 5)
        self.assertEqual(self.info["state"], "finished")
        self.assertEqual([call.args[-1] for call in self.action.call_args_list], ["exec", "request", "finish"])
        self.assertEqual(self.complete.call_count, 5)
        self.assertAlmostEqual(clock.monotonic(), 4)
        retries = [event["text"] for event in self.info["events"] if event["kind"] == "retry"]
        self.assertEqual(len(retries), 4)
        self.assertIn("Retrying in 3.0 s", retries[0])
        self.assertIn("Retrying in 1.0 s", retries[2])
        self.assertEqual(retries[1::2], ["Model provider recovered."] * 2)

    def test_budget_is_checked_again_after_provider_rejection(self):
        project = SimpleNamespace(_owner=self.controller)
        usage.save_prices(project, "openai", "selected", {"input": "0", "cached": "0", "output": "1000"})
        budget.set_limit(self.controller, "5")
        self.complete.side_effect = providers.TransientProviderError("Model provider returned HTTP 429.", rejected=True)

        with patch.object(self.runner, "wait_for_retry", side_effect=lambda *_: budget.set_limit(self.controller, "0")):
            self.runner.run()

        self.complete.assert_called_once()
        self.action.assert_not_called()
        self.assertIn("available project spending budget", self.info["events"][-1]["text"])
        self.assertEqual(self.info["model_usage"], [None])
        self.assertEqual(budget.status(self.controller).unknown, 0)

    def test_budget_blocks_missing_usage_before_dispatching_a_tool(self):
        project = SimpleNamespace(_owner=self.controller)
        usage.save_prices(project, "openai", "selected", {"input": "0", "cached": "0", "output": "0"})
        budget.set_limit(self.controller, "5")
        self.complete.return_value = reply("guest_exec", command="make test")
        self.runner.run()
        self.complete.assert_called_once()
        self.action.assert_not_called()
        self.assertEqual(self.info["model_usage"], [None])
        self.assertIn("unknown cost", self.info["events"][-1]["text"])
        self.assertEqual(budget.status(self.controller).unknown, 1)

    def test_retries_stop_after_two_consecutive_failures_to_recover(self):
        clock = self.retry_clock()
        self.complete.side_effect = providers.TransientProviderError("Model provider returned HTTP 503.")
        self.runner.run()
        self.assertEqual(self.complete.call_count, 3)
        self.assertEqual(self.info["step"], 3)
        self.assertEqual(self.info["state"], "failed")
        self.assertIn("Automatic retries exhausted", self.info["events"][-1]["text"])
        self.assertAlmostEqual(clock.monotonic(), 3)
        self.action.assert_not_called()

    def test_backoff_wait_respects_pause_and_owner_stop(self):
        clock = self.retry_clock()
        advance = clock.sleep.side_effect
        self.complete.side_effect = providers.TransientProviderError("Model provider returned HTTP 503.")

        def pause_then_stop(delay):
            if self.info["state"] == "retrying":
                self.live["paused"] = True
            else:
                self.assertEqual(self.info["state"], "paused")
                self.assertEqual(self.complete.call_count, 1)
                (self.directory / "agent.stop").touch()
            advance(delay)

        clock.sleep.side_effect = pause_then_stop
        self.runner.run()
        self.assertEqual(self.complete.call_count, 1)
        self.assertEqual(self.info["state"], "stopped")
        self.assertIn("stopped by the owner", self.info["events"][-1]["text"])
        self.action.assert_not_called()

    def test_no_retry_when_wait_does_not_fit_the_deadline(self):
        clock = self.retry_clock()
        self.live["expires_at"] = clock.time() + 2
        self.complete.side_effect = providers.TransientProviderError("Model provider returned HTTP 429.", retry_after=3)
        self.runner.run()
        self.assertEqual(self.complete.call_count, 1)
        self.assertLessEqual(self.complete.call_args.kwargs["timeout"], 2)
        self.assertIn("VM session deadline", self.info["events"][-1]["text"])
        clock.sleep.assert_not_called()
        self.action.assert_not_called()

    def test_no_retry_when_wait_exceeds_the_cap(self):
        clock = self.retry_clock()
        self.complete.side_effect = providers.TransientProviderError("Model provider returned HTTP 429.", retry_after=60)
        self.runner.run()
        self.assertEqual(self.complete.call_count, 1)
        self.assertIn("requested wait exceeds", self.info["events"][-1]["text"])
        clock.sleep.assert_not_called()
        self.action.assert_not_called()

    def test_no_retry_when_turn_budget_is_exhausted(self):
        self.info["limit"] = 1
        self.complete.side_effect = providers.TransientProviderError("Model provider returned HTTP 503.")
        self.runner.run()
        self.assertEqual(self.complete.call_count, 1)
        self.assertEqual(self.info["step"], 1)
        self.assertIn("No model attempts remain", self.info["events"][-1]["text"])
        self.action.assert_not_called()

    def test_invalid_settings_rejected_before_launch(self):
        for prompt, limit in [(" ", 2), ("x"*16385, 2), ("work", 41), ("work", True)]:
            with self.assertRaises(ValueError):
                agent.validate(prompt, "local", "model", limit=limit)
        with self.assertRaises(ValueError):
            agent.validate("work", "anthropic", "model")

    def test_detached_agent_exits_when_guest_already_closed(self):
        owner = Controller(self.directory, state_dir=self.directory / "state")
        task = owner.tasks / ("e"*24)
        task.mkdir()
        record(task, {}, id=task.name, state="closed", expires_at=time.time()+15, mode="coding")
        agent.start(owner, task.name, "task", "openai", "model", key="private-value")
        for _ in range(150):
            info = agent.snapshot(task)
            if info["state"] in agent.TERMINAL:
                break
            time.sleep(.04)
        self.assertEqual(info["state"], "stopped")
        for path in task.iterdir():
            self.assertNotIn(b"private-value", path.read_bytes())

    def test_abandoned_runner_is_detected(self):
        (self.directory / "agent.json").write_text(json.dumps(self.info))
        (self.directory / "agent.lock").touch()
        self.assertEqual(agent.snapshot(self.directory)["state"], "failed")
