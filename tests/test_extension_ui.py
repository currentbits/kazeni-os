"""Offscreen checks for owner consent and the signed update review."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests.qt_cleanup import close_window

try:
    from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QPushButton, QVBoxLayout, QWidget
except ModuleNotFoundError as error:
    if error.name != "PySide6":
        raise
    QApplication = None


@unittest.skipIf(QApplication is None, "Install PySide6 to try the extensions page.")
class ExtensionPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import sys

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        desktop = Path(__file__).resolve().parents[1] / "desktop"
        with patch.object(sys, "path", [str(desktop), *sys.path]):
            import extension_ui
        cls.ui = extension_ui
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        class Settings(self.ui.ExtensionsPage, QWidget):
            def __init__(self):
                super().__init__()
                self.layout = QVBoxLayout(self)
                self.feedback = QLabel()
                self.layout.addWidget(self.feedback)
                self.build_extensions()

            def page(self, name, title, detail, refresher):
                return self.layout

            def card(self, layout, title):
                return layout

            def button(self, layout, title, callback):
                button = QPushButton(title)
                button.clicked.connect(callback)
                layout.addWidget(button)
                return button

        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root), "KAZENI_NO_EXTENSIONS": "0"}))
        self.enterContext(patch.object(self.ui, "tr", lambda value: value))
        self.settings = Settings()
        self.addCleanup(close_window, self.settings)
        self.store = self.settings.extension_store

    def choose_example(self, index, accept):
        self.settings.extension_example.setCurrentIndex(index)
        dialogs = []

        def finish(dialog):
            dialogs.append(dialog)
            return accept

        with patch.object(self.ui.ExtensionReview, "exec", finish):
            self.settings.extension_example_button.click()
        (dialog,) = dialogs
        text = "\n".join(label.text() for label in dialog.findChildren(QLabel))
        buttons = {button.text() for button in dialog.findChildren(QPushButton)}
        return text, buttons

    def test_enable_requires_explicit_owner_choice(self):
        text, buttons = self.choose_example(0, self.ui.QDialog.DialogCode.Accepted)
        self.assertIn("Signing identity", text)
        self.assertIn("Compatible Kazeni versions", text)
        self.assertIn("Local running and queued job counts", text)
        self.assertIn("Install", buttons)
        self.assertFalse(self.store.state()["enabled"])
        enable = self.settings.extension_actions["enable"]
        for answer, allowed in ((QMessageBox.StandardButton.Cancel, False), (QMessageBox.StandardButton.Yes, True)):
            with patch.object(QMessageBox, "question", return_value=answer) as prompt:
                enable.click()
                prompt.assert_called_once()
            self.assertEqual(self.store.state()["enabled"], allowed)
        self.settings.extension_actions["revoke"].click()
        self.assertFalse(self.store.state()["granted"])

    def test_retired_signing_key_requires_removal_and_new_consent(self):
        self.choose_example(0, self.ui.QDialog.DialogCode.Accepted)
        self.store.enable(expected=self.store.state(), allow_counts=True)
        with patch.object(self.ui.extension, "KEY_FINGERPRINT", "0" * 64):
            self.settings.refresh_extensions()
            self.assertIn("Remove it", self.settings.extension_summary.text())
            self.assertFalse(self.settings.extension_example_button.isEnabled())
            self.assertFalse(self.settings.extension_actions["enable"].isEnabled())
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                self.settings.extension_actions["remove"].click()
            self.assertIsNone(self.store.state()["current"])
        self.choose_example(0, self.ui.QDialog.DialogCode.Accepted)
        self.assertFalse(self.store.state()["granted"])
        self.assertFalse(self.store.state()["enabled"])

    def test_signed_permission_expansion_has_no_install_action(self):
        self.choose_example(0, self.ui.QDialog.DialogCode.Accepted)
        state = self.store.state()
        text, buttons = self.choose_example(2, self.ui.QDialog.DialogCode.Rejected)
        self.assertIn("Added permissions\nRead the clipboard", text)
        self.assertIn("unsupported permissions", text)
        self.assertEqual(buttons, {"Close"})
        self.assertEqual(self.store.state(), state)
        text, buttons = self.choose_example(1, self.ui.QDialog.DialogCode.Accepted)
        self.assertIn("Requested permissions are unchanged.", text)
        self.assertIn("Install update", buttons)
        self.assertEqual(self.store.state()["previous"], state["current"])


if __name__ == "__main__":
    unittest.main()
