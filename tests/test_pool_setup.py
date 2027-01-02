"""Offscreen checks for guided compute pool consent."""
from copy import deepcopy
import os
from pathlib import Path
from threading import Event, get_ident
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kazeni import compute_pool

try:
    from PySide6.QtTest import QTest
    from kazeni.mission_ui import application
    from kazeni.pool_setup import PoolSetupDialog
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    PoolSetupDialog = None


def worker(name):
    return dict(worker=name, fingerprint="a" * 64, endpoint=["192.0.2.1", 8443, False],
                grant_sha256="b" * 64, pool_version=2, provider="anthropic",
                model="worker-model", model_destination="https://api.anthropic.com/v1",
                max_agents=2, max_turns=12, lease=600)


@unittest.skipIf(PoolSetupDialog is None, "Install PySide6 to run Mission Control")
class PoolSetupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        self.mission = SimpleNamespace(repo=Path("/project/notes"))
        self.enterContext(patch("kazeni.worker_health.registrations", return_value={"alpha": {}, "beta": {}}))
        self.enterContext(patch.object(compute_pool, "status", return_value=dict(enabled=False)))
        self.review = self.enterContext(patch.object(compute_pool, "review", side_effect=self.policy))
        self.probe = self.enterContext(patch.object(compute_pool, "_probe", side_effect=self.probe_workers))
        self.enable = self.enterContext(patch.object(compute_pool, "enable", return_value=dict(enabled=True)))
        self.dialog = PoolSetupDialog(None, self.mission)
        self.dialog.show()
        self.addCleanup(self.dialog.deleteLater)
        self.addCleanup(self.dialog.close)
        self.settle()

    @staticmethod
    def policy(_, names, *, local_model, provider, endpoint, max_turns, lease):
        local = None if local_model is None else dict(
            model=local_model, provider=provider, model_destination=endpoint,
            max_turns=max_turns, lease=lease)
        return dict(commit="d" * 40, review="c" * 32, workers=[worker(name) for name in names], local=local)

    @staticmethod
    def probe_workers(_, expected, commit):
        return [dict(worker(name), compatible=True, stale=False) for name in expected]

    def settle(self):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            QTest.qWait(15)
            if self.dialog.job is None:
                return
        self.fail("Setup did not finish its update")

    def test_setup_surfaces_keep_text_readable_on_the_mission_control_palette(self):
        def luminance(color):
            channels = color.getRgbF()[:3]
            linear = [c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4 for c in channels]
            return sum(c * weight for c, weight in zip(linear, (.2126, .7152, .0722)))

        dialog = self.dialog
        for surface in (dialog.mode.parentWidget(), dialog.selected, dialog.details):
            surface.ensurePolished()
            palette = surface.palette()
            dark, light = sorted(luminance(palette.color(role)) for role in
                                 (surface.backgroundRole(), surface.foregroundRole()))
            self.assertGreaterEqual((light + .05) / (dark + .05), 4.5, surface.objectName())

    def test_local_only_needs_explicit_enable_and_checks_no_worker(self):
        dialog = self.dialog
        dialog.resize(360, 480)
        self.assertEqual(dialog.mode.currentText(), "Local only")
        self.assertFalse(dialog.review_button.isEnabled())
        self.review.assert_not_called()
        dialog.model.setText("controller-model")
        dialog.review_button.click()
        self.settle()
        self.assertEqual(self.review.call_args.args, (self.mission, []))
        details = dialog.details.toPlainText()
        for term in (str(self.mission.repo), "d" * 40, "controller-model", "127.0.0.1:11434/v1", "3600"):
            self.assertIn(term, details)
        self.enable.assert_not_called()
        dialog.enable_button.click()
        self.settle()
        self.probe.assert_not_called()
        self.enable.assert_called_once_with(self.mission, "c" * 32)

    def test_worker_order_and_edit_invalidate_review(self):
        dialog = self.dialog
        dialog.mode.setCurrentIndex(dialog.mode.findData("remote"))
        dialog.model.setText("controller-model")
        dialog.add.click()
        self.assertFalse(dialog.add.isEnabled())
        dialog.choices.setCurrentText("beta")
        dialog.add.click()
        dialog.up.click()
        dialog.review_button.click()
        self.settle()
        self.assertEqual(self.review.call_args.args[1], ["beta", "alpha"])
        details = dialog.details.toPlainText()
        for term in ("Worker preference 1 · beta", "Worker preference 2 · alpha", "192.0.2.1",
                     "8443", "a" * 64, "b" * 64, "api.anthropic.com", "Concurrent agents  2",
                     "Turn limit  12", "Lease  600 seconds", "Pool protocol  2"):
            self.assertIn(term, details)
        dialog.back.click()
        self.assertIsNone(dialog.policy)
        dialog.enable_button.click()
        self.enable.assert_not_called()
        dialog.remove.click()
        dialog.review_button.click()
        self.settle()
        self.assertEqual(self.review.call_args.args[1], ["alpha"])

    def test_preview_only_probe_off_thread_and_changed_terms_require_new_review(self):
        dialog = self.dialog
        dialog.mode.setCurrentIndex(dialog.mode.findData("preview"))
        dialog.add.click()
        started, release = Event(), Event()
        callers = []

        def slow_review(*args, **kwargs):
            callers.append(get_ident())
            started.set()
            release.wait(5)
            return self.policy(*args, **kwargs)

        self.review.side_effect = slow_review
        dialog.review_button.click()
        try:
            self.assertTrue(started.wait(2))
            self.assertNotEqual(callers, [get_ident()])
            self.assertFalse(dialog.pages.isEnabled())
            self.enable.assert_not_called()
        finally:
            release.set()
        self.settle()
        self.assertIsNone(self.review.call_args.kwargs["local_model"])
        self.assertIn("capacity previews only", dialog.details.toPlainText())
        changed = deepcopy(self.probe_workers(None, ["alpha"], None))
        changed[0]["model_destination"] = "https://api.openai.com/v1"
        self.probe.side_effect = None
        self.probe.return_value = changed
        dialog.enable_button.click()
        self.settle()
        self.enable.assert_not_called()
        self.assertIsNone(dialog.policy)
        self.assertIn("changed worker or model terms", dialog.note.text())
        self.assertTrue(dialog.review_button.isEnabled())
