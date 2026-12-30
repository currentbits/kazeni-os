from decimal import Decimal
from email.message import Message
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
from urllib.error import HTTPError
import unittest
from unittest.mock import patch

from kazeni import agent, providers, usage

try:
    from PySide6 import QtWidgets as W
    from kazeni.usage_ui import BudgetDialog, PriceDialog, UsageDialog
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    UsageDialog = None


class UsageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.mission = SimpleNamespace(_owner=SimpleNamespace(tasks=self.root))

    def test_usage_survives_invalid_reply_and_rejects_bad_counts(self):
        response = {
            "status": "incomplete",
            "output": [],
            "usage": {"input_tokens": 130, "input_tokens_details": {"cached_tokens": 100},
                      "output_tokens": 12, "output_tokens_details": {"reasoning_tokens": 10}},
        }
        with patch.object(providers, "_request", return_value=response):
            with self.assertRaises(providers.ProviderError) as failed:
                providers.complete("openai", "demo", [], [], key="test")
        self.assertEqual(failed.exception.usage, {
            "input": 130, "output": 12, "pricing": {"input": 30, "cached": 100, "output": 12},
        })
        counts = providers._token_usage("local", {"prompt_tokens": True, "completion_tokens": 0})
        self.assertEqual(counts["input"], None)
        self.assertEqual(counts["output"], 0)

    def test_hosted_response_headers_record_only_reported_rate_fields(self):
        headers = Message()
        headers["X-RateLimit-Limit-Requests"] = "60"
        headers["X-RateLimit-Remaining-Requests"] = "0"
        headers["X-RateLimit-Reset-Requests"] = "1m2.5s"
        headers["X-RateLimit-Remaining-Tokens"] = "secret-value"
        headers["Authorization"] = "secret-value"
        headers["Retry-After"] = "8"
        error = HTTPError(providers.OPENAI_URL, 429, "Rate limited", headers, None)
        with (patch.object(providers, "build_opener") as opener,
              patch.object(providers.time, "time", return_value=1000),
              self.assertRaises(providers.TransientProviderError) as failed):
            opener.return_value.open.side_effect = error
            providers.complete("openai", "demo", [], [], key="test")
        self.assertEqual(failed.exception.retry_after, 8)
        self.assertEqual(failed.exception.rate_limits, {
            "observed_at": 1000, "buckets": {"requests": {"limit": 60, "remaining": 0, "reset": 1062.5}},
        })

    def test_anthropic_reset_requires_an_explicit_time_zone(self):
        limits = providers._rate_limits("anthropic", {
            "anthropic-ratelimit-input-tokens-reset": "2026-01-01T10:00:00+02:00",
            "anthropic-ratelimit-output-tokens-reset": "2026-01-01T10:00:00",
            "anthropic-ratelimit-output-tokens-limit": "1000",
            "anthropic-workspace-id": "private",
        }, 1)
        self.assertEqual(limits["buckets"], {
            "input-tokens": {"reset": 1767254400},
            "output-tokens": {"limit": 1000},
        })
        self.assertIsNone(providers._rate_limits("openai", {"Retry-After": "9"}, 1))

    def test_observed_attempt_recorded_even_when_vm_stops_after_provider_reply(self):
        run = {"provider": "openai", "model": "demo", "prompt": "Do work", "state": "waiting",
               "step": 0, "limit": 4, "events": []}
        owner = SimpleNamespace(path=lambda _: self.root, tasks=self.root)
        worker = agent.Agent(owner, "test", run, {})
        reply = {"text": "finished", "calls": [], "usage": {
            "input": 100, "output": 12, "pricing": {"input": 100, "output": 12, "cached": 0},
        }, "rate_limits": {"observed_at": 1000, "buckets": {"requests": {"remaining": 5}}}}
        with (patch.object(worker, "ready", side_effect=[{"expires_at": time.time() + 10},
                                                        agent.Stop("Owner stopped the VM.")]),
              patch.object(worker, "infer", return_value=reply)):
            worker.run()
        record = json.loads((self.root / "agent.json").read_text())
        self.assertEqual((record["state"], record["model_usage"]), ("stopped", [reply["usage"]]))
        self.assertEqual(record["rate_limits"], reply["rate_limits"])

    def test_missing_and_complete_usage_exclude_unpriced_categories(self):
        counts = providers._token_usage("anthropic", {
            "input_tokens": 100, "output_tokens": 50, "cache_read_input_tokens": 20,
            "cache_creation_input_tokens": 30,
            "cache_creation": {"ephemeral_5m_input_tokens": 10, "ephemeral_1h_input_tokens": 20},
        })
        self.assertEqual((counts["input"], counts["output"]), (150, 50))
        self.assertEqual(counts["pricing"], {"input": 100, "output": 50, "cached": 20,
                                            "write_5m": 10, "write_1h": 20})
        run = {"state": "finished", "provider": "anthropic", "model": "demo", "model_usage": [counts, None]}
        older = {"state": "finished", "provider": "openai", "model": "demo", "step": 4}
        tasks = [{"id": "new", "state": "closed", "agent": run, "started_at": 1, "closed_at": 121},
                 {"id": "older", "state": "closed", "agent": older},
                 {"id": "manual", "state": "suspended", "started_at": 30, "suspended_seconds": 30,
                  "suspended_at": 100}]
        usage.save_prices(self.mission, "anthropic", "demo", {"input": "10", "output": "20"})
        usage.save_prices(self.mission, "openai", "demo", {"input": "2"})
        rows, totals = usage.summarize(tasks, usage.load_prices(self.mission), now=130)
        self.assertEqual(rows[1]["input"], None)
        self.assertEqual(rows[2]["seconds"], 40)
        self.assertEqual((totals["seconds"], totals["input"], totals["output"]), (160, 150, 50))
        self.assertEqual((totals["attempts"], totals["input_reported"], totals["priced"]), (6, 1, 0))
        self.assertEqual(totals["cost"], Decimal("0.002"))
        self.assertEqual((totals["cached"], totals["cached_reported"]), (20, 1))
        grouped = usage.by_provider(rows)
        self.assertEqual((grouped["anthropic"]["cost"], grouped["anthropic"]["seconds"]), (Decimal("0.002"), 120))
        self.assertIsNone(grouped["openai"]["cached"])
        usage.save_prices(self.mission, "anthropic", "demo", {})
        self.assertEqual(set(usage.load_prices(self.mission)), {("openai", "demo")})
        with self.assertRaises(ValueError):
            usage.save_prices(self.mission, "openai", "demo", {"input": "NaN"})

    def test_partial_openai_cache_breakdown_does_not_invent_input_cost(self):
        counts = providers._token_usage("openai", {"input_tokens": 17, "output_tokens": 2})
        self.assertEqual(counts["input"], 17)
        run = {"state": "finished", "provider": "openai", "model": "demo", "model_usage": [counts]}
        task = {"id": "new", "state": "closed", "agent": run}
        prices = {("openai", "demo"): {"input": Decimal(10), "output": Decimal(20)}}
        _, totals = usage.summarize([task], prices)
        self.assertEqual(totals["cost"], Decimal("0.00004"))
        self.assertEqual(totals["priced"], 0)


