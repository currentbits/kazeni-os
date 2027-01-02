"""Offscreen checkpoint manager tests using mocked administrator commands."""

import json
import os
import unittest
from unittest.mock import patch

from tests.qt_cleanup import close_window

try:
    from PySide6.QtTest import QTest
    from desktop import system_ui
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    system_ui = None

RUNNING = "kazeni-recovery-20261231T181309Z-abcdef01"
PROTECTED = "kazeni-recovery-20261230T181309Z-abcdef02"
OLDER = "kazeni-recovery-20261229T181309Z-abcdef03"
TOKEN = "a1" * 32


def inventory():
    return dict(root_free=2 * 1024**3, boot_free=512 * 1024**2, checkpoints=[
        dict(id=RUNNING, version="0.58.0", boot_bytes=9 * 1024**2, exclusive_bytes=None,
             running=True, complete=True, reason="This checkpoint is running.", token=None),
        dict(id=PROTECTED, version="0.58.0", boot_bytes=9 * 1024**2, exclusive_bytes=None,
             running=False, complete=True, reason="Latest usable checkpoint.", token=None),
        dict(id=OLDER, version="0.57.0", boot_bytes=3 * 1024**2, exclusive_bytes=4096,
             running=False, complete=False, reason="Removal can be resumed.", token=TOKEN),
    ])


@unittest.skipIf(system_ui is None, "Install PySide6 to run the checkpoint tests")
class CheckpointManagerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = system_ui.QApplication.instance() or system_ui.QApplication([])

    def setUp(self):
        for target, name, options in (
            (system_ui.Settings, "query", {}),
            (system_ui, "installed_session", {"return_value": True}),
            (system_ui, "admin_action", {}),
        ):
            patcher = patch.object(target, name, **options)
            mock = patcher.start()
            self.addCleanup(patcher.stop)
            if name == "admin_action":
                self.admin = mock
        self.window = system_ui.Settings()
        self.addCleanup(close_window, self.window)
        self.window.nav.setCurrentRow(self.window.page_index("Updates & recovery"))
        self.window.show_recovery_boot("@")

    def load(self, response=None):
        self.window.checkpoint_refresh.click()
        self.assertEqual(self.admin.call_args.args[1], [system_ui.RECOVERY, "list"])
        self.admin.call_args.args[4](True, json.dumps(inventory() if response is None else response))

    def use_confirmation(self, key=None, before=None):
        dialogs = []

        def inspect_dialog():
            dialog = self.app.activeModalWidget()
            if isinstance(dialog, system_ui.QMessageBox):
                dialogs.append((dialog.objectName(), dialog.informativeText(),
                                dialog.defaultButton() == dialog.button(dialog.StandardButton.Cancel)))
                if before:
                    before()
                if key:
                    QTest.keyClick(dialog, key)
                else:
                    dialog.findChild(system_ui.QPushButton, "checkpointConfirmRemove").click()

        system_ui.QTimer.singleShot(0, inspect_dialog)
        self.window.checkpoint_remove.click()
        self.assertEqual(len(dialogs), 1)
        name, preview, default_cancel = dialogs[0]
        self.assertEqual(name, "checkpointConfirmation")
        self.assertIn("boot menu entry, EFI boot files and Btrfs snapshot", preview)
        self.assertIn("abcdef03", preview)
        self.assertTrue(default_cancel)

    def test_inventory_is_opt_in_and_supports_keyboard_selection_on_narrow_page(self):
        self.admin.assert_not_called()
        self.assertTrue(self.window.checkpoint_list.isHidden())
        self.window.resize(620, 410)
        self.window.show()
        self.load()
        self.app.processEvents()
        self.assertEqual(self.window.pages.currentWidget().horizontalScrollBar().maximum(), 0)
        self.assertIn("System partition · 2.0 GiB", self.window.checkpoint_storage.text())
        self.assertIn("EFI boot partition · 512.0 MiB", self.window.checkpoint_storage.text())
        self.assertIn("31 December 2026", self.window.checkpoint_list.item(0).text())
        self.assertIn("Running · Protected", self.window.checkpoint_details.text())
        self.assertIn("Btrfs exclusive estimate · Unavailable", self.window.checkpoint_details.text())
        self.assertFalse(self.window.checkpoint_remove.isEnabled())
        QTest.keyClick(self.window.checkpoint_list, system_ui.Qt.Key.Key_Down)
        self.assertIn("Latest usable checkpoint.", self.window.checkpoint_details.text())
        self.assertFalse(self.window.checkpoint_remove.isEnabled())
        QTest.keyClick(self.window.checkpoint_list, system_ui.Qt.Key.Key_Down)
        details = self.window.checkpoint_details.text()
        for line in ("Incomplete", "Removal can be resumed.", "0.57.0", "3.0 MiB", "4.0 KiB"):
            self.assertIn(line, details)
        self.assertTrue(self.window.checkpoint_remove.isEnabled())

    def test_cancel_and_stale_selection_never_call_remove(self):
        self.load()
        for key in (system_ui.Qt.Key.Key_Return, system_ui.Qt.Key.Key_Escape):
            self.window.checkpoint_list.setCurrentRow(2)
            self.use_confirmation(key)
            self.assertEqual(self.admin.call_count, 1)
        self.use_confirmation(before=lambda: self.window.checkpoint_list.setCurrentRow(1))
        self.assertEqual(self.admin.call_count, 1)

    def test_confirmed_removal_blocks_recovery_actions_and_invalidates_every_token(self):
        for success, result in ((False, "Checkpoint changed. List it again."),
                                (True, "Recovery checkpoint removed.")):
            with self.subTest(success=success):
                self.load()
                self.window.checkpoint_list.setCurrentRow(2)
                self.use_confirmation()
                call = self.admin.call_args
                self.assertEqual(call.args[1], [system_ui.RECOVERY, "remove", OLDER, TOKEN])
                self.assertIsNone(call.kwargs["timeout"])
                self.assertFalse(self.window.checkpoint_refresh.isEnabled())
                self.assertFalse(self.window.recovery_check.isEnabled())
                self.assertTrue(all(not button.isEnabled() for button in self.window.recovery_buttons.values()))
                self.assertFalse(self.window.close())
                call.args[4](success, result)
                self.assertIn(result, self.window.checkpoint_notice.text())
                self.assertTrue(self.window.checkpoint_refresh.isEnabled())
                self.assertEqual(self.window.checkpoint_list.count(), 0)

    def test_refresh_errors_and_empty_list_drop_previous_inventory(self):
        self.load()
        self.window.checkpoint_refresh.click()
        callback = self.admin.call_args.args[4]
        self.assertFalse(self.window.checkpoint_remove.isEnabled())
        callback(False, "Administrator access denied.")
        self.assertIn("Administrator access denied.", self.window.checkpoint_notice.text())
        self.assertTrue(self.window.checkpoint_storage.isHidden())
        broken = inventory()
        broken["checkpoints"][0]["token"] = TOKEN
        self.load(broken)
        self.assertIn("unreadable checkpoint list", self.window.checkpoint_notice.text())
        self.assertEqual(self.window.checkpoint_list.count(), 0)
        self.load(dict(root_free=0, boot_free=0, checkpoints=[]))
        self.assertIn("No recovery checkpoints found.", self.window.checkpoint_notice.text())
        self.assertIn("System partition · 0 B", self.window.checkpoint_storage.text())
