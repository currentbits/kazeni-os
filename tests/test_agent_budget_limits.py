import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from kazeni import budget, studio_budget, usage


LEAD = "a" * 24
REPAIR = "b" * 24
REPORTED = {"input": 1, "output": 1000, "pricing": {"input": 1, "output": 1000}}


class AgentBudgetLimitsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.owner = SimpleNamespace(tasks=Path(directory.name))
        self.mission = SimpleNamespace(_owner=self.owner)
        usage.save_prices(self.mission, "local", "demo", {"input": "0", "output": "1000"})

    def configure(self, project, agent):
        plan = studio_budget.plan(self.mission, project, agent)
        return studio_budget.configure(self.mission, project, agent, plan["token"])

    def attempt(self, agent_id):
        return budget.generation(self.owner, "local", "demo", [], [], agent_id=agent_id)

    def test_agent_spend_and_reservations_follow_the_agent_identity(self):
        self.assertEqual(self.configure("", "5")["agent_limit"], "5")
        with self.attempt(LEAD) as lead:
            with self.assertRaisesRegex(budget.BudgetBlocked, "agent spending budget"):
                with self.attempt(LEAD):
                    self.fail("Overlapping requests surpassed one agent's cap.")
            with self.attempt(REPAIR) as repair:
                self.assertEqual(studio_budget.status(self.mission)["reserved"], "8.192")
                repair.report(None, rejected=True)
            lead.report(REPORTED)
        self.assertEqual(studio_budget.status(self.mission)["spent"], "1")
        with self.assertRaisesRegex(budget.BudgetBlocked, "agent spending budget"):
            with self.attempt(LEAD):
                self.fail("An agent's earlier charge was omitted.")
        with self.attempt(REPAIR) as repair:
            repair.report(REPORTED)
        budget.reset(self.owner)
        with self.attempt(LEAD) as lead:
            lead.report(REPORTED)

    def test_joint_limits_and_legacy_project_limit_configuration(self):
        self.configure("5", "10")
        with self.attempt(LEAD) as lead:
            with self.assertRaisesRegex(budget.BudgetBlocked, "project spending budget"):
                with self.attempt(REPAIR):
                    self.fail("The per-agent limit bypassed the project cap.")
            lead.report(REPORTED)
        budget.set_limit(self.owner, None)
        self.assertEqual(studio_budget.status(self.mission)["agent_limit"], "10")
        self.configure("0", "")
        self.assertEqual(studio_budget.status(self.mission)["limit"], "0")

    def test_enabling_agent_limits_preserves_tracked_spend(self):
        self.configure("10", "")
        with self.attempt(LEAD) as lead:
            lead.report(REPORTED)
        self.configure("", "5")
        with self.assertRaisesRegex(budget.BudgetBlocked, "agent spending budget"):
            with self.attempt(LEAD):
                self.fail("Toggling policy erased tracked agent spend.")

    def test_review_checks_revision_and_proposed_limits(self):
        plan = studio_budget.plan(self.mission, "10.000", "5")
        self.assertEqual((plan["limit"], plan["agent_limit"]), ("10", "5"))
        with self.assertRaisesRegex(ValueError, "Review them again"):
            studio_budget.configure(self.mission, "10", "", plan["token"])
        budget.set_limit(self.owner, "9")
        budget.set_limit(self.owner, None)
        with self.assertRaisesRegex(ValueError, "Review them again"):
            studio_budget.configure(self.mission, "10", "5", plan["token"])

    def test_old_state_preserves_project_spend_and_unknown_attempts(self):
        (self.owner.tasks / budget.FILE).write_text(json.dumps(
            dict(version=1, limit=7 * budget.UNITS_PER_USD, spent=budget.UNITS_PER_USD,
                 unknown=1, pending={})))
        result = self.configure("", "5")
        self.assertEqual(result["spent"], "1")
        self.assertEqual(result["unknown"], 1)
        with self.assertRaisesRegex(budget.BudgetBlocked, "unknown cost"):
            with self.attempt(LEAD):
                self.fail("Changing policy bypassed unknown usage.")