@unittest.skipIf(UsageDialog is None, "Install PySide6 to run the usage dialog tests")
class UsageDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = W.QApplication.instance() or W.QApplication([])

    def test_owner_sets_rates_and_refreshes_the_session_estimate(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        repo = Path(temporary.name)
        counts = providers._token_usage("openai", {
            "input_tokens": 500, "input_tokens_details": {"cached_tokens": 100}, "output_tokens": 200,
        })
        run = {"provider": "openai", "model": "demo", "state": "finished", "model_usage": [counts, None]}
        task = {"id": "test", "state": "closed", "outcome": "success", "agent": run,
                "started_at": 1, "closed_at": 61}
        resources = {"active": 1, "limit": 4, "available": 3, "reserved_mib": 3072,
                     "available_mib": 8192, "cpus": 6, "reserved_cpus": 2}
        mission = SimpleNamespace(repo=repo, _owner=SimpleNamespace(tasks=repo),
                                  tasks=lambda: [task], resources=lambda: resources)
        dialog = UsageDialog(None, mission)
        self.addCleanup(dialog.close)
        dialog.show()
        self.app.processEvents()
        self.assertTrue(dialog.timer.isActive())
        self.assertEqual(dialog.slots.text(), "VM slots: 1 of 4 in use")
        self.assertEqual(dialog.table.item(0, 6).text(), "—")
        prices = PriceDialog(dialog, mission, {("openai", "demo")}, ("openai", "demo"))
        prices.rates["input"].setText("10")
        prices.rates["output"].setText("20")
        prices.rates["cached"].setText("0")
        prices.save()
        self.assertEqual(prices.result(), W.QDialog.Accepted)
        dialog.refresh()
        self.assertEqual(dialog.table.item(0, 6).text(), "$0.008 *")
        self.assertEqual(dialog.table.item(0, 7).text(), "100 †")
        self.assertEqual(dialog.providers.item(0, 5).text(), "$0.008 *")
        self.assertEqual(dialog.rates.item(0, 2).text(), "Unknown")
        run["rate_limits"] = {"observed_at": 1000, "buckets": {"requests": {"remaining": 0, "reset": 1001}}}
        dialog.refresh()
        self.assertEqual(dialog.rates.item(0, 2).text(), "Requests")
        self.assertEqual(dialog.rates.item(0, 3).text(), "—")
        self.assertEqual(dialog.rates.item(0, 4).text(), "0")
        self.assertEqual(dialog.rates.item(0, 5).text(), "1970-01-01 00:16:41")
        dialog.close()
        self.assertFalse(dialog.timer.isActive())

    def test_owner_enables_changes_and_resets_project_limit(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        repo = Path(temporary.name)
        mission = SimpleNamespace(repo=repo, _owner=SimpleNamespace(tasks=repo), tasks=lambda: [],
                                  resources=lambda: {"active": 0, "limit": 4, "available": 4,
                                                     "reserved_mib": 0, "available_mib": 8192,
                                                     "cpus": 6, "reserved_cpus": 0})
        dialog = UsageDialog(None, mission)
        self.addCleanup(dialog.close)
        settings = BudgetDialog(dialog, mission, dialog.current_budget)
        settings.enabled.setChecked(True)
        settings.amount.setText("invalid")
        settings.save()
        self.assertIn("Enter a USD limit", settings.error.text())
        settings.amount.setText("2.50")
        settings.save()
        dialog.refresh()
        self.assertIn("$2.50 limit", dialog.spending.text())
        reloaded = BudgetDialog(dialog, mission, dialog.current_budget)
        self.assertEqual(reloaded.amount.text(), "2.5")
        with patch.object(W.QMessageBox, "question", return_value=W.QMessageBox.Reset):
            reloaded.reset()
        dialog.refresh()
        self.assertIn("$2.50 limit", dialog.spending.text())
        reloaded.enabled.setChecked(False)
        reloaded.save()
        dialog.refresh()
        self.assertTrue(dialog.spending.text().startswith("Off"))


if __name__ == "__main__":
    unittest.main()
