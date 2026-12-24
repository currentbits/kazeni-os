import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kazeni import agent_workflows as workflows, budget, providers, task_planner, usage


GOAL = "Fix settings search and document the new keyboard shortcut."
PLAN = {"title": "Settings search", "children": ["Fix settings search", "Document the shortcut"],
        "needs": [[], []], "prompt": "Run the settings tests and check the documented shortcut."}
OBSERVED = {"input": 8, "output": 3, "pricing": {"input": 8, "output": 3}}


class OfflinePlanTest(unittest.TestCase):
    def test_splits_actions_and_keeps_original_goal_for_lead(self):
        draft = task_planner.offline_plan(GOAL, limit=8, minutes=12)
        self.assertEqual(draft["children"], ["Fix settings search", "document the new keyboard shortcut."])
        self.assertEqual(draft["needs"], [[], [0]])
        self.assertTrue(draft["prompt"].endswith(GOAL))
        self.assertEqual((draft["limit"], draft["minutes"]), (8, 12))
        self.assertEqual(workflows.normalize(draft), draft)

    def test_uses_verification_for_one_goal(self):
        goal = "Improve navigation in the settings window"
        draft = task_planner.offline_plan(goal)
        self.assertEqual(draft["children"][0], goal)
        self.assertIn(goal, draft["children"][1])
        self.assertEqual(draft["needs"], [[], [0]])

    def test_splits_six_list_items_and_groups_work_under_small_turn_budget(self):
        goal = "\n".join(f"- Update area {i}" for i in range(1, 7))
        draft = task_planner.offline_plan(goal)
        self.assertEqual(len(draft["children"]), 6)
        self.assertEqual(draft["needs"], [[], [0], [1], [2], [3], [4]])
        draft = task_planner.offline_plan(goal, limit=4)
        self.assertEqual(len(draft["children"]), 3)
        self.assertIn("Update area 6", draft["children"][-1])

    def test_validates_bounded_goal(self):
        draft = task_planner.offline_plan("💫" * (task_planner.GOAL_LIMIT // 2))
        self.assertEqual(workflows.normalize(draft), draft)
        for bad in ("", ";;", "x" * (task_planner.GOAL_LIMIT + 1), "\x00",
                    "Use sk-ant-api03-abcdefghijklmnopqrstuvwxyz"):
            with self.subTest(bad=bad[:25]), self.assertRaises(ValueError):
                task_planner.offline_plan(bad)


class ModelPlanTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.owner = SimpleNamespace(tasks=Path(temp.name), repo=Path("/sensitive/repo"))
        self.mission = SimpleNamespace(_owner=self.owner)

    def complete(self, reply, **controls):
        with patch.object(providers, "complete", return_value=reply) as complete:
            draft = task_planner.model_plan(self.owner, GOAL, provider="local", model="test", **controls)
        return draft, complete

    def test_uses_only_goal_and_no_tools(self):
        key = "test-provider-key"
        reply = {"text": json.dumps(PLAN), "calls": []}
        with patch.object(providers, "complete", return_value=reply) as complete:
            draft = task_planner.model_plan(self.owner, GOAL, provider="openai", model="test", key=key)
        provider, model, messages, tools = complete.call_args.args
        self.assertEqual((provider, model, tools), ("openai", "test", []))
        self.assertEqual(messages[1:], [{"role": "user", "content": GOAL}])
        self.assertNotIn(key, str(messages))
        self.assertNotIn(str(self.owner.repo), str(messages))
        self.assertEqual(complete.call_args.kwargs["key"], key)
        self.assertEqual(draft["needs"], PLAN["needs"])
        self.assertTrue(draft["prompt"].endswith(GOAL))
        self.assertEqual(workflows.normalize(draft), draft)
        self.assertEqual(list(self.owner.tasks.iterdir()), [])

    def test_rejects_invalid_structure_and_tools(self):
        samples = [
            {"text": json.dumps(PLAN), "calls": [{"name": "bash"}]},
            {"text": json.dumps(PLAN | {"version": 1}), "calls": []},
            {"text": json.dumps(PLAN | {"children": ["same", " Same "]}), "calls": []},
            {"text": json.dumps(PLAN | {"needs": [[], [True]]}), "calls": []},
            {"text": json.dumps(PLAN | {"needs": [[1], []]}), "calls": []},
            {"text": json.dumps(PLAN | {"children": ["First", "Second", "Third"],
                                       "needs": [[], [0], [0]]}), "calls": []},
            {"text": json.dumps(PLAN | {"prompt": "Use sk-ant-api03-abcdefghijklmnopqrstuvwxyz"}), "calls": []},
            {"text": '{"title": "extra", ' + json.dumps(PLAN)[1:], "calls": []},
            {"text": " []" * task_planner.REPLY_LIMIT, "calls": []},
            {"text": f"```json\n{json.dumps(PLAN)}\n```", "calls": []},
        ]
        for reply in samples:
            with self.subTest(reply=str(reply)[:110]), self.assertRaisesRegex(ValueError, "invalid workflow"):
                self.complete(reply)

    def test_preflight_blocks_provider(self):
        usage.save_prices(self.mission, "local", "test", {"input": "1", "output": "2"})
        budget.set_limit(self.owner, "0")
        with patch.object(providers, "complete") as complete:
            with self.assertRaises(budget.BudgetBlocked):
                task_planner.model_plan(self.owner, GOAL, provider="local", model="test")
            complete.assert_not_called()
        self.assertEqual(budget.status(self.owner).active, 0)

    def test_counts_request_even_if_draft_is_invalid(self):
        usage.save_prices(self.mission, "local", "test", {"input": "1", "output": "2"})
        budget.set_limit(self.owner, "1")
        with self.assertRaisesRegex(ValueError, "invalid workflow"):
            self.complete({"text": "invalid", "calls": [], "usage": OBSERVED})
        status = budget.status(self.owner)
        self.assertEqual(str(status.spent), "0.000014000000")
        self.assertEqual((status.active, status.unknown), (0, 0))

    def test_rejected_request_is_not_retried_or_charged(self):
        usage.save_prices(self.mission, "local", "test", {"input": "1", "output": "2"})
        budget.set_limit(self.owner, "1")
        refused = providers.TransientProviderError("Rejected", rejected=True)
        with patch.object(providers, "complete", side_effect=refused) as complete:
            with self.assertRaises(providers.TransientProviderError):
                task_planner.model_plan(self.owner, GOAL, provider="local", model="test")
        complete.assert_called_once()
        status = budget.status(self.owner)
        self.assertEqual((status.spent, status.active, status.unknown), (0, 0, 0))
