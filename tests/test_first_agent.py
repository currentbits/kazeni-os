"""Offscreen checks for guided first launches."""

import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

try:
    from PySide6 import QtWidgets as W
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from kazeni.first_agent import FirstAgent, device
    from kazeni.mission_ui import application
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    FirstAgent = None


@unittest.skipIf(FirstAgent is None, "Install PySide6 to run the window tests")
class FirstAgentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def until(self, condition):
        for _ in range(100):
            if condition():
                return
            QTest.qWait(20)
        self.fail("Background check did not finish")

    def guide(self, checks=None):
        mission = SimpleNamespace(repo=Path("/project/<example>"), state_dir=Path("/state"))
        self.device = self.enterContext(patch("kazeni.first_agent.device.available", return_value=False))
        self.checks = self.enterContext(patch("kazeni.first_agent._host_checks",
                                               return_value=checks or [("VM", True, "")] * 5))
        guide = FirstAgent(None, mission)
        self.addCleanup(guide.close)
        guide.show()
        self.until(guide.recheck.isEnabled)
        return guide

    def choose(self, guide, provider, model):
        guide.provider.setCurrentIndex(guide.provider.findData(provider))
        if guide.model.isEditable():
            guide.model.setEditText(model)

    def test_explicit_confirmation_and_launch_settings(self):
        guide = self.guide()
        guide.accept()
        self.assertEqual(guide.settings, {})
        guide.next.click()
        self.choose(guide, "local", "tool-model")
        guide.endpoint.setText("http://[::1]:11434/v1")
        guide.next.click()
        guide.next.click()
        self.assertIn("Enter a task", guide.problem.text())
        guide.prompt.setPlainText("Inspect README\nSummarize its purpose.")
        guide.turns.setValue(5)
        guide.minutes.setValue(12)
        guide.next.click()
        self.assertIn("can forward requests", guide.review_disclosure.text())
        self.assertIn("tool-model", guide.review_model.text())
        self.assertIn("Committed HEAD", guide.review_project.text())
        self.assertFalse(guide.next.isEnabled())
        guide.accept()
        self.assertEqual(guide.settings, {})
        guide.consent.setChecked(True)
        guide.back.click()
        guide.resize(420, 400)
        guide.next.click()
        self.app.processEvents()
        self.assertFalse(guide.consent.isChecked())
        review = guide.stack.currentWidget()
        self.assertIs(self.app.focusWidget(), review)
        QTest.keyClick(review, Qt.Key_Tab)
        self.assertIs(self.app.focusWidget(), guide.review_prompt)
        QTest.keyClick(guide.review_prompt, Qt.Key_Tab)
        self.assertIs(self.app.focusWidget(), guide.consent)
        self.assertGreater(review.verticalScrollBar().value(), 0)
        QTest.keyClick(guide.consent, Qt.Key_Space)
        self.assertEqual(guide.result(), W.QDialog.Rejected)
        guide.next.setFocus()
        QTest.keyClick(guide.next, Qt.Key_Space)
        self.assertEqual(guide.result(), W.QDialog.Accepted)
        self.assertEqual(guide.settings, dict(provider="local", endpoint="http://[::1]:11434/v1",
                                              model="tool-model", prompt="Inspect README\nSummarize its purpose.",
                                              limit=5))
        self.assertEqual((guide.title, guide.lease), ("Inspect README", 720))

    def test_host_preflight_blocks_until_recheck_succeeds(self):
        checks = [("Guest image", False, "Build with make iso.")] + [("VM", True, "")] * 4
        guide = self.guide(checks)
        self.assertFalse(guide.next.isEnabled())
        self.assertIn("make iso", guide.host_checks[0].text())
        self.checks.return_value = [("VM", True, "")] * 5
        guide.recheck.click()
        self.until(guide.next.isEnabled)
        self.assertEqual(self.checks.call_count, 2)

    def test_local_discovery_validates_url_and_loads_results(self):
        guide = self.guide()
        guide.next.click()
        with patch("kazeni.first_agent.providers.local_models", return_value=["tool-model", "other-model"]) as scan:
            guide.endpoint.setText("https://example.test/hidden")
            guide.discover.click()
            scan.assert_not_called()
            self.assertIn("loopback URL", guide.problem.text())
            self.assertNotIn("hidden", guide.problem.text())
            guide.endpoint.setText("http://127.0.0.1:8000/v1")
            guide.discover.click()
            self.until(lambda: guide.model.count() == 2)
            scan.assert_called_once_with("http://127.0.0.1:8000/v1")
            self.assertEqual(guide.model.currentText(), "tool-model")
            guide.endpoint.setText("http://127.0.0.1:8001/v1")
            self.assertEqual(guide.model.count(), 0)
            self.assertFalse(guide.model.currentText())

    def test_hosted_key_precedence_and_no_review_leak(self):
        guide = self.guide()
        for typed, env, key in [("typed-token", "env-token", "typed-token"),
                                ("", "env-token", "env-token"),
                                ("", "", "vault-token")]:
            with self.subTest(key=key), patch.dict(os.environ, ANTHROPIC_API_KEY=env), \
                    patch("kazeni.first_agent.vault.lookup", return_value="vault-token") as lookup:
                guide.next.click()
                self.choose(guide, "anthropic", "exact-api-id")
                guide.key.setText(typed)
                if typed:
                    self.assertNotIn(typed, guide.key.displayText())
                guide.next.click()
                self.until(lambda: guide.stack.currentIndex() == 2)
                if typed or env:
                    lookup.assert_not_called()
                else:
                    lookup.assert_called_once_with("anthropic", Path("/state"))
                guide.prompt.setPlainText("Read the test instructions.")
                guide.next.click()
                self.assertIn("Anthropic receives the task", guide.review_disclosure.text())
                self.assertNotIn(key, guide.review_model.text())
                self.assertNotIn(key, guide.review_disclosure.text())
                self.assertEqual(guide.settings, {})
                guide.back.click()
                guide.back.click()
                self.assertEqual(guide._connection, {})
                guide.back.click()
        guide.reject()
        self.assertEqual(guide.key.text(), "")
        self.assertEqual(guide.settings, {})

    def test_device_installation_and_hosted_vault_error_are_actionable(self):
        guide = self.guide()
        guide.next.click()
        self.choose(guide, "device", device.MODEL)
        guide.next.click()
        self.assertIn("make model-setup", guide.problem.text())
        self.device.return_value = True
        guide.next.click()
        self.assertEqual(guide.stack.currentIndex(), 2)
        guide.back.click()
        self.choose(guide, "openai", "exact-api-id")
        with patch.dict(os.environ, OPENAI_API_KEY=""), \
                patch("kazeni.first_agent.vault.lookup", side_effect=ValueError("private-error")):
            guide.next.click()
            self.until(guide.next.isEnabled)
            self.assertIn("Could not read the Kazeni vault", guide.problem.text())
            self.assertNotIn("private-error", guide.problem.text())
