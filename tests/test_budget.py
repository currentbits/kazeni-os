from decimal import Decimal
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest

from kazeni import budget, usage


class BudgetTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.owner = SimpleNamespace(tasks=Path(directory.name))
        self.mission = SimpleNamespace(_owner=self.owner)

    def prices(self, *, output="1000"):
        usage.save_prices(self.mission, "local", "demo", {"input": "0", "output": output})

    def request(self):
        return budget.generation(self.owner, "local", "demo", [], [])

    def test_disabled_then_requires_prices_before_generation(self):
        with self.request():
            pass
        self.assertIsNone(budget.status(self.owner).limit)
        budget.set_limit(self.owner, "5")
        with self.assertRaisesRegex(budget.BudgetBlocked, "Set all token prices"):
            with self.request():
                self.fail("An unpriced request was admitted")
        self.assertEqual(budget.status(self.owner).active, 0)
        self.assertEqual(budget.status(self.owner).unknown, 0)

    def test_uses_snapshot_prices_and_checks_available_balance_every_time(self):
        self.prices()
        budget.set_limit(self.owner, "5")
        with self.request() as first:
            self.assertEqual(budget.status(self.owner).reserved, Decimal("4.096"))
            with self.assertRaisesRegex(budget.BudgetBlocked, "exceeds the available"):
                with self.request():
                    self.fail("A concurrent request exceeded the remaining estimate")
            self.prices(output="2000")
            first.report({"input": 1, "output": 1000, "pricing": {"input": 1, "output": 1000}})
        current = budget.status(self.owner)
        self.assertEqual(current.spent, Decimal("1"))
        self.assertEqual(current.reserved, 0)
        with self.assertRaisesRegex(budget.BudgetBlocked, "exceeds the available"):
            with self.request():
                self.fail("A request was admitted using outdated prices")
        budget.set_limit(self.owner, "10")
        self.assertEqual(budget.status(self.owner).spent, Decimal("1"))
        with self.request() as second:
            second.report({"input": 1, "output": 1000, "pricing": {"input": 1, "output": 1000}})
        self.assertEqual(budget.status(self.owner).spent, Decimal("3"))

    def test_rejection_releases_reservation_and_missing_usage_requires_reset(self):
        self.prices()
        budget.set_limit(self.owner, "5")
        with self.request() as denied:
            denied.report(None, rejected=True)
        self.assertEqual(budget.status(self.owner).spent, 0)
        self.assertEqual(budget.status(self.owner).unknown, 0)
        with self.assertRaisesRegex(budget.BudgetBlocked, "unknown cost"):
            with self.request() as partial:
                partial.report({"input": 1, "output": None, "pricing": {"input": 1, "output": None}})
        with self.assertRaisesRegex(budget.BudgetBlocked, "unknown cost"):
            with self.request():
                self.fail("The unknown cost was bypassed")
        self.assertEqual(budget.status(self.owner).unknown, 1)
        budget.set_limit(self.owner, "8")
        self.assertEqual(budget.status(self.owner).unknown, 1)
        current = budget.reset(self.owner)
        self.assertEqual((current.limit, current.spent, current.unknown), (8, 0, 0))

    def test_records_reported_spend_above_the_reservation(self):
        self.prices()
        budget.set_limit(self.owner, "5")
        with self.request() as charge:
            charge.report({"input": 1, "output": 6000, "pricing": {"input": 1, "output": 6000}})
        self.assertEqual(budget.status(self.owner).spent, Decimal("6"))
        with self.assertRaisesRegex(budget.BudgetBlocked, "exceeds the available"):
            with self.request():
                self.fail("Reported spend above the estimate was discarded")

    def test_reservation_survives_process_death_as_unknown(self):
        self.prices()
        budget.set_limit(self.owner, "5")
        script = """
import sys
from pathlib import Path
from types import SimpleNamespace
from kazeni import budget
with budget.generation(SimpleNamespace(tasks=Path(sys.argv[1])), "local", "demo", [], []):
    print("ready", flush=True)
    sys.stdin.read()
"""
        with subprocess.Popen([sys.executable, "-c", script, str(self.owner.tasks)],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as process:
            try:
                self.assertEqual(process.stdout.readline().strip(), "ready")
                with self.assertRaisesRegex(ValueError, "active model requests"):
                    budget.reset(self.owner)
                with self.assertRaisesRegex(budget.BudgetBlocked, "exceeds the available"):
                    with self.request():
                        self.fail("A second process ignored the active reservation")
            finally:
                process.kill()
                process.wait(timeout=10)
        current = budget.status(self.owner)
        self.assertEqual((current.active, current.unknown), (0, 1))
        with self.assertRaisesRegex(budget.BudgetBlocked, "unknown cost"):
            with self.request():
                self.fail("A second process spent after losing a reservation")

    def test_invalid_budget_state_never_enables_a_request(self):
        (self.owner.tasks / budget.FILE).write_text("{}")
        with self.assertRaisesRegex(budget.BudgetBlocked, "could not verify"):
            with self.request():
                self.fail("Invalid state was treated as disabled")
