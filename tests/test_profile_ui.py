"""Portable appearance controls with a simulated shell and two isolated profiles."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests.qt_cleanup import close_window

try:
    from desktop import system_ui
    import profile_ui as ui
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    system_ui = None


ASSETS = Path(__file__).resolve().parents[1] / "design/assets"
WIND = dict(theme="Wind", wallpaper="Theme", palette=None, showKitsu=True, reduceMotion=False)
ORBIT = dict(theme="Orbit", wallpaper="Porcelain", palette=dict(base="#131526", accent="#ffafcc"),
             showKitsu=False, reduceMotion=True)


@unittest.skipIf(system_ui is None, "Install PySide6 for the appearance controls")
class ProfileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = system_ui.QApplication.instance() or system_ui.QApplication([])

    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(home) / "profile.json"
        self.enterContext(patch.dict(os.environ, dict(HOME=home, XDG_CONFIG_HOME=home, XDG_DATA_HOME=home,
                                                     XDG_STATE_HOME=home)))
        self.query = self.enterContext(patch.object(system_ui.Settings, "query"))
        self.window = system_ui.Settings()
        self.app.processEvents()
        self.addCleanup(close_window, self.window)
        self.window.nav.setCurrentRow(self.window.page_index("Appearance"))
        self.controls = self.window.profiles

    def reply(self, snapshot, **extra):
        self.respond(dict(snapshot, profileVersion=1, **extra))

    def respond(self, data):
        callback = self.query.call_args.args[1]
        self.query.reset_mock()
        callback(True, json.dumps(data))

    def seed_local_settings(self):
        dock = self.controls.stores.dock_path
        dock.parent.mkdir()
        dock.write_text(json.dumps(dict(ui.profile.DOCK_DEFAULTS, pinned=["private-dock-pin"])))
        settings = self.window.user.file
        settings.parent.mkdir(exist_ok=True)
        settings.write_text(json.dumps({"commands": [{"name": "Private command", "keys": "SUPER + G",
                                                       "command": ["/private/program"]}],
                                        "secret": "private-value"}))
        return dock, settings

    def import_file(self, accepted):
        with patch.object(ui.QFileDialog, "getOpenFileName", return_value=(str(self.path), "")), \
                patch.object(ui.ProfileDialog, "exec", return_value=accepted) as review:
            self.controls.load.click()
        return review

    def check_request(self, expected, desired, action):
        self.query.assert_called_once()
        args = self.query.call_args.args[0]
        self.assertEqual(args[:-3], [*system_ui.SHELL, "applyDesktopProfile"])
        self.assertEqual([json.loads(args[-3]), json.loads(args[-2]), args[-1]], [expected, desired, action])
        self.assertFalse(any(b.isEnabled() for b in self.controls.buttons))

    def test_round_trip_restart_and_undo_preserve_later_choices(self):
        self.reply(WIND)
        with patch.object(ui.QFileDialog, "getSaveFileName", return_value=(str(self.path), "")):
            self.controls.save.click()
            self.reply(ORBIT, clipboardImages=True, clearOnLock=False, token="never-export")
        self.assertEqual(json.loads(self.path.read_bytes()), dict(ORBIT, version=1))
        self.window.refresh_appearance()
        self.reply(WIND, clipboardImages=False, clearOnLock=True)
        self.import_file(False).assert_called_once()
        self.query.assert_not_called()
        self.import_file(True).assert_called_once()
        self.check_request(WIND, ORBIT, "import")
        history = dict(before=WIND, applied=ORBIT)
        self.reply(ORBIT, profileUndo=history)
        self.assertTrue(self.controls.undo.isEnabled())
        self.assertIn("applied", self.window.feedback.text())
        self.import_file(True).assert_not_called()
        self.query.assert_not_called()
        self.window.refresh_appearance()
        later = dict(ORBIT, wallpaper="Orbit")
        self.reply(later, profileUndo=history)
        with patch.object(ui.ProfileDialog, "exec", return_value=True):
            self.controls.undo.click()
        restored = dict(WIND, wallpaper="Orbit")
        self.check_request(dict(current=later, undo=history), restored, "undo")
        self.reply(restored, profileUndo=None)
        self.assertFalse(self.controls.undo.isEnabled())
        self.assertEqual(self.window.wallpaper.currentData(), "Orbit")

    def test_export_preserves_unrelated_files(self):
        self.reply(ORBIT)
        self.path.write_text('{"clipboardImages":true}')
        with patch.object(ui.QFileDialog, "getSaveFileName", return_value=(str(self.path), "")):
            self.controls.save.click()
            self.reply(ORBIT)
        self.assertEqual(self.path.read_text(), '{"clipboardImages":true}')
        self.assertIn("Choose a new file", self.window.feedback.text())

    def test_incompatible_import_never_reaches_shell(self):
        self.reply(WIND)
        self.path.write_text(json.dumps(dict(ORBIT, version=1, command="not-allowed")))
        self.import_file(True).assert_not_called()
        self.query.assert_not_called()
        self.assertIn("incompatible", self.window.feedback.text())
        self.assertTrue(self.controls.load.isEnabled())

    def test_old_shell_keeps_stock_controls(self):
        self.query.call_args.args[1](True, json.dumps(WIND))
        self.assertFalse(any(b.isEnabled() for b in self.controls.buttons))
        self.assertTrue(self.window.theme.isEnabled())
        self.assertTrue(self.window.appearance_reset.isEnabled())

    def test_failed_or_stale_commit_reads_back_without_retry(self):
        self.reply(WIND)
        ui.profile.write_profile(self.path, ORBIT)
        self.import_file(True)
        self.check_request(WIND, ORBIT, "import")
        self.query.call_args.args[1](True, "")
        self.assertEqual(self.query.call_count, 2)
        self.assertEqual(self.query.call_args.args[0], [*system_ui.SHELL, "desktopPreferences"])
        self.reply(dict(WIND, showKitsu=False))
        self.assertFalse(self.window.show_kitsu.isChecked())
        self.assertIn("Could not confirm", self.window.feedback.text())
        self.assertTrue(self.controls.edit.isEnabled())

    def test_import_only_reports_success_for_the_reviewed_settings(self):
        self.reply(WIND)
        ui.profile.write_profile(self.path, ORBIT)
        self.import_file(True)
        self.check_request(WIND, ORBIT, "import")
        self.reply(dict(ORBIT, wallpaper="Wind"))
        self.assertIn("different settings", self.window.feedback.text())
        self.assertEqual(self.window.wallpaper.currentData(), "Wind")
        self.assertFalse(self.controls.undo.isEnabled())

    def test_editor_only_previews_valid_colours_until_accepted(self):
        self.reply(ORBIT)
        dialog = ui.ProfileDialog(self.window, ASSETS, ORBIT, ORBIT, "edit")
        dialog.show()
        self.app.processEvents()
        self.assertFalse(dialog.apply.isEnabled())
        dialog.fields["base"].setText("#ffffff")
        self.assertFalse(dialog.apply.isEnabled())
        dialog.fields["base"].setText("#111234")
        dialog.fields["accent"].setText("#111234")
        self.assertFalse(dialog.apply.isEnabled())
        dialog.fields["accent"].setText("#AABBFF")
        self.assertTrue(dialog.apply.isEnabled())
        self.assertEqual(dialog.desired["palette"], dict(base="#111234", accent="#aabbff"))
        self.assertEqual(dialog.sample.palette_values["accent"], "#aabbff")
        dialog.reset()
        self.assertIsNone(dialog.desired["palette"])
        dialog.reject()
        self.assertEqual(ORBIT["palette"]["accent"], "#ffafcc")
        self.query.assert_not_called()

    def test_extended_review_defaults_to_skipping_shortcuts_and_undo_keeps_later_edits(self):
        dock, settings = self.seed_local_settings()
        settings_before = settings.read_bytes()
        wind = dict(WIND, bar=["clock", "queue"])
        orbit = dict(ORBIT, bar=["load"])
        self.reply(wind)
        ui.profile.write_profile(self.path, orbit, dock=dict(ui.profile.DOCK_DEFAULTS, position="Left", size=54),
                                 shortcuts={"overview": "SUPER + O"})

        def decline_shortcuts(dialog):
            self.assertFalse(dialog.shortcut_opt.isChecked())
            self.assertTrue(dialog.shortcut_opt.isEnabled())
            self.assertTrue(dialog.apply.isEnabled())
            self.assertEqual(json.loads(dock.read_bytes())["position"], "Bottom")
            return True

        with patch.object(ui.QFileDialog, "getOpenFileName", return_value=(str(self.path), "")), \
                patch.object(ui.ProfileDialog, "exec", new=decline_shortcuts):
            self.controls.load.click()
            self.assertEqual(self.query.call_args.args[0], [ui.HYPRCTL, "-j", "binds"])
            self.respond([])
        self.check_request(wind, orbit, "import")
        history = dict(before=wind, applied=orbit)
        self.reply(orbit, profileUndo=history)
        self.assertIn("applied", self.window.feedback.text())
        self.assertEqual(json.loads(dock.read_bytes())["position"], "Left")
        self.assertEqual(settings.read_bytes(), settings_before)
        self.assertTrue(self.controls.undo.isEnabled())

        dock.write_text(json.dumps(dict(json.loads(dock.read_bytes()), size=36, pinned=["new-private-pin"])))
        later = dict(orbit, bar=[])
        self.window.refresh_appearance()
        self.reply(later, profileUndo=history)
        with patch.object(ui.ProfileDialog, "exec", return_value=True):
            self.controls.undo.click()
        restored = dict(wind, bar=[])
        self.check_request(dict(current=later, undo=history), restored, "undo")
        self.reply(restored, profileUndo=None)
        self.assertEqual(json.loads(dock.read_bytes()),
                         dict(ui.profile.DOCK_DEFAULTS, size=36, pinned=["new-private-pin"]))
        self.assertFalse(self.controls.undo.isEnabled())

    def test_opt_in_shows_conflicts_and_applies_only_available_builtin_shortcuts(self):
        _, settings = self.seed_local_settings()
        wind = dict(WIND, bar=["clock"])
        self.reply(wind)
        ui.profile.write_profile(self.path, wind, shortcuts={"overview": "SUPER + O", "files": "SUPER + G",
                                                             "kitsu": "SUPER + ALT + C"})
        binds = [{"modmask": 72, "key": "C", "description": "Alice's private binding"}]

        def opt_in(dialog):
            labels = [label.text() for label in dialog.findChildren(ui.QLabel)]
            self.assertIn("Skipped · Super+G is in use", labels)
            self.assertIn("Skipped · Super+Alt+C is in use", labels)
            self.assertNotIn("Alice's private binding", " ".join(labels))
            self.assertFalse(dialog.apply.isEnabled())
            dialog.shortcut_opt.setChecked(True)
            self.assertTrue(dialog.apply.isEnabled())
            return True

        with patch.object(ui.QFileDialog, "getOpenFileName", return_value=(str(self.path), "")), \
                patch.object(ui.ProfileDialog, "exec", new=opt_in):
            self.controls.load.click()
            self.respond(binds)
        self.assertEqual(self.query.call_args.args[0], [ui.HYPRCTL, "-j", "binds"])
        self.respond(binds)
        data = json.loads(settings.read_text())
        self.assertEqual(data["shortcuts"], {"overview": "SUPER + O"})
        self.assertEqual(data["commands"][0]["command"], ["/private/program"])
        self.assertEqual(data["secret"], "private-value")
        self.assertTrue(self.controls.undo.isEnabled())
        self.query.assert_not_called()

        with patch.object(ui.ProfileDialog, "exec", return_value=True):
            self.controls.undo.click()
            self.respond(binds)
        self.respond(binds)
        self.assertNotIn("shortcuts", json.loads(settings.read_text()))
        self.assertFalse(self.controls.undo.isEnabled())

    def test_unconfirmed_extended_import_is_recovered_from_the_next_committed_snapshot(self):
        dock, _ = self.seed_local_settings()
        wind = dict(WIND, bar=["clock"])
        orbit = dict(ORBIT, bar=[])
        self.reply(wind)
        ui.profile.write_profile(self.path, orbit, dock=dict(ui.profile.DOCK_DEFAULTS, position="Right"))
        self.import_file(True).assert_called_once()
        self.check_request(wind, orbit, "import")
        self.assertEqual(json.loads(dock.read_bytes())["position"], "Right")
        self.query.call_args.args[1](True, "")
        self.assertEqual(self.query.call_args.args[0], [*system_ui.SHELL, "desktopPreferences"])
        self.reply(wind)
        self.assertEqual(json.loads(dock.read_bytes())["position"], "Bottom")
        self.assertIn("rolled back", self.window.feedback.text())
        self.assertFalse(self.controls.undo.isEnabled())

    def test_extended_export_requires_shortcut_opt_in_and_keeps_private_sources_local(self):
        _, _ = self.seed_local_settings()
        self.window.user.set("shortcuts", "overview", "SUPER + O")
        wind = dict(WIND, bar=["clock"])
        self.reply(wind)
        for selected in (False, True):
            with self.subTest(selected=selected), \
                    patch.object(self.controls, "export_shortcuts", return_value=selected), \
                    patch.object(ui.QFileDialog, "getSaveFileName", return_value=(str(self.path), "")):
                self.controls.save.click()
                self.reply(wind, clipboardImages=True)
                raw = self.path.read_text()
                data = json.loads(raw)
                self.assertEqual(data["version"], 2)
                self.assertEqual(data["dock"], ui.profile.DOCK_DEFAULTS)
                self.assertEqual(data.get("shortcuts"), {"overview": "SUPER + O"} if selected else None)
                self.assertNotIn("private", raw)
                self.assertNotIn("clipboard", raw)
