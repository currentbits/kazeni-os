"""Offscreen checks for fleet assignment model overrides."""
import os
from pathlib import Path
import unittest
from unittest.mock import patch

try:
    from PySide6 import QtWidgets as W
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from kazeni.mission_ui import application
    from kazeni.model_picker import ModelPicker, device, providers
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    ModelPicker = None


@unittest.skipIf(ModelPicker is None, "Install PySide6 to run the model picker tests")
class ModelPickerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def picker(self, overrides):
        children = ["Implement " + "x" * 1000, "Test the implementation", "Document it"]
        picker = ModelPicker(None, children[:len(overrides)], overrides, state_dir=Path("/state"))
        self.addCleanup(picker.deleteLater)
        self.addCleanup(picker.close)
        picker.show()
        self.app.processEvents()
        return picker

    def select(self, pane, provider):
        index = pane.provider.findData(provider)
        self.assertGreaterEqual(index, 0)
        pane.provider.setCurrentIndex(index)

    def test_inheritance_and_ordered_mixed_overrides(self):
        with patch("kazeni.model_picker.device.available", return_value=True):
            dialog = self.picker([None, None, None])
            self.assertEqual(dialog.tabs.count(), 3)
            self.assertEqual(dialog.panes[0].provider.currentText(), "Use lead’s model")
            self.assertTrue(dialog.panes[0].model.isHidden())
            self.select(dialog.panes[1], "local")
            dialog.panes[1].model.setEditText("tool-model:latest")
            dialog.panes[1].endpoint.setText("http://[::1]:8000/v1")
            self.assertIn("local server", dialog.panes[1].disclosure.text())
            self.select(dialog.panes[2], "device")
            self.assertIn("this host", dialog.panes[2].disclosure.text())
            dialog.findChild(W.QPushButton, "primary").click()
        self.assertEqual(dialog.result(), W.QDialog.Accepted)
        self.assertEqual(dialog.overrides, [
            None,
            dict(provider="local", model="tool-model:latest", key="", endpoint="http://[::1]:8000/v1"),
            dict(provider="device", model=device.MODEL, key="", endpoint=providers.DEFAULT_ENDPOINT),
        ])

    def test_reopen_switch_and_reset_clear_credentials(self):
        original = dict(provider="openai", model="custom-model", key="typed-token",
                        endpoint=providers.DEFAULT_ENDPOINT)
        overrides = [original, None]
        dialog = self.picker(overrides)
        pane = dialog.panes[0]
        self.assertEqual(dialog.tabs.count(), 2)
        self.assertEqual(pane.model.currentText(), "custom-model")
        self.assertEqual(pane.key.text(), "typed-token")
        self.assertEqual(pane.key.echoMode(), W.QLineEdit.Password)
        self.assertNotIn("typed-token", pane.key.displayText())
        self.select(pane, "anthropic")
        self.assertEqual(pane.key.text(), "")
        self.assertIn("Anthropic", pane.disclosure.text())
        pane.key.setText("other-token")
        dialog.findChild(W.QDialogButtonBox).button(W.QDialogButtonBox.Reset).click()
        self.assertIsNone(pane.provider.currentData())
        self.assertEqual(pane.key.text(), "")
        dialog.accept()
        self.assertEqual(dialog.overrides, [None, None])
        self.assertEqual(overrides, [original, None])

    def test_explicit_environment_vault_precedence(self):
        for field, env, expected in (("typed", "environment", "typed"),
                                     ("", "environment", "environment"), ("", "", "stored")):
            with self.subTest(field=field, env=env), patch.dict(os.environ, ANTHROPIC_API_KEY=env), \
                    patch("kazeni.model_picker.vault.lookup", return_value="stored") as lookup:
                dialog = self.picker([None, None])
                pane = dialog.panes[1]
                dialog.tabs.setCurrentIndex(1)
                self.select(pane, "anthropic")
                pane.key.setText(field)
                QTest.keyClick(pane.key, Qt.Key_Return)
                self.assertEqual(dialog.result(), W.QDialog.Accepted)
                self.assertEqual(dialog.overrides[1]["key"], expected)
                self.assertEqual(pane.key.text(), "")
                if expected == "stored":
                    lookup.assert_called_once_with("anthropic", Path("/state"))
                else:
                    lookup.assert_not_called()

    def test_invalid_assignment_opens_its_tab_and_never_renders_secrets(self):
        dialog = self.picker([None, None])
        pane = dialog.panes[1]
        self.select(pane, "local")
        pane.model.setEditText("local-model")
        pane.endpoint.setText("https://example.test/secret-fragment")
        dialog.accept()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.tabs.currentIndex(), 1)
        self.assertIn("HTTP loopback URL", dialog.problem.text())
        self.assertNotIn("secret-fragment", dialog.problem.text())
        self.assertEqual(dialog.overrides, [None, None])

        self.select(pane, "openai")
        with patch.dict(os.environ, OPENAI_API_KEY=""), \
                patch("kazeni.model_picker.vault.lookup", side_effect=ValueError("vault-secret")):
            dialog.accept()
        self.assertTrue(dialog.isVisible())
        self.assertIn("Kazeni vault", dialog.problem.text())
        self.assertNotIn("vault-secret", dialog.problem.text())
        QTest.qWait(20)
        self.assertLessEqual(dialog.height(), dialog.screen().availableGeometry().height())
        self.assertLessEqual(dialog.width(), dialog.screen().availableGeometry().width())
        self.assertFalse(pane.key.geometry().intersects(pane.disclosure.geometry()))
        pane.key.setText("unused-token")
        QTest.keyClick(dialog, Qt.Key_Escape)
        self.assertFalse(dialog.isVisible())
        self.assertEqual(pane.key.text(), "")
        self.assertEqual(dialog.overrides, [None, None])
