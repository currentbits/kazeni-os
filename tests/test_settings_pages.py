"""Test the pages of System settings that keep the user's choices."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from tests.qt_cleanup import close_window

try:
    from desktop import setup_ui, system_ui
    from desktop import settings_pages as pages
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtQml import QJSEngine
    from PySide6.QtWidgets import QMessageBox
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    system_ui = None

ROOT = Path(__file__).resolve().parents[1]
YES, CANCEL = (QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Cancel) if system_ui else (None, None)


def hyprland_binds(data=None):
    """What `hyprctl -j binds` answers for a settings file, a family and one binding of the user's own."""
    import user_settings
    bits = {"SUPER": 64, "CTRL": 4, "ALT": 8, "SHIFT": 1}
    values = user_settings.effective(user_settings.check(data or {})[0])
    resolved = user_settings.resolved(values)
    binds = []
    for name, _, description in user_settings.catalog():
        if resolved[name]:
            *mods, key = resolved[name].split(" + ")
            binds.append({"description": description, "modmask": sum(bits[m] for m in mods), "key": key, "keycode": 0})
    for entry in values["commands"]:
        *mods, key = entry["keys"].split(" + ")
        binds.append({"description": "Your shortcuts: " + entry["name"], "modmask": sum(bits[m] for m in mods),
                      "key": key, "keycode": 0})
    for code in range(10, 19):
        binds.append({"description": "Workspaces: Go to a workspace", "modmask": 64, "key": "", "keycode": code})
    binds.append({"description": "", "modmask": 64, "key": "b", "keycode": 0})
    binds.append({"description": "", "modmask": 64, "key": "F24", "keycode": 0, "submap": "kazeni-record"})
    return binds


