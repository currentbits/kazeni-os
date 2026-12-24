"""Test system settings without changing host hardware or boot configuration."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

try:
    from desktop import system_ui
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    system_ui = None


@unittest.skipIf(system_ui is None, "Install PySide6 to run the settings tests")
class SettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = system_ui.QApplication.instance() or system_ui.QApplication([])

    def test_only_installed_sessions_have_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertFalse(system_ui.installed_session(root))
            marker = root / "etc/kazeni-installed"
            marker.parent.mkdir()
            marker.touch()
            self.assertTrue(system_ui.installed_session(root))
            for path in ("dev/kazeni-task", "dev/virtio-ports/org.kazeni.agent", "run/archiso"):
                marker = root / path
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.touch()
                self.assertFalse(system_ui.installed_session(root))
                marker.unlink()

    def test_nmcli_escaped_networks_keep_bssid_as_argument(self):
        self.assertEqual(list(system_ui.networks(
            r"*:Cafe\:West\\2:44\:55\:66\:AA\:BB\:CC:87" "\n"
            r":hidden:--bogus:42"
        )), [("Cafe:West\\2 · 87% · Connected", "44:55:66:AA:BB:CC")])

    def test_display_request_accepts_hyprland_modes_and_rejects_lua_fragments(self):
        command = system_ui.monitor_command("DP-1", "1920x1080@59.94Hz", "-1920x0", 1.25)
        self.assertIn('mode = "1920x1080@59.94"', command[2])
        self.assertIn('position = "-1920x0"', command[2])
        with self.assertRaises(ValueError):
            system_ui.monitor_command('DP-1";', "1920x1080@60", "0x0", 1)

    def test_appearance_changes_only_the_requested_preference(self):
        with patch.object(system_ui.Settings, "query") as query:
            window = system_ui.Settings()
            self.addCleanup(window.close)
            window.nav.setCurrentRow(4)
            self.assertEqual(query.call_args.args[0][-1], "desktopPreferences")
            choices = {"theme": "Orbit", "wallpaper": "Wind", "showKitsu": False, "reduceMotion": True}
            query.call_args.args[1](True, json.dumps(choices))
            self.assertEqual(window.theme.currentText(), "Orbit")
            self.assertEqual(window.wallpaper.currentData(), "Wind")
            self.assertFalse(window.show_kitsu.isChecked())
            window.reduce_motion.click()
            self.assertEqual(query.call_args.args[0][-3:],
                             ["setDesktopPreference", "reduceMotion", "false"])

    def test_wallpaper_tiles_follow_the_theme_and_set_only_wallpaper(self):
        assets = Path(__file__).resolve().parents[1] / "design" / "assets"
        with patch.object(system_ui, "ASSETS", assets), patch.object(system_ui.Settings, "query") as query:
            window = system_ui.Settings()
            self.addCleanup(window.close)
            window.nav.setCurrentRow(4)
            choices = {"theme": "Orbit", "wallpaper": "Theme", "showKitsu": True, "reduceMotion": False}
            query.call_args.args[1](True, json.dumps(choices))
            self.assertEqual(list(window.previews), list(system_ui.THEMES))
            self.assertTrue(window.previews["Orbit"].isChecked())
            window.previews["Wind"].click()
            self.assertEqual(query.call_args.args[0][-3:], ["setDesktopPreference", "wallpaper", "Wind"])

    def test_shell_query_uses_utf8_even_with_plain_c_parent_locale(self):
        from PySide6.QtCore import QEventLoop, QTimer
        loop = QEventLoop()
        answers = []
        with patch.object(system_ui.Settings, "query"):
            window = system_ui.Settings()
            self.addCleanup(window.close)
            self.app.processEvents()

        def finish(ok, text):
            answers.append((ok, text))
            loop.quit()

        with patch.dict(os.environ, {"LC_ALL": "C"}):
            window.query(["/usr/bin/locale", "charmap"], finish)
            QTimer.singleShot(5000, loop, loop.quit)
            loop.exec()
        self.assertEqual(answers, [(True, "UTF-8")])

    def test_hardware_diagnostics_start_automatically(self):
        with patch.object(system_ui.Settings, "query") as query:
            window = system_ui.Settings()
            self.addCleanup(window.close)
            self.app.processEvents()
            self.assertEqual(query.call_args.args[0], [system_ui.HARDWARE, "--diagnostics"])
            query.call_args.args[1](True, json.dumps([
                {"name": "Graphics", "status": "Software", "detail": "Software rendering is enabled."},
            ]))
            self.assertEqual(window.hardware_results.count(), 1)
            self.assertEqual(window.hardware_status.text(), "Check complete.")

    def test_hardware_qualification_previews_and_exports_the_collected_report(self):
        report = {"schema_version": 1, "virtualization": {"status": "detected", "technology": "kvm"}}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "qualification.json"

            def review(dialog):
                preview = dialog.findChild(system_ui.QPlainTextEdit)
                self.assertTrue(preview.isReadOnly())
                self.assertEqual(json.loads(preview.toPlainText()), report)
                save = next(button for button in dialog.findChildren(system_ui.QPushButton)
                            if button.text() == "Save JSON…")
                save.click()

            with (patch.object(system_ui.Settings, "query") as query,
                  patch.object(system_ui.QDialog, "exec", review),
                  patch.object(system_ui.QFileDialog, "getSaveFileName", return_value=(str(path), ""))):
                window = system_ui.Settings()
                self.addCleanup(window.close)
                self.app.processEvents()
                window.qualification_button.click()
                self.assertFalse(window.qualification_button.isEnabled())
                self.assertEqual(query.call_args.args[0], [system_ui.HARDWARE, "--qualification"])
                query.call_args.args[1](True, json.dumps(report))
                self.assertTrue(window.qualification_button.isEnabled())
                self.assertEqual(json.loads(path.read_text()), report)

    def test_recovery_controls_are_guarded(self):
        with patch.object(system_ui.Settings, "query") as query:
            window = system_ui.Settings()
            self.addCleanup(window.close)
            window.nav.setCurrentRow(window.nav.count() - 1)
            self.assertFalse(window.recovery_buttons["Install updates"].isEnabled())
            query.call_args.args[1](True, "btrfs /kazeni-recovery-example")
            self.assertFalse(window.recovery_buttons["Create checkpoint"].isEnabled())
            self.assertTrue(window.recovery_buttons["Restart into boot menu"].isEnabled())
            query.call_args.args[1](True, "btrfs /@")
            self.assertTrue(window.recovery_buttons["Install updates"].isEnabled())

        with (patch.object(window, "detached") as detached,
              patch.object(system_ui, "installed_session", return_value=True),
              patch.object(system_ui.QMessageBox, "question") as question):
            question.return_value = system_ui.QMessageBox.StandardButton.Cancel
            window.recovery_buttons["Create checkpoint"].click()
            detached.assert_not_called()
            question.return_value = system_ui.QMessageBox.StandardButton.Yes
            window.recovery_buttons["Create checkpoint"].click()
            detached.assert_called_once_with(
                "/usr/bin/foot", "--hold", "--", "/usr/bin/sudo",
                "/usr/local/bin/kazeni-update", "--checkpoint-only",
            )
