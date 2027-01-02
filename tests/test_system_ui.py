"""Test system settings without changing host hardware or boot configuration."""

import json
import os
from pathlib import Path
import re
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
class SettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = system_ui.QApplication.instance() or system_ui.QApplication([])
        # The window reads and writes the user's settings: never those of the person who runs the tests.
        cls.home = tempfile.TemporaryDirectory()
        cls.environ = patch.dict(os.environ, {"XDG_CONFIG_HOME": cls.home.name, "XDG_DATA_HOME": cls.home.name,
                                              "XDG_DATA_DIRS": cls.home.name})
        cls.environ.start()

    @classmethod
    def tearDownClass(cls):
        cls.environ.stop()
        cls.home.cleanup()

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
            self.addCleanup(close_window, window)
            window.nav.setCurrentRow(window.page_index("Appearance"))
            self.assertEqual(query.call_args.args[0][-1], "desktopPreferences")
            choices = {"theme": "Orbit", "wallpaper": "Wind", "showKitsu": False, "reduceMotion": True}
            query.call_args.args[1](True, json.dumps(choices))
            self.assertEqual(window.theme.currentText(), "Orbit")
            self.assertEqual(window.wallpaper.currentData(), "Wind")
            self.assertFalse(window.show_kitsu.isChecked())
            window.reduce_motion.click()
            self.assertEqual(query.call_args.args[0][-3:],
                             ["setDesktopPreference", "reduceMotion", "false"])

    def test_clipboard_switches_wait_for_a_shell_that_supports_them(self):
        with patch.object(system_ui.Settings, "query") as query:
            window = system_ui.Settings()
            self.addCleanup(close_window, window)
            window.nav.setCurrentRow(window.page_index("Appearance"))
            prefs = dict(theme="Orbit", wallpaper="Wind", showKitsu=False, reduceMotion=True)
            query.call_args.args[1](True, json.dumps(prefs))
            self.assertFalse(window.clipboard_images.isEnabled())
            self.assertFalse(window.clear_on_lock.isEnabled())
            window.refresh_appearance()
            query.call_args.args[1](True, json.dumps(dict(prefs, clipboardImages=False, clearOnLock=True)))
            self.assertTrue(window.clear_on_lock.isChecked())
            window.clipboard_images.click()
            self.assertEqual(query.call_args.args[0][-3:], ["setDesktopPreference", "clipboardImages", "true"])

    def test_late_brightness_response_cannot_target_another_monitor(self):
        with patch.object(system_ui.Settings, "query") as query:
            window = system_ui.Settings()
            self.addCleanup(close_window, window)
            window.display.blockSignals(True)
            window.display.addItems(["DP-1", "DP-2"])
            window.display.blockSignals(False)
            window.reset_brightness()
            window.brightness_scan.click()
            self.assertEqual(query.call_args.args[0][-1], "DP-1")
            first = query.call_args.args[1]
            window.display.blockSignals(True)
            window.display.setCurrentIndex(1)
            window.display.blockSignals(False)
            window.reset_brightness()
            window.brightness_scan.click()
            query.call_args.args[1](True, json.dumps(dict(percent=70, identity="second")))
            first(True, json.dumps(dict(percent=30, identity="first")))
            self.assertEqual(window.brightness_level.value(), 70)
            window.brightness_level.setValue(45)
            window.brightness_apply.click()
            self.assertEqual(query.call_args.args[0][-3:], ["DP-2", "second", "45"])

    def test_wallpaper_tiles_follow_the_theme_and_set_only_wallpaper(self):
        assets = Path(__file__).resolve().parents[1] / "design" / "assets"
        with patch.object(system_ui, "ASSETS", assets), patch.object(system_ui.Settings, "query") as query:
            window = system_ui.Settings()
            self.addCleanup(close_window, window)
            window.nav.setCurrentRow(window.page_index("Appearance"))
            choices = {"theme": "Orbit", "wallpaper": "Theme", "showKitsu": True, "reduceMotion": False}
            query.call_args.args[1](True, json.dumps(choices))
            self.assertEqual(list(window.previews), list(system_ui.THEMES))
            self.assertTrue(window.previews["Orbit"].isChecked())
            window.previews["Wind"].click()
            self.assertEqual(query.call_args.args[0][-3:], ["setDesktopPreference", "wallpaper", "Wind"])

    def test_destroying_settings_stops_pending_queries_without_a_late_callback(self):
        from PySide6.QtCore import QEvent, QProcess
        with patch.object(system_ui.Settings, "query"):
            window = system_ui.Settings()
            self.app.processEvents()
        answers = []
        window.query(["/usr/bin/sleep", "10"], lambda *args: answers.append(args))
        proc = window.findChildren(QProcess)[-1]
        self.assertTrue(proc.waitForStarted(2000))
        with patch("sys.excepthook") as error:
            window.deleteLater()
            self.app.sendPostedEvents(window, QEvent.Type.DeferredDelete)
            error.assert_not_called()
        self.assertEqual(answers, [])

    def test_shell_query_uses_utf8_even_with_plain_c_parent_locale(self):
        from PySide6.QtCore import QEventLoop, QTimer
        loop = QEventLoop()
        answers = []
        with patch.object(system_ui.Settings, "query"):
            window = system_ui.Settings()
            self.addCleanup(close_window, window)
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
            self.addCleanup(close_window, window)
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
                self.addCleanup(close_window, window)
                self.app.processEvents()
                window.qualification_button.click()
                self.assertFalse(window.qualification_button.isEnabled())
                self.assertEqual(query.call_args.args[0], [system_ui.HARDWARE, "--qualification"])
                query.call_args.args[1](True, json.dumps(report))
                self.assertTrue(window.qualification_button.isEnabled())
                self.assertEqual(json.loads(path.read_text()), report)

    def test_looking_for_an_update_changes_nothing_else(self):
        texts = dict(state="Kazeni 0.60.0 is installed.", problem="", checked="Last checked today.", origin="", machines="")
        with patch.object(system_ui.Settings, "query") as query:
            window = system_ui.Settings()
            self.addCleanup(close_window, window)
            window.nav.setCurrentRow(window.nav.count() - 1)
            self.assertFalse(window.look.isEnabled())
            window.show_kazeni(True, json.dumps(dict(texts=dict(texts, checked=""))))
            self.assertFalse(window.look.isEnabled())  # No source.
            window.show_kazeni(True, json.dumps(dict(texts=texts)))
            self.assertEqual(window.kazeni_texts.text(), "Kazeni 0.60.0 is installed.\n\nLast checked today.")
            query.reset_mock()
            window.look.click()
            self.assertEqual(query.call_args.args[0], [system_ui.UPDATE, "check"])
            self.assertFalse(window.look.isEnabled())
            query.call_args.args[1](False, "The server is away.")
            self.assertTrue(window.look.isEnabled())
            self.assertIn("The check failed", window.feedback.text())
            self.assertEqual(query.call_args.args[0], [system_ui.UPDATE, "status", "--json"])

    def test_agents_page_opens_only_the_chosen_project_picker(self):
        with patch.object(system_ui.Settings, "query"), patch.object(system_ui.Settings, "detached") as open_view:
            window = system_ui.Settings()
            self.addCleanup(close_window, window)
            window.nav.setCurrentRow(window.page_index("Agents"))
            open_view.assert_not_called()
            buttons = window.pages.currentWidget().findChildren(system_ui.QPushButton)
            self.assertEqual(len(buttons), 3)
            for button, command in zip(buttons, ("agents", "connect", "usage")):
                button.click()
                open_view.assert_called_once_with("/usr/local/bin/kazeni-mission", "--open", command)
                open_view.reset_mock()

    def test_the_launcher_and_the_bar_open_a_page(self):
        with patch.object(system_ui.Settings, "query"):
            window = system_ui.Settings()
            self.addCleanup(close_window, window)
        pages = [window.nav.item(row).text() for row in range(window.nav.count())]
        search = (Path(system_ui.__file__).parent / "quickshell/search.js").read_text()
        self.assertEqual(re.findall(r'\{ page: "([^"]+)"', search), pages)
        with (patch.object(system_ui, "QApplication") as app, patch.object(system_ui, "Settings") as settings,
              patch.object(system_ui, "installed_session", return_value=True),
              patch.object(system_ui, "STYLE", ""), patch.dict("os.environ", HYPRLAND_INSTANCE_SIGNATURE="x")):
            app.return_value.exec.return_value = 0
            with patch.object(system_ui.sys, "argv", ["x"]):
                nav = settings.return_value.nav = system_ui.QListWidget()
                nav.addItems(pages)
                nav.setCurrentRow(0)
                self.assertEqual(system_ui.main(), 0)
                self.assertEqual(nav.currentItem().text(), pages[0])
            for words, page in ((["updates"], "Updates & recovery"), (["shortcuts"], "Shortcuts"), (["nothing"], pages[0]),
                                *(([name], name) for name in pages)):
                with self.subTest(words), patch.object(system_ui.sys, "argv", ["x", *words]):
                    nav.setCurrentRow(0)
                    self.assertEqual(system_ui.main(), 0)
                    self.assertEqual(nav.currentItem().text(), page)

    def region_window(self, encrypted="/dev/disk/by-uuid/x", interrupted=False, **state):
        self.state = dict(dict(keyboard="us", timezone="UTC", locale=""), **state)
        for name, value in (("current", lambda: dict(self.state)), ("encrypted_volume", lambda: encrypted),
                            ("interrupted", lambda: interrupted), ("missing", lambda _: "^`"),
                            ("desktop_accepts", lambda _, text: text.isascii())):
            patcher = patch.object(system_ui.region, name, side_effect=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        with patch.object(system_ui.Settings, "query"):
            window = system_ui.Settings()
            self.addCleanup(close_window, window)
            window.nav.setCurrentRow(window.page_index("Keyboard & region"))
        return window

    def test_keyboard_is_tried_at_once_and_undone_without_apply(self):
        window = self.region_window()
        self.assertFalse(window.region_apply.isEnabled())
        # Looking for something that does not exist must not choose anything.
        formats = window.pickers["locale"]
        for text in ("no such place", "afar", ""):
            formats.search.setText(text)
        formats.commit()
        self.assertEqual((formats.value(), formats.committed), ("", ""))
        with patch.object(system_ui, "switch_layout", return_value="") as switch:
            window.pickers["keyboard"].search.setText("french azerty")
            window.pickers["keyboard"].commit()
            switch.assert_called_once_with("fr:azerty", "")
            self.assertTrue(window.region_apply.isEnabled())
            with patch.object(window, "query"):
                window.nav.setCurrentRow(0)
            switch.assert_called_with("us", "")

    def test_new_keyboard_needs_the_disk_passphrase_on_standard_input(self):
        window = self.region_window()
        with patch.object(system_ui, "switch_layout", return_value=""), \
                patch.object(system_ui, "QProcess") as process:
            window.pickers["keyboard"].select("de")
            window.pickers["keyboard"].committed = "de"
            window.describe_region()
            self.assertFalse(window.disk_key.isHidden())
            window.region_apply.click()
            window.disk_key.setText("a secret disk key")
            window.region_apply.click()
            process.assert_not_called()
            window.account_key.setText("a secret account key")
            window.region_apply.click()
            started = process.return_value
            command = started.start.call_args.args
            self.assertEqual((command[0], command[1][-2:]), (system_ui.SUDO, [system_ui.REGION, "apply"]))
            self.assertNotIn("secret", str(command))
            started.readAllStandardError.return_value = system_ui.SUDO_PROMPT.encode()
            window.region_prompted()
            started.write.assert_called_once_with(b"a secret account key\n")
            started.readAllStandardOutput.return_value = b"ready\n"
            window.region_ready()
            self.assertEqual(json.loads(started.write.call_args.args[0]),
                             dict(keyboard="de", passphrase="a secret disk key"))
            started.readAllStandardError.return_value = b""
            self.state["keyboard"] = "de"
            window.region_applied(True)
        self.assertEqual((window.region["keyboard"], window.region_status.text()), ("de", "Saved."))
        self.assertFalse(window.disk_key.text() + window.account_key.text())

    def test_time_zone_alone_needs_no_disk_passphrase(self):
        window = self.region_window()
        window.pickers["timezone"].search.setText("tokyo")
        window.pickers["timezone"].commit()
        self.assertTrue(window.disk_key.isHidden())
        with patch.object(system_ui, "QProcess") as process:
            started = process.return_value
            for errors, message in (((b"first\nNot allowed\n",), "Not allowed Not changed: time zone."),
                                    ((b"finch is not in the sudoers file.\n",),
                                     "finch is not in the sudoers file. Nothing was changed."),
                                    ((b"The account is locked due to 3 failed logins.\n(10 minutes left to unlock)\n"
                                      + system_ui.SUDO_PROMPT.encode() + b"sudo: 1 incorrect password attempt\n",),
                                     "The account is locked due to 3 failed logins. (10 minutes left to unlock) "
                                     "Nothing was changed."),
                                    ((b"sudo: 1 incorrect password attempt\n",),
                                     "That is not your account password. Nothing was changed. "
                                     "Three mistakes lock your account for ten minutes."),
                                    ((b"Sorry, try again.\n" + system_ui.SUDO_PROMPT.encode(), b""),
                                     "That is not your account password. Nothing was changed. "
                                     "Three mistakes lock your account for ten minutes.")):
                window.account_key.setText("a secret account key")
                started.reset_mock()
                window.region_apply.click()
                started.readAllStandardError.return_value = system_ui.SUDO_PROMPT.encode()
                window.region_prompted()
                started.readAllStandardError.side_effect = errors
                if message.startswith("Not allowed"):
                    started.readAllStandardOutput.return_value = b"ready\n"
                    window.region_ready()
                if len(errors) > 1:
                    # The request must never answer a second password question.
                    window.region_prompted()
                    started.readAllStandardOutput.return_value = b"ready\n"
                    window.region_ready()
                    started.write.assert_called_once_with(b"a secret account key\n")
                    started.closeWriteChannel.assert_called_once_with()
                window.region_applied(False)
                started.readAllStandardError.side_effect = None
                self.assertEqual(window.region_status.text(), message)

    def choose_keyboard(self, window, name, error=""):
        with patch.object(system_ui, "switch_layout", return_value=error):
            window.pickers["keyboard"].search.setText(name)
            window.pickers["keyboard"].commit()

    def test_secrets_never_outlive_the_layout_that_typed_them(self):
        window = self.region_window()
        for name, error in (("french azerty", ""), ("german", "No desktop")):
            for field in (window.attempt, window.disk_key, window.account_key):
                field.setText("typed before")
            self.choose_keyboard(window, name, error)
            self.assertEqual(window.attempt.text() + window.disk_key.text() + window.account_key.text(), "")

    def test_a_password_that_the_layout_cannot_type_is_refused(self):
        window = self.region_window()
        self.choose_keyboard(window, "french azerty")
        window.disk_key.setText("a secret disk key")
        window.account_key.setText("a sécret account key")
        with patch.object(system_ui, "QProcess") as process:
            window.region_apply.click()
            process.assert_not_called()
        self.assertIn("run passwd in Terminal", window.region_status.text())
        self.assertNotIn("é", window.region_status.text())

    def test_recovery_key_warns_before_it_applies(self):
        window = self.region_window()
        self.choose_keyboard(window, "french azerty")
        key = "-".join(["01234"] * 8)
        window.disk_key.setText(key)
        window.account_key.setText("a secret account key")
        with patch.object(system_ui, "QProcess") as process:
            window.region_apply.click()
            process.assert_not_called()
            self.assertIn("cannot check your disk passphrase", window.region_status.text())
            self.assertIn("cannot type ^ `", window.region_status.text())
            # Another layout needs its own warning.
            self.choose_keyboard(window, "german austria")
            window.disk_key.setText(key)
            window.account_key.setText("a secret account key")
            window.region_apply.click()
            process.assert_not_called()
            window.region_apply.click()
            process.return_value.start.assert_called_once()

    def test_values_outside_the_lists_stay_until_another_one_is_chosen(self):
        window = self.region_window(keyboard="de:neo", timezone="US/Eastern", locale="de_DE")
        self.assertEqual(window.region_changes(), {})
        self.assertFalse(window.region_apply.isEnabled())
        for note, value in ((window.keyboard_note, "de:neo"), (window.zone_note, "US/Eastern"),
                            (window.formats_note, "de_DE")):
            self.assertIn(f"In use now: {value}.", note.text())
        window.pickers["timezone"].search.setText("tokyo")
        window.pickers["timezone"].commit()
        self.assertEqual(window.region_changes(), dict(timezone="Asia/Tokyo"))
        self.choose_keyboard(window, "french azerty")
        with patch("setup_region.subprocess.run") as run:
            run.return_value.returncode, run.return_value.stdout = 0, "ok"
            window.undo_keyboard()
        self.assertEqual(run.call_args.args[0], ["/usr/bin/hyprctl", "reload"])
        self.assertEqual(window.session_keyboard, "de:neo")

    def test_a_new_keyboard_keeps_the_caps_lock_choice(self):
        settings = Path(self.home.name) / "kazeni" / "settings.json"
        settings.parent.mkdir(exist_ok=True)
        settings.write_text('{"version": 1, "keyboard": {"caps_lock": "escape"}}')
        self.addCleanup(settings.unlink)
        window = self.region_window()
        commands = []
        with patch("setup_region.subprocess.run") as run:
            run.return_value.returncode, run.return_value.stdout = 0, "ok"
            run.side_effect = lambda command, **_: commands.append(command) or run.return_value
            window.pickers["keyboard"].search.setText("french azerty")
            window.pickers["keyboard"].commit()
            window.pickers["keyboard"].select("ru:phonetic")
            window.try_keyboard("ru:phonetic")
            window.undo_keyboard()
        self.assertEqual([command[-1] for command in commands], [
            'hl.config({ input = { kb_layout = "fr", kb_variant = "azerty", kb_options = "caps:escape" } })',
            'hl.config({ input = { kb_layout = "us,ru", kb_variant = ",phonetic", '
            'kb_options = "grp:alt_shift_toggle,caps:escape" } })',
            'hl.config({ input = { kb_layout = "us", kb_variant = "", kb_options = "caps:escape" } })'])
        # Only options from the list reach the desktop.
        with patch("setup_region.subprocess.run") as run:
            run.return_value.returncode, run.return_value.stdout = 0, "ok"
            system_ui.switch_layout("fr", 'x" } }) os.exit() --')
        self.assertEqual(run.call_args.args[0], system_ui.region.hyprland("fr"))

    def test_a_partly_failed_change_shows_what_changed(self):
        window = self.region_window()
        self.choose_keyboard(window, "french azerty")
        for name, text in (("timezone", "tokyo"), ("locale", "japanese")):
            window.pickers[name].search.setText(text)
            window.pickers[name].commit()
        window.disk_key.setText("a secret disk key")
        window.account_key.setText("a secret account key")
        with patch.object(system_ui, "QProcess") as process:
            window.region_apply.click()
            window.region_started = True
            self.state["timezone"] = "Asia/Tokyo"
            process.return_value.readAllStandardError.return_value = b"The system could not prepare these formats.\n"
            window.region_applied(False)
        self.assertEqual(window.region_status.text(), "The system could not prepare these formats. "
                         "Changed: time zone. Not changed: keyboard, formats.")
        self.assertEqual(sorted(window.region_changes()), ["keyboard", "locale"])
        self.assertTrue(window.region_apply.isEnabled())

    def test_an_interrupted_change_can_be_put_right(self):
        window = self.region_window(interrupted=True)
        self.assertIn("was cut off", window.keyboard_note.text())
        self.assertTrue(window.region_apply.isEnabled() and window.account_key.isEnabled())
        self.assertTrue(window.disk_key.isHidden())
        window.account_key.setText("a secret account key")
        with patch.object(system_ui, "QProcess") as process, \
                patch.object(system_ui, "switch_layout", return_value="") as switch:
            window.region_apply.click()
            self.assertEqual(window.region_secrets[-1], b"{}\n")
            process.return_value.readAllStandardError.return_value = b""
            self.state["keyboard"] = "fr"
            window.region_applied(True)
            switch.assert_called_once_with("fr", "")
        self.assertEqual(window.pickers["keyboard"].committed, "fr")
        self.assertEqual(window.region_status.text(), "The interrupted change is put right.")

    def test_recovery_controls_are_guarded(self):
        with patch.object(system_ui.Settings, "query") as query:
            window = system_ui.Settings()
            self.addCleanup(close_window, window)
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