@unittest.skipIf(system_ui is None, "Install PySide6 to run the settings tests")
class PageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = system_ui.QApplication.instance() or system_ui.QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        environ = patch.dict(os.environ, {"HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home / "config"),
                                          "XDG_DATA_HOME": str(self.home / "data"), "XDG_DATA_DIRS": str(self.home / "none")})
        environ.start()
        self.addCleanup(environ.stop)
        self.file = self.home / "config/kazeni/settings.json"
        self.answers = {"binds": hyprland_binds(), "devices": {"mice": [{"name": "usb-mouse"}]}, "monitors": []}
        self.calls = []

        def query(window, args, callback, timeout=6000):
            self.calls.append(args)
            if args[:2] == ["/usr/bin/hyprctl", "-j"] and args[2] in self.answers:
                callback(True, json.dumps(self.answers[args[2]]))
            elif args[:2] == ["/usr/bin/hyprctl", "eval"]:
                callback(*self.answers.get("eval", (True, "ok")))
        patcher = patch.object(system_ui.Settings, "query", query)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.window = system_ui.Settings()
        self.addCleanup(close_window, self.window)

    def data(self):
        return json.loads(self.file.read_text())

    def open(self, name):
        self.window.nav.setCurrentRow(self.window.page_index(name))

    def item(self, action):
        tree = self.window.shortcut_tree
        for group in range(tree.topLevelItemCount()):
            for child in range(tree.topLevelItem(group).childCount()):
                item = tree.topLevelItem(group).child(child)
                if item.text(0) == action:
                    return item
        raise AssertionError(action)

    def choose(self, action):
        self.window.shortcut_tree.setCurrentItem(self.item(action))

    def test_the_last_pages_stay_where_the_install_test_expects_them(self):
        names = [self.window.nav.item(i).text() for i in range(self.window.nav.count())]
        self.assertEqual(names[-4:], ["Appearance", "Keyboard & region", "Hardware", "Updates & recovery"])
        self.assertEqual(names[3:7], ["Display", "Shortcuts", "Keyboard & pointer", "Startup apps"])

    def test_keys_from_qt(self):
        M = Qt.KeyboardModifier
        self.assertEqual(pages.qt_keys(Qt.Key.Key_E, M.MetaModifier | M.ShiftModifier), "SUPER + SHIFT + E")
        self.assertEqual(pages.qt_keys(Qt.Key.Key_Backtab, M.AltModifier | M.ShiftModifier), "ALT + SHIFT + Tab")
        self.assertEqual(pages.qt_keys(Qt.Key.Key_Print, M.NoModifier), "Print")
        self.assertIsNone(pages.qt_keys(Qt.Key.Key_Super_L, M.MetaModifier))
        # A letter of another alphabet is named by its place, as on a US English keyboard.
        self.assertEqual(pages.qt_keys(0x0423, M.MetaModifier, 26), "SUPER + E")
        self.assertEqual(pages.qt_keys(0x0424, M.MetaModifier | M.ShiftModifier, 38), "SUPER + SHIFT + A")
        with self.assertRaisesRegex(ValueError, "a letter from A to Z"):
            pages.qt_keys(0x0423, M.MetaModifier, 10)
        for key, mods in ((Qt.Key.Key_E, M.NoModifier), (Qt.Key.Key_1, M.MetaModifier), (Qt.Key.Key_F3, M.ControlModifier | M.AltModifier),
                          (Qt.Key.Key_Enter, M.MetaModifier | M.KeypadModifier), (Qt.Key.Key_Left, M.MetaModifier)):
            with self.assertRaises(ValueError):
                pages.qt_keys(key, mods)

    def test_list_matches_super_f1_and_can_be_searched(self):
        self.open("Shortcuts")
        self.assertEqual(self.item("Files").text(1), "Super+E")
        self.assertEqual(self.item("Drop-down terminal").text(1), "Super+T")
        self.assertEqual(self.item("Go to a workspace").text(1), "Super+1 to 9")
        self.assertEqual(self.item("Super+B").parent().text(0), "Your shortcuts")
        self.window.shortcut_search.setText("screen whole")
        self.assertFalse(self.item("Whole screen").isHidden())
        self.assertTrue(self.item("Files").isHidden())
        self.choose("Go to a workspace")
        self.assertIn("number row", self.window.shortcut_detail.text())
        self.assertFalse(self.window.shortcut_change.isEnabled())

    def test_new_keys_work_and_reset(self):
        self.open("Shortcuts")
        self.choose("Files")
        with patch.object(self.window, "record", return_value="SUPER + U"):
            self.window.change_shortcut()
        self.assertEqual(self.data()["shortcuts"], {"files": "SUPER + U"})
        self.assertEqual(self.item("Files").text(1), "Super+U")
        self.choose("Files")
        self.assertIn("Kazeni’s choice is Super+E", self.window.shortcut_detail.text())
        self.window.reset_shortcut()
        self.assertNotIn("shortcuts", self.data())

    def test_keys_in_use_are_named_and_taken_over_only_after_a_yes(self):
        self.open("Shortcuts")
        self.choose("Files")
        with patch.object(self.window, "record", return_value="SUPER + S"), \
                patch.object(QMessageBox, "question", return_value=CANCEL) as asked:
            self.window.change_shortcut()
        self.assertIn("Desktop: Control centre", asked.call_args.args[2])
        self.assertIn("open System settings from the search", asked.call_args.args[2])
        self.assertFalse(self.file.exists())
        with patch.object(self.window, "record", return_value="SUPER + S"), \
                patch.object(QMessageBox, "question", return_value=YES):
            self.window.change_shortcut()
        self.assertEqual(self.data()["shortcuts"], {"files": "SUPER + S", "control-centre": ""})
        self.assertEqual(self.item("Control centre").text(1), "Off")

    def test_the_search_and_the_user_s_own_file_keep_their_keys(self):
        self.open("Shortcuts")
        self.choose("Files")
        for keys, message in (("SUPER + Space", "opens the search"), ("SUPER + B", "cannot be changed here")):
            with patch.object(self.window, "record", return_value=keys):
                self.window.change_shortcut()
            self.assertIn(message, self.window.feedback.text())
        self.assertFalse(self.file.exists())
        self.choose("Search and launch")
        self.assertFalse(self.window.shortcut_off.isEnabled())

    def test_the_old_keys_go_once_the_desktop_has_reloaded(self):
        self.open("Shortcuts")
        self.choose("Files")
        with patch.object(self.window, "record", return_value="SUPER + U"):
            self.window.change_shortcut()
        # Hyprland still has the keys from before: they are not shown as a second row.
        rows = [self.window.shortcut_tree.topLevelItem(g).child(c).text(0)
                for g in range(self.window.shortcut_tree.topLevelItemCount())
                for c in range(self.window.shortcut_tree.topLevelItem(g).childCount())]
        self.assertEqual(rows.count("Files"), 1)
        # The desktop has reloaded.
        for bind in self.answers["binds"]:
            if bind["description"] == "Desktop: Files":
                bind["key"] = "U"
        self.window.refresh_binds(1)
        self.assertFalse(self.window.binds_behind)
        self.assertEqual(self.item("Files").text(1), "Super+U")

    def test_keys_of_the_user_s_own_hyprland_lua_come_first(self):
        self.answers["binds"] += [{"description": "Your shortcuts: Mine", "modmask": 64, "key": "y", "keycode": 0},
                                  {"description": "", "modmask": 64, "key": "q", "keycode": 0}]
        self.open("Shortcuts")
        self.choose("Files")
        for keys, message in (("SUPER + Y", "used by Your shortcuts: Mine in your own hyprland.lua"),
                              ("SUPER + Q", "a shortcut without a description in your own hyprland.lua")):
            with patch.object(self.window, "record", return_value=keys), \
                    patch.object(QMessageBox, "question", return_value=YES) as asked:
                self.window.change_shortcut()
            asked.assert_not_called()
            self.assertIn(message, self.window.feedback.text())
        self.assertFalse(self.file.exists())

    def test_reset_says_what_uses_the_usual_keys(self):
        self.file.parent.mkdir(parents=True)
        data = {"shortcuts": {"files": "SUPER + U", "launcher": "SUPER + O"},
                "commands": [{"name": "Mine", "keys": "SUPER + E", "command": ["a"]},
                             {"name": "Run", "keys": "SUPER + Space", "command": ["b"]}]}
        self.file.write_text(json.dumps(data))
        self.answers["binds"] = hyprland_binds(data)
        self.open("Shortcuts")
        before = self.file.read_text()
        self.choose("Files")
        self.window.reset_shortcut()
        self.assertIn("Super+E, are used by your shortcut Mine", self.window.feedback.text())
        self.choose("Search and launch")
        self.window.reset_shortcut()
        self.assertIn("used by your shortcut Run", self.window.feedback.text())
        with patch.object(QMessageBox, "question", return_value=YES) as asked:
            self.window.reset_all_shortcuts()
        asked.assert_not_called()
        self.assertIn("Super+Space opens the search, and your shortcut Run uses it", self.window.feedback.text())
        self.assertEqual(self.file.read_text(), before)
        # Without the clash with the search, the others get their keys, and the page says which cannot.
        data = {"shortcuts": {"files": "SUPER + U"}, "commands": [{"name": "Mine", "keys": "SUPER + E", "command": ["a"]}]}
        self.file.write_text(json.dumps(data))
        self.answers["binds"] = hyprland_binds(data)
        self.window.user_file_changed()
        with patch.object(QMessageBox, "question", return_value=YES):
            self.window.reset_all_shortcuts()
        self.assertNotIn("shortcuts", self.data())
        self.assertIn("These have none, because your own shortcuts use their keys: Files.", self.window.feedback.text())

    def test_turning_off_the_terminal_warns(self):
        self.open("Shortcuts")
        self.choose("Terminal")
        with patch.object(QMessageBox, "question", return_value=CANCEL) as asked:
            self.window.turn_off_shortcut()
        self.assertIn("open it from the search with Super+Space", asked.call_args.args[2])
        self.assertFalse(self.file.exists())
        with patch.object(QMessageBox, "question", return_value=YES):
            self.window.turn_off_shortcut()
        self.assertEqual(self.data()["shortcuts"], {"terminal": ""})
        with patch.object(QMessageBox, "question", return_value=YES):
            self.window.reset_all_shortcuts()
        self.assertNotIn("shortcuts", self.data())

    def test_own_shortcuts(self):
        apps = self.home / "data/applications"
        apps.mkdir(parents=True)
        (apps / "editor.desktop").write_text("[Desktop Entry]\nType=Application\nName=Editor\nExec=editor\n")
        self.open("Shortcuts")
        self.window.command_name.setText("Edit")
        with patch.object(self.window, "record", return_value="SUPER + G"):
            self.window.add_command()
        self.window.command_kind.setCurrentIndex(1)
        self.window.command_name.setText("Top")
        self.window.command_line.setText("foot -e 'h top'")
        with patch.object(self.window, "record", return_value="CTRL + ALT + T"):
            self.window.add_command()
        self.window.command_name.setText("Broken")
        self.window.command_line.setText("foot 'open")
        self.window.add_command()
        self.assertIn("quote", self.window.feedback.text())
        self.assertEqual(self.data()["commands"], [
            {"name": "Edit", "app": "editor.desktop", "keys": "SUPER + G"},
            {"name": "Top", "command": ["foot", "-e", "h top"], "keys": "CTRL + ALT + T"}])
        self.assertEqual(self.item("Top").text(1), "Ctrl+Alt+T")
        self.choose("Top")
        self.window.remove_command()
        self.assertEqual([c["name"] for c in self.data()["commands"]], ["Edit"])

    def test_own_shortcuts_after_an_entry_that_kazeni_skips(self):
        self.file.parent.mkdir(parents=True)
        bad = {"name": "Bad", "keys": "SUPER + G", "command": "not a list"}
        self.file.write_text(json.dumps({"commands": [
            bad, {"name": "One", "keys": "SUPER + Y", "command": ["one"]},
            {"name": "Two", "keys": "SUPER + U", "command": ["two"]}]}))
        self.open("Shortcuts")
        self.choose("Two")
        with patch.object(self.window, "record", return_value="SUPER + O"):
            self.window.change_shortcut()
        self.assertEqual([(c["name"], c["keys"]) for c in self.data()["commands"]],
                         [("Bad", "SUPER + G"), ("One", "SUPER + Y"), ("Two", "SUPER + O")])
        self.choose("One")
        self.window.remove_command()
        self.assertEqual([c["name"] for c in self.data()["commands"]], ["Bad", "Two"])
        # The shortcut was changed by hand while the page recorded new keys.
        self.choose("Two")
        changed = {"name": "Two", "keys": "SUPER + U", "command": ["two", "more"]}

        def record_while_editing(title):
            self.file.write_text(json.dumps({"commands": [bad, changed]}))
            return "SUPER + P"
        with patch.object(self.window, "record", side_effect=record_while_editing):
            self.window.change_shortcut()
        self.assertIn("no longer in your settings file", self.window.feedback.text())
        self.assertEqual(self.data(), {"commands": [bad, changed]})
        # The shortcut that the page shows was removed by hand meanwhile.
        self.choose("Two")
        self.file.write_text(json.dumps({"commands": [bad]}))
        with patch.object(self.window, "record", return_value="SUPER + P"):
            self.window.change_shortcut()
        self.assertIn("no longer in your settings file", self.window.feedback.text())
        self.assertEqual(self.data(), {"commands": [bad]})

    def test_a_broken_file_is_kept_unless_the_user_chooses(self):
        self.file.parent.mkdir(parents=True)
        self.file.write_text('{"shortcuts": ')
        self.open("Shortcuts")
        self.assertIn("cannot be read", self.window.shortcut_banner.text())
        self.choose("Files")
        with patch.object(self.window, "record", return_value="SUPER + U"), \
                patch.object(QMessageBox, "question", return_value=CANCEL):
            self.window.change_shortcut()
        self.assertEqual(self.file.read_text(), '{"shortcuts": ')
        with patch.object(self.window, "record", return_value="SUPER + U"), \
                patch.object(QMessageBox, "question", return_value=YES):
            self.window.change_shortcut()
        self.assertEqual(self.data()["shortcuts"], {"files": "SUPER + U"})
        [copy] = self.file.parent.glob("settings.json.broken-*")
        # Both what the change did and where the copy is.
        self.assertIn("It works now.", self.window.feedback.text())
        self.assertIn(f"A copy of the old file is in {copy}.", self.window.feedback.text())
        self.assertEqual(copy.read_text(), '{"shortcuts": ')

    def test_a_linked_file(self):
        dotfiles = self.home / "dotfiles"
        dotfiles.mkdir()
        real = dotfiles / "settings.json"
        real.write_text('{"shortcuts": {"lock": "SUPER + ALT + L"}}')
        self.file.parent.mkdir(parents=True)
        self.file.symlink_to(real)
        self.window.watch_user_file()
        self.assertIn(str(dotfiles), self.window.watcher.directories())
        self.open("Shortcuts")
        self.choose("Files")
        with patch.object(self.window, "record", return_value="SUPER + U"):
            self.window.change_shortcut()
        self.assertTrue(self.file.is_symlink())
        self.assertEqual(json.loads(real.read_text())["shortcuts"], {"lock": "SUPER + ALT + L", "files": "SUPER + U"})
        # Removing the file that the link points to shows Kazeni's keys again.
        real.unlink()
        self.window.user_file_changed()
        self.assertEqual(self.item("Lock the screen").text(1), "Super+L")

    def test_a_change_by_hand_shows_and_stays(self):
        self.open("Shortcuts")
        self.file.parent.mkdir(parents=True)
        self.file.write_text('{"version": 1, "shortcuts": {"lock": "SUPER + ALT + L"}, "mine": 1}')
        self.window.user_file_changed()
        self.assertEqual(self.item("Lock the screen").text(1), "Super+Alt+L")
        self.choose("Files")
        with patch.object(self.window, "record", return_value="SUPER + U"):
            self.window.change_shortcut()
        self.assertEqual(self.data(), {"version": 1, "shortcuts": {"lock": "SUPER + ALT + L", "files": "SUPER + U"},
                                       "mine": 1})

    def test_keyboard_and_pointer(self):
        self.open("Keyboard & pointer")
        self.assertTrue(self.window.touchpad_card.parentWidget().isHidden())
        self.window.input_controls[("keyboard", "numlock")].click()
        self.window.input_controls[("pointer", "speed")].setValue(-30)
        self.window.input_timer.timeout.emit()
        self.assertEqual(self.data(), {"version": 1, "keyboard": {"numlock": True}, "pointer": {"speed": -0.3}})
        caps = self.window.input_controls[("keyboard", "caps_lock")]
        caps.setCurrentIndex(caps.findData("ctrl"))
        caps.activated.emit(caps.currentIndex())
        self.window.input_timer.timeout.emit()
        self.assertEqual(self.data()["keyboard"]["caps_lock"], "ctrl")
        self.answers["devices"] = {"mice": [{"name": "SynPS/2 Synaptics TouchPad"}]}
        self.window.refresh_input()
        self.assertFalse(self.window.touchpad_card.parentWidget().isHidden())
        with patch.object(QMessageBox, "question", return_value=YES):
            self.window.reset_input()
        self.assertEqual(self.data(), {"version": 1})
        self.assertFalse(self.window.input_controls[("keyboard", "numlock")].isChecked())

    def test_a_caps_lock_option_of_the_system_is_named(self):
        console = self.home / "vconsole.conf"
        console.write_text('KEYMAP=de\nXKBLAYOUT="de"\nXKBOPTIONS="grp:alt_shift_toggle,caps:escape"\n')
        self.assertEqual(pages.system_caps_option(console), "caps:escape")
        console.write_text("XKBLAYOUT=de\nXKBOPTIONS=grp:alt_shift_toggle\n")
        self.assertEqual(pages.system_caps_option(console), "")
        self.assertEqual(pages.system_caps_option(self.home / "missing"), "")
        # System settings loads the pages as its own module.
        with patch(system_ui.UserPages.__module__ + ".system_caps_option", return_value="caps:escape"):
            self.open("Keyboard & pointer")
            self.window.refresh_input()
            self.assertFalse(self.window.caps_note.isHidden())
            self.assertIn("Keyboard & region sets the Caps Lock key", self.window.caps_note.text())
            caps = self.window.input_controls[("keyboard", "caps_lock")]
            caps.setCurrentIndex(caps.findData("ctrl"))
            caps.activated.emit(caps.currentIndex())
            self.window.input_timer.timeout.emit()
            self.window.refresh_input()
            self.assertTrue(self.window.caps_note.isHidden())

    def test_startup_apps(self):
        apps = self.home / "data/applications"
        apps.mkdir(parents=True)
        (apps / "chat.desktop").write_text("[Desktop Entry]\nType=Application\nName=Chat\nExec=sh -c true\n")
        self.open("Startup apps")
        self.assertEqual(self.window.startup_detail.text(), "No apps start when you sign in.")
        self.window.add_startup()
        target = self.home / "config/autostart/chat.desktop"
        self.assertTrue(target.exists())
        self.assertEqual(self.window.startup_list.item(0).text(), "Chat · On")
        self.window.toggle_startup()
        self.assertIn("Hidden=true", target.read_text())
        self.assertEqual(self.window.startup_list.item(0).text(), "Chat · Off")
        with patch.object(QMessageBox, "question", return_value=YES):
            self.window.remove_startup()
        self.assertFalse(target.exists())
        self.assertTrue(apps.joinpath("chat.desktop").exists())

    def monitor(self, name, serial="", x=0):
        return {"name": name, "make": "Dell Inc." if serial else "", "model": "U2720Q" if serial else "",
                "serial": serial, "width": 1920, "height": 1080, "refreshRate": 60.0, "x": x, "y": 0, "scale": 1,
                "availableModes": ["1920x1080@60.00Hz", "1280x720@60.00Hz"]}

    def test_displays_are_kept_by_description(self):
        self.answers["monitors"] = [self.monitor("DP-1", "ABC"), self.monitor("Virtual-1", x=1920)]
        self.open("Display")
        self.assertFalse(self.window.position.isHidden())
        self.window.mode.setCurrentText("1280x720@60.00Hz")
        self.window.scale.setCurrentIndex(self.window.scale.findData(1.5))
        self.window.position.setCurrentIndex(self.window.position.findData("auto-left"))
        with patch.object(QMessageBox, "exec", return_value=YES):
            self.window.change_display()
        applied = [c[2] for c in self.calls if c[1:2] == ["eval"] and "hl.monitor" in c[2]]
        self.assertIn('mode = "1280x720@60.00", position = "auto-left", scale = 1.5', applied[0])
        self.assertEqual(self.data()["display_arrangements"][0][0],
                         {"description": "Dell Inc. U2720Q ABC", "connector": "DP-1",
                          "mode": "1280x720@60.00", "scale": 1.5, "position": "auto-left"})
        # The same monitor on another port, and one without a description.
        self.answers["monitors"] = [dict(self.monitor("HDMI-A-1", "ABC"), width=1280, height=720, scale=1.5),
                                     self.monitor("Virtual-1", x=853)]
        self.window.refresh_display()
        self.assertEqual(self.window.saved_display(self.window.display.currentData())["connector"], "DP-1")
        self.window.display.setCurrentIndex(1)
        with patch.object(QMessageBox, "exec", return_value=YES):
            self.window.change_display()
        self.assertEqual(len(self.data()["display_arrangements"]), 1)
        pair = self.data()["display_arrangements"][0]
        self.assertEqual([d["connector"] for d in pair], ["HDMI-A-1", "Virtual-1"])
        self.assertEqual((pair[0]["mode"], pair[0]["scale"]), ("1280x720@60.00", 1.5))
        self.answers["monitors"] = [self.monitor("Virtual-1")]
        self.window.refresh_display()
        self.assertIn("Dell Inc. U2720Q ABC", self.window.missing_note.text())
        self.assertTrue(self.window.position.isHidden())
        with patch.object(QMessageBox, "exec", return_value=YES):
            self.window.change_display()
        self.assertEqual(len(self.data()["display_arrangements"]), 2)
        self.window.forget_missing_displays()
        self.assertEqual([entry["connector"] for entry in self.data()["display_arrangements"][0]], ["Virtual-1"])
        self.window.forget_this_display()
        self.assertNotIn("display_arrangements", self.data())

    def test_a_mode_that_is_gone_and_a_change_that_is_not_kept(self):
        self.file.parent.mkdir(parents=True)
        self.file.write_text('{"displays": [{"connector": "Virtual-1", "mode": "3840x2160@60"}]}')
        self.answers["monitors"] = [self.monitor("Virtual-1")]
        self.open("Display")
        self.assertIn("no longer offers the saved mode", self.window.display_note.text())
        with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.No):
            self.window.change_display()
        self.assertEqual(self.data()["displays"][0]["mode"], "3840x2160@60")

    def test_the_note_follows_the_modes_that_the_monitor_lists(self):
        self.file.parent.mkdir(parents=True)
        for mode, kept in (("1920x1080@60", True), ("1280x720", True), ("1920x1080@144", False),
                           ("1920", False), ("1234x777@60", False), ("1920x1080@60.4", True)):
            self.file.write_text(json.dumps({"displays": [{"connector": "Virtual-1", "mode": mode}]}))
            self.answers["monitors"] = [self.monitor("Virtual-1")]
            self.open("Display")
            self.window.refresh_display()
            self.assertEqual(self.window.display_note.text() == "Kazeni keeps the settings of this monitor.", kept, mode)

    def test_a_scale_that_leaves_too_little_room(self):
        self.answers["monitors"] = [self.monitor("Virtual-1")]
        self.open("Display")
        self.window.mode.setCurrentText("1280x720@60.00Hz")
        self.window.scale.setCurrentIndex(self.window.scale.findData(3))
        self.window.change_display()
        self.assertIn("too little room", self.window.feedback.text())
        self.assertFalse(self.file.exists())

    def test_two_monitors_alike_without_serial_numbers(self):
        twin = {**self.monitor("DP-1"), "make": "Acme", "model": "Flat"}
        self.answers["monitors"] = [twin, {**twin, "name": "DP-2", "x": 1920}]
        self.open("Display")
        self.window.mode.setCurrentText("1280x720@60.00Hz")
        with patch.object(QMessageBox, "exec", return_value=YES):
            self.window.change_display()
        entries = self.data()["display_arrangements"][0]
        self.assertEqual([(d["connector"], d["mode"]) for d in entries],
                         [("DP-1", "1280x720@60.00"), ("DP-2", "1920x1080@60.00")])
        self.answers["monitors"][0].update(width=1280, height=720)
        self.window.refresh_display()
        self.window.display.setCurrentIndex(1)
        self.window.mode.setCurrentText("1920x1080@60.00Hz")
        with patch.object(QMessageBox, "exec", return_value=YES):
            self.window.change_display()
        entries = self.data()["display_arrangements"][0]
        self.assertEqual([(d["connector"], d["mode"]) for d in entries],
                         [("DP-1", "1280x720@60.00"), ("DP-2", "1920x1080@60.00")])
        self.window.display.setCurrentIndex(0)
        self.assertEqual(self.window.saved_display(twin)["connector"], "DP-1")
        self.window.forget_this_display()
        first, second = self.data()["display_arrangements"][0]
        self.assertEqual(first, {"connector": "DP-1", "description": "Acme Flat"})
        self.assertEqual(second, entries[1])

    def test_one_of_two_monitors_alike_while_the_other_is_away(self):
        twin = {**self.monitor("DP-1"), "make": "Acme", "model": "Flat"}
        self.file.parent.mkdir(parents=True)
        legacy = [
            {"description": "Acme Flat", "connector": "DP-1", "mode": "1280x720@60.00", "scale": 1},
            {"description": "Acme Flat", "connector": "DP-2", "mode": "1920x1080@60.00", "scale": 1.5},
        ]
        self.file.write_text(json.dumps({"version": 1, "displays": legacy}))
        self.answers["monitors"] = [twin]
        self.open("Display")
        self.assertEqual(self.window.saved_display(twin)["connector"], "DP-1")
        with patch.object(QMessageBox, "exec", return_value=YES):
            self.window.change_display()
        self.assertEqual(self.data()["displays"], legacy)
        self.assertEqual([d["connector"] for d in self.data()["display_arrangements"][0]], ["DP-1"])

    def test_a_monitor_that_the_user_s_own_rule_sets(self):
        self.answers["monitors"] = [self.monitor("Virtual-1")]
        self.open("Display")
        for answer in ((True, "Unknown error"), (False, "Unknown error"), (False, "")):
            with self.subTest(answer=answer):
                self.answers["eval"] = answer
                self.window.feedback.setText("")
                with patch.object(QMessageBox, "exec") as question:
                    self.window.change_display()
                question.assert_not_called()
                self.assertIn("When your own hyprland.lua sets this monitor, its rule wins",
                              self.window.feedback.text())
                self.assertIn("(kazeni_display or hl.monitor)(", self.calls[-2][2])

    def test_every_key_with_every_type(self):
        from test_user_settings import EVERY_TYPE, PLACES, with_value
        self.answers["monitors"] = [self.monitor("DP-1")]
        self.file.parent.mkdir(parents=True)
        for place in PLACES:
            for value in EVERY_TYPE:
                with self.subTest(place=place, value=value):
                    self.file.write_text(json.dumps(with_value(place, value)))
                    for refresh in (self.window.show_shortcuts, self.window.refresh_input, self.window.refresh_display,
                                    self.window.select_shortcut, self.window.refresh_update_check):
                        refresh()

    def test_the_question_to_keep_display_settings_is_in_its_text(self):
        self.answers["monitors"] = [self.monitor("Virtual-1")]
        self.open("Display")
        texts = []
        with patch.object(QMessageBox, "exec",
                          new=lambda dialog: texts.append(dialog.text()) or QMessageBox.StandardButton.No):
            self.window.change_display()
        self.assertEqual(len(texts), 1)
        self.assertTrue(texts[0].startswith("Keep these display settings?"))

    def test_checkboxes_have_a_visible_box(self):
        for module in (system_ui, setup_ui):
            style = module.STYLE
            self.assertNotIn("url(check.svg)", style)
            image = re.search(r"QCheckBox::indicator:checked \{[^}]*image: url\(([^)]+)\)", style)[1]
            self.assertTrue(Path(image).is_file())
            # The box has its own border, and focus and a disabled box change only its colour.
            for state, border in (("", "border: 2px solid #"), (":focus", "border-color: #"),
                                  (":disabled", "border-color: #")):
                rule = re.search(rf"QCheckBox::indicator{state} \{{([^}}]*)\}}", style)[1]
                self.assertRegex(rule, rf"(^|;)\s*{border}[0-9a-f]{{6}};", state)

    def test_update_check(self):
        self.open("Updates & recovery")
        self.assertTrue(self.window.update_check.isChecked())
        self.window.update_check.click()
        self.assertEqual(self.data(), {"version": 1, "updates": {"check": False}})
        self.window.update_check.click()
        self.assertEqual(self.data(), {"version": 1})

    def test_the_switch_turns_the_daily_check_and_the_notice_off_and_on(self):
        loader = importlib.machinery.SourceFileLoader("kazeni_update", str(ROOT / "desktop/kazeni-update"))
        update = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(update)
        # The mark in the bar takes its answer from this function.
        shell = re.search(r"^    function read\(text\) \{.*?^    \}", (ROOT / "desktop/quickshell/Updates.qml").read_text(), re.S | re.M)[0]
        engine = QJSEngine()
        read = engine.evaluate(f"(function(text) {{ const root = {{}};\n{shell}\nread(text); return root.ready; }})")
        release = update.Release("9.9.9-1", 1, "2026-12-10", False, {name: "0" * 64 for name in ("kazeni", "core", "extra")})
        source = update.Source("https://example.org", "A" * 40)
        self.open("Updates & recovery")
        for on in (False, True):
            self.calls.clear()
            self.window.update_check.click()
            self.assertEqual(self.window.update_check.isChecked(), on)
            self.assertIn([system_ui.UPDATE, "status", "--json"], self.calls)  # The page says it too.
            with (patch.object(update, "INSTALLED", self.file), patch.object(update, "configured_source", return_value=source),
                  patch.object(update, "installed_package", return_value="0.52.0-1"), patch.object(update, "pinned", return_value=None),
                  patch.object(update, "is_held", return_value=False), patch.object(update, "compare", return_value=1),
                  patch.object(update, "warn"), patch.object(update, "announce", return_value=True) as announce,
                  patch.object(update, "check_file", return_value=self.home / "check.json"),
                  patch.object(update, "newest_release", return_value=release) as ask):
                self.assertEqual(update.main(["check", "--scheduled"]), 0)
                self.assertEqual((ask.called, announce.called), (on, on))
                update.check_file().write_text(json.dumps(dict(
                    source=[source.server, source.fingerprint], checked=1, release=dict(
                        format=1, version=release.version, published=1, arch=release.arch, urgent=False, databases=release.lists))))
                status = update.status()
            # A release that an earlier check found stays on the page, but not in the bar.
            self.assertEqual(status["ready"]["version"], "9.9.9-1")
            self.assertEqual("The daily check is off." in status["texts"]["checked"], not on)
            self.assertEqual(read.call([json.dumps(status)]).toBool(), on)

    def test_the_recorder_names_a_letter_by_its_place_on_any_layout(self):
        dialog = pages.KeyRecorder(self.window, "Files", lambda done: done(True, "ok"), lambda: None)
        # The key between V and N on a Russian layout types "и": its key code 56 makes it B.
        dialog.event(QKeyEvent(QEvent.Type.KeyPress, 0x0418, Qt.KeyboardModifier.MetaModifier, 56, 0, 0, "и"))
        self.assertEqual(dialog.result_keys, "SUPER + B")
        dialog.done(0)

    def test_a_narrow_window_still_shows_the_keys(self):
        self.open("Shortcuts")
        tree = self.window.shortcut_tree
        # Half of a 1280 pixel wide screen.
        self.window.show()
        self.addCleanup(self.window.hide)
        self.window.resize(640, 800)
        self.app.processEvents()
        self.assertLess(tree.viewport().width(), tree.sizeHintForColumn(0) + tree.sizeHintForColumn(1))
        header, width = tree.header(), tree.viewport().width()
        # Both columns show: the actions get at least half, and the keys the rest.
        self.assertGreaterEqual(header.sectionSize(0), width // 2)
        self.assertGreater(width - header.sectionViewportPosition(1), width // 3)
        item = tree.topLevelItem(0).child(0)
        self.assertEqual(item.toolTip(0), f"{tree.topLevelItem(0).text(0)}: {item.text(0)}")
        self.assertEqual(item.toolTip(1), item.text(1))
        self.window.resize(1800, 800)
        self.app.processEvents()
        self.assertEqual(header.sectionSize(0), tree.sizeHintForColumn(0))

    def test_recording_pauses_hyprland_and_always_ends_the_pause(self):
        calls = []
        for events, expected in (
                ([(Qt.Key.Key_Super_L, Qt.KeyboardModifier.MetaModifier),
                  (Qt.Key.Key_Tab, Qt.KeyboardModifier.MetaModifier)], "SUPER + Tab"),
                ([(Qt.Key.Key_1, Qt.KeyboardModifier.MetaModifier), (Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)], None)):
            dialog = pages.KeyRecorder(self.window, "Files", lambda done: calls.append("pause") or done(True, "ok"),
                                       lambda: calls.append("resume"))
            for key, mods in events:
                dialog.event(QKeyEvent(QEvent.Type.KeyPress, key, mods))
            self.assertEqual(dialog.result_keys, expected)
            if expected is None:
                self.assertIn("cannot be used", dialog.status.text())
            dialog.done(0)  # Called again by Qt on close: the pause ends once.
        self.assertEqual(calls, ["pause", "resume", "pause", "resume"])
        dialog = pages.KeyRecorder(self.window, "Files", lambda done: done(False, "no"), lambda: calls.append("end"))
        self.assertIn("did not pause", dialog.status.text())
        for _ in range(pages.RECORD_SECONDS):
            dialog.tick()
        self.assertEqual(calls[-1], "end")
        self.assertEqual(dialog.result(), 0)


if __name__ == "__main__":
    unittest.main()
