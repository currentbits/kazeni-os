"""Exercise the Settings recovery flow without running privileged commands."""

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

from tests.qt_cleanup import close_window

try:
    from desktop import system_ui
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    system_ui = None


@unittest.skipIf(system_ui is None, "Install PySide6 to run the settings tests")
class RecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = system_ui.QApplication.instance() or system_ui.QApplication([])
        home = cls.enterClassContext(tempfile.TemporaryDirectory())
        cls.enterClassContext(patch.dict(os.environ, {"XDG_CONFIG_HOME": home, "XDG_DATA_HOME": home,
                                                     "XDG_DATA_DIRS": home}))

    def setUp(self):
        query = patch.object(system_ui.Settings, "query")
        installed = patch.object(system_ui, "installed_session", return_value=True)
        self.passive = query.start()
        self.admin = self.enterContext(patch.object(system_ui, "admin_action"))
        self.addCleanup(query.stop)
        installed.start()
        self.addCleanup(installed.stop)
        self.window = system_ui.Settings()
        self.addCleanup(close_window, self.window)
        self.window.nav.setCurrentRow(self.window.page_index("Updates & recovery"))
        self.point = "kazeni-recovery-20261231T164500Z-abcdef01"

    def status(self, **overrides):
        values = dict(booted=self.point, restore=self.point, undo=None, message="Checkpoint is ready.",
                      root_free=4 * 1024**3, boot_free=640 * 1024**2)
        return json.dumps(dict(values, **overrides))

    def check(self):
        self.window.recovery_check.click()
        parent, command, _, _, receive = self.admin.call_args.args
        self.assertIs(parent, self.window)
        self.assertEqual(self.admin.call_args.kwargs["timeout"], 120000)
        self.assertEqual(command, [system_ui.RECOVERY, "status"])
        return receive

    def choose(self, action, accept, while_open=None, effect=None):
        def answer(dialog):
            cancel = dialog.button(system_ui.QMessageBox.StandardButton.Cancel)
            self.assertEqual(dialog.defaultButton(), cancel)
            self.assertIn("/home", dialog.informativeText())
            self.assertIn("/var", dialog.informativeText())
            if effect:
                self.assertIn(effect, dialog.text())
            if while_open:
                while_open()
            button = next(button for button in dialog.buttons() if button.text() == action)
            (button if accept else cancel).click()

        with patch.object(system_ui.QMessageBox, "exec", answer):
            button = next(button for button in self.window.recovery_choices.values() if button.text() == action)
            button.click()

    def test_explicit_status_check_and_restore(self):
        self.admin.assert_not_called()
        passive = self.passive.call_args.args[1]
        receive = self.check()
        self.assertFalse(self.window.recovery_check.isEnabled())
        receive(True, self.status())
        passive(True, "btrfs /@")
        self.assertIn("31 December 2026 at 16:45 UTC", self.window.system_state.text())
        self.assertIn("4.0 GiB", self.window.recovery_storage.text())
        self.assertIn("640.0 MiB", self.window.recovery_storage.text())
        self.assertTrue(self.window.recovery_choices["undo"].isHidden())

        action = "Make this system permanent"
        self.admin.reset_mock()
        self.choose(action, accept=False)
        self.admin.assert_not_called()
        self.choose(action, accept=True)
        _, command, title, prompt, finish = self.admin.call_args.args
        self.assertEqual((title, prompt), (action, action))
        self.assertEqual(command, [system_ui.RECOVERY, "restore", self.point])
        self.assertIsNone(self.admin.call_args.kwargs["timeout"])
        self.assertFalse(self.window.recovery_buttons["Restart into boot menu"].isEnabled())
        finish(True, "The checkpoint was restored.")
        self.assertIn("The checkpoint was restored.", self.window.recovery_notice.text())
        self.assertIn("Restart into boot menu", self.window.recovery_notice.text())
        self.assertTrue(self.window.recovery_buttons["Restart into boot menu"].isEnabled())
        self.assertFalse(self.window.recovery_check.isEnabled())

    def test_undo_revalidates_saved_target_and_failure_requires_an_explicit_check(self):
        passive = self.passive.call_args.args[1]
        passive(True, "btrfs /@kazeni-restored-" + "0" * 32)
        self.assertIn("main Kazeni system", self.window.system_state.text())
        self.check()(True, self.status(booted="@", restore=None, undo="saved-previous"))
        self.assertTrue(self.window.recovery_choices["restore"].isHidden())
        self.choose("Undo restore", accept=True)
        _, command, _, _, finish = self.admin.call_args.args
        self.assertEqual(command, [system_ui.RECOVERY, "undo", "saved-previous"])
        self.admin.reset_mock()
        finish(False, "The saved system has changed.")
        self.admin.assert_not_called()
        self.assertIn("The saved system has changed.", self.window.recovery_notice.text())
        self.assertTrue(self.window.recovery_choices["undo"].isHidden())
        self.check()(True, self.status(booted="@", restore=None, message="Previous system needs update repair."))
        self.assertIn("Previous system needs update repair.", self.window.recovery_notice.text())
        self.assertTrue(self.window.recovery_choices["undo"].isHidden())

    def test_successful_undo_requires_restart_before_installing_updates(self):
        self.check()(True, self.status(booted="@", restore=None, undo="saved-previous"))
        self.choose("Undo restore", accept=True)
        finish = self.admin.call_args.args[-1]
        self.assertFalse(self.window.recovery_buttons["Install updates"].isEnabled())
        finish(True, "Undo complete.")
        self.assertIn("Undo complete.", self.window.recovery_notice.text())
        self.assertFalse(self.window.recovery_buttons["Install updates"].isEnabled())
        self.assertTrue(self.window.recovery_buttons["Restart into boot menu"].isEnabled())

    def test_interrupted_restore_can_resume_from_main_using_target_checkpoint(self):
        self.check()(True, self.status(booted="@", pending="restore",
                                      message="Finish the interrupted restore before changing packages."))
        self.assertFalse(self.window.recovery_buttons["Install updates"].isEnabled())
        self.choose("Finish interrupted restore", accept=True, effect="31 December 2026 at 16:45 UTC")
        _, command, _, _, finish = self.admin.call_args.args
        self.assertEqual(command, [system_ui.RECOVERY, "restore", self.point])
        finish(True, "Restore complete.")

    def test_interrupted_undo_can_resume_from_checkpoint(self):
        self.check()(True, self.status(restore=None, undo="saved-previous", pending="undo",
                                      message="Finish the interrupted undo before changing packages."))
        self.choose("Finish interrupted undo", accept=True, effect="31 December 2026 at 16:45 UTC")
        _, command, _, _, finish = self.admin.call_args.args
        self.assertEqual(command, [system_ui.RECOVERY, "undo", "saved-previous"])
        finish(True, "Undo complete.")

    def test_interrupted_undo_is_distinct_from_new_undo_on_main(self):
        self.check()(True, self.status(booted="@", restore=None, undo="saved-previous", pending="undo",
                                      message="Resume the previous operation."))
        self.choose("Finish interrupted undo", accept=False, effect="Finish the interrupted undo.")

    def test_reopening_settings_before_restart_keeps_updates_disabled(self):
        self.check()(True, self.status(booted="@", restore=None, restart=True, message="Restart now."))
        self.assertFalse(self.window.recovery_buttons["Install updates"].isEnabled())
        self.assertFalse(self.window.recovery_check.isEnabled())
        self.assertTrue(self.window.recovery_buttons["Restart into boot menu"].isEnabled())

    def test_old_response_and_stale_confirmation_cannot_reenable_restore(self):
        first = self.check()
        first(True, self.status())
        second = self.check()
        first(True, self.status())
        self.assertTrue(self.window.recovery_choices["restore"].isHidden())
        second(True, self.status())
        self.admin.reset_mock()
        self.choose("Make this system permanent", accept=True, while_open=self.check)
        self.admin.assert_called_once()
        self.admin.call_args.args[-1](False, "Request dismissed")
        self.assertIn("Request dismissed", self.window.recovery_notice.text())
        self.assertTrue(self.window.recovery_check.isEnabled())

    def test_dismissing_password_dialog_restores_controls_and_never_asks_twice(self):
        self.check()(False, "")
        self.assertIn("cancelled", self.window.recovery_notice.text())
        self.check()(True, self.status())
        self.admin.reset_mock()
        self.choose("Make this system permanent", accept=True)
        self.admin.call_args.args[-1](False, "")
        self.admin.assert_called_once()
        self.assertFalse(self.window.recovery_operation)
        self.assertTrue(self.window.recovery_check.isEnabled())
        self.assertTrue(self.window.recovery_choices["restore"].isHidden())
        self.assertIn("No changes", self.window.recovery_notice.text())

    def test_password_prompt_returns_helper_json_without_a_policy_agent(self):
        from PySide6.QtCore import QEventLoop, QTimer
        from firewall_settings import admin_action

        loop = QEventLoop()
        results = []
        original = system_ui.QProcess.start

        def start(process, executable, args):
            self.assertEqual(executable, "/usr/bin/sudo")
            self.assertEqual(args, ["-k", "-S", "-p", "kazeni-admin-password:", "--",
                                    "/usr/local/bin/kazeni-recovery", "status"])
            # Stand in for sudo and the helper. No real account or privileged operation is involved.
            return original(process, sys.executable, ["-I", "-c", (
                "import sys\n"
                "print('kazeni-admin-password:', file=sys.stderr, flush=True)\n"
                "assert sys.stdin.read() == 'example\\n'\n"
                "print('{\"booted\": \"@\"}')\n"
            )])

        def finished(ok, result):
            results.append((ok, result))
            loop.quit()

        with (patch.object(system_ui.QInputDialog, "getText", return_value=("example", True)),
              patch.object(system_ui.QProcess, "start", start)):
            admin_action(self.window, [system_ui.RECOVERY, "status"], "Check", "Check status", finished)
            QTimer.singleShot(10000, loop, loop.quit)
            loop.exec()
        self.assertEqual(results, [(True, '{"booted": "@"}')])

    def test_invalid_status_clears_actions_and_capacity(self):
        self.check()(True, self.status())
        self.check()(True, self.status(boot_free=-1))
        self.assertTrue(self.window.recovery_choices["restore"].isHidden())
        self.assertTrue(self.window.recovery_storage.isHidden())
        self.assertIn("unreadable recovery status", self.window.recovery_notice.text())
