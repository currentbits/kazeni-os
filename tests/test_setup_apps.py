"""The page Add your apps of the first start, its defaults and its place in the image. Nothing touches pacman."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import time
import unittest
from xml.etree import ElementTree
from unittest.mock import patch

from tests.qt_cleanup import close_window

ROOT = Path(__file__).resolve().parents[1]

try:
    from desktop import setup_ui
    from PySide6.QtTest import QTest
    import setup_apps  # setup_ui puts its folder first on the path
    CHECK_NETWORK = setup_apps.AppsPage.check_network
    PLAN_CHOICE = setup_apps.AppsPage.plan_choice
    LISTS_AGE = setup_apps.lists_age  # the real one, before the tests replace it
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    setup_ui = setup_apps = None

OFFERED = [package for _, apps in (setup_apps.GROUPS if setup_apps else ()) for package, *_ in apps]
BASICS = [package for package, *_ in (setup_apps.BASICS if setup_apps else ())]


def plan(*names, size=100 * 2**20, disk=300 * 2**20):
    return json.dumps({"packages": [{"name": name, "version": "1-1", "repository": "extra", "size": size,
                                     "installed": disk, "requested": True} for name in names]})


@unittest.skipIf(setup_ui is None, "PySide6 is missing")
class AppsPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.assets = patch.object(setup_ui, "ASSETS", ROOT / "design/assets")
        cls.assets.start()
        cls.addClassCleanup(cls.assets.stop)
        cls.app = setup_ui.QApplication.instance() or setup_ui.QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name) / "kazeni"
        for name, value in (("XDG_STATE_HOME", folder.name),):
            patcher = patch.dict(os.environ, {name: value})
            patcher.start()
            self.addCleanup(patcher.stop)
        # No real pacman, network check, disk or Terminal.
        self.lists = set(BASICS) | set(OFFERED)
        self.present = set(BASICS)
        self.free = 50 * 2**30
        self.age = 3600.0
        self.plans = []
        for target, value in (
            ("inventory", lambda: (self.lists, set(self.present))),
            ("pacman_names", lambda *args: set(self.present)),
            ("free_space", lambda path="/": self.free),
            ("lists_age", lambda path=None: self.age),
            ("main_root", lambda: True),
        ):
            patcher = patch.object(setup_apps, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for target, value in (("plan_choice", lambda page: self.plans.append(page.chosen())),
                              ("check_network", lambda page: None)):
            patcher = patch.object(setup_apps.AppsPage, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.check_network = patcher
        patcher = patch.object(setup_apps, "helper_running", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def window(self, **options):
        window = setup_ui.SetupWindow(True, **options)
        self.addCleanup(close_window, window)
        if window.page != "apps":
            window.next.click()
        self.assertEqual(window.page, "apps")
        return window

    def ready(self, window, online=True, route=True):
        with patch.object(setup_ui, "has_route", return_value=route):
            window.network_checked("full" if online else "none")
        window.planner.stop()
        window.plan_choice()
        window.planned_choice(window.chosen(), plan(*window.chosen()))

    def test_the_window_opened_again_fits_beside_another_window(self):
        # A trial tiled it at 640 pixels beside Terminal, and the minimum width of 720 cut off the text.
        window = self.window(apps=True)
        window.show()
        self.assertLessEqual(window.minimumWidth(), 640)
        window.resize(640, 700)
        setup_ui.QApplication.processEvents()
        self.assertFalse(window.art.isVisible())
        window.resize(1000, 700)
        setup_ui.QApplication.processEvents()
        self.assertTrue(window.art.isVisible())

    def first_start(self):
        window = setup_ui.SetupWindow(True)
        self.addCleanup(close_window, window)
        app = self.app
        # Apply the production styles to this window and its children. The shared
        # QApplication can still hold thousands of widgets from other UI tests.
        window.setStyleSheet((ROOT / "desktop/native.qss").read_text() + setup_ui.STYLE)
        window.resize(640, 400)
        window.show()
        window.activateWindow()
        app.processEvents()
        return window

    def test_first_start_keeps_actions_in_view_at_small_sizes(self):
        window = self.first_start()
        self.assertEqual((window.width(), window.height()), (640, 400))
        self.assertFalse(window.art.isVisible())
        self.assertTrue(window.next.isVisible())
        self.assertTrue(window.rect().contains(window.next.mapTo(window, window.next.rect().bottomRight())))
        scroll = window.form.verticalScrollBar()
        self.assertGreater(scroll.maximum(), 0)
        scroll.setValue(scroll.maximum())
        shortcuts = window.form.widget().findChildren(setup_ui.QLabel, "shortcutKey")
        self.assertEqual([key.text() for key in shortcuts], ["Super+Space", "Super+Return", "Super+F1"])
        for key in shortcuts:
            viewport = window.form.viewport()
            self.assertTrue(viewport.rect().contains(key.mapTo(viewport, key.rect().bottomRight())))
        window.resize(960, 630)
        self.app.processEvents()
        self.assertTrue(window.art.isVisible())

    def test_keyboard_can_set_preferences_and_continue_to_the_app_offer(self):
        window = self.first_start()
        keys = setup_ui.Qt.Key
        self.assertEqual(self.app.focusWidget().text(), "Wind")
        QTest.keyClick(self.app.focusWidget(), keys.Key_Right)
        self.assertEqual(window.themes.checkedButton().text(), "Orbit")
        for control in (window.kitsu, window.motion, window.first_agent, window.back, window.next):
            QTest.keyClick(self.app.focusWidget(), keys.Key_Tab)
            self.assertIs(self.app.focusWidget(), control)
            if control in (window.kitsu, window.motion):
                QTest.keyClick(control, keys.Key_Space)
        QTest.keyClick(window.next, keys.Key_Return)
        self.assertEqual(window.page, "apps")
        self.assertFalse(window.welcome_actions.isVisible())
        self.assertEqual(json.loads((self.state / "shell.json").read_text()),
                         {"theme": "Orbit", "showKitsu": False, "reduceMotion": True})
        self.assertFalse(window.guide)
        self.assertFalse((self.state / "welcome-complete").exists())
        self.assertFalse((self.state / "apps-offered").exists())

    def test_failed_welcome_save_is_visible_beside_the_actions(self):
        window = self.first_start()
        with patch.object(setup_ui, "atomic_write", side_effect=OSError("test failure")):
            window.next.click()
        self.assertEqual(window.page, "welcome")
        self.assertTrue(window.error.isVisible())
        self.assertIn("test failure", window.error.text())
        self.assertTrue(window.rect().contains(window.error.mapTo(window, window.error.rect().bottomRight())))

    def test_the_offered_apps_are_ticked_except_obsidian_and_installed_basics_are_named(self):
        window = self.window()
        self.assertEqual(window.chosen(), [name for name in OFFERED if name != "obsidian"])
        self.assertFalse(window.ticks["obsidian"].isChecked())
        texts = [label.text() for label in window.form.widget().findChildren(setup_ui.QLabel)]
        self.assertIn("Already installed: Chromium, mpv, Papers, Xournal++, Text Editor, Calculator, File Roller, "
                      "btop, Noto fonts, Noto CJK fonts and Noto Color Emoji.", texts)
        self.assertTrue(any("Not open source" in text for text in texts))
        self.assertNotIn("chromium", window.ticks)

    def test_a_computer_from_before_has_the_basics_offered_but_not_ticked(self):
        self.present = {"mpv", "gimp"}
        window = self.window(apps=True)
        self.assertFalse(window.ticks["chromium"].isChecked())
        self.assertNotIn("mpv", window.ticks)
        # An installed app is shown, ticked and cannot be chosen again.
        self.assertNotIn("gimp", window.ticks)
        self.assertNotIn("gimp", window.chosen())
        self.assertNotIn("chromium", window.chosen())

    def test_an_app_that_the_lists_do_not_have_cannot_be_chosen(self):
        self.lists -= {"kdenlive"}
        window = self.window()
        self.assertNotIn("kdenlive", window.ticks)
        texts = [label.text() for label in window.form.widget().findChildren(setup_ui.QLabel)]
        self.assertTrue(any(text.startswith("Not in your package lists") for text in texts))

    def test_sizes_come_from_the_plan_and_install_needs_a_network(self):
        window = self.window()
        self.assertEqual(self.plans, [])  # The plan waits until the ticks are still.
        window.planner.timeout.emit()
        self.assertEqual(self.plans, [window.chosen()])
        self.assertFalse(window.next.isEnabled())
        self.ready(window, online=False)
        self.assertIn("Download 900.0 MiB, needs 4.0 GiB of disk space, 50.0 GiB is free.", window.sizes.text())
        self.assertFalse(window.next.isEnabled())
        self.assertIn("offline", window.network.text())
        self.assertFalse(window.wifi.isHidden())
        # NetworkManager says "full" without a network card when its own check is off.
        self.ready(window, online=True, route=False)
        self.assertFalse(window.next.isEnabled())
        self.ready(window)
        self.assertTrue(window.next.isEnabled())
        self.assertTrue(window.wifi.isHidden())
        self.assertEqual(window.next.text(), "Install")
        # A plan for an earlier choice is ignored.
        window.ticks["gimp"].setChecked(False)
        window.planned_choice(OFFERED, plan(*OFFERED))
        self.assertFalse(window.next.isEnabled())
        self.assertIn("Checking the size", window.sizes.text())

    def test_not_enough_disk_space_stops_the_install(self):
        self.free = 2 * 2**30
        window = self.window()
        self.ready(window)
        self.assertIn("not enough space", window.sizes.text())
        self.assertFalse(window.next.isEnabled())
        for name in window.chosen()[1:]:
            window.ticks[name].setChecked(False)
        self.ready(window)
        self.assertTrue(window.next.isEnabled())

    def test_a_refused_plan_is_shown_and_offers_the_updates(self):
        window = self.window()
        window.planned_choice(window.chosen(), json.dumps({"error": "2 system updates are waiting. "
                                                                   "Install updates first so Kazeni never performs a partial upgrade."}))
        self.assertIn("2 system updates are waiting", window.sizes.text())
        self.assertFalse(window.updates.isHidden())
        self.assertFalse(window.next.isEnabled())
        window.planned_choice(window.chosen(), "not json")
        self.assertIn("could not plan", window.sizes.text())

    def test_old_package_lists_call_for_updates_first(self):
        # A trial 16 days after the image's date: the mirror had replaced LibreOffice, and its old file gave 404.
        self.age = 16 * 86400 + 5
        window = self.window()
        self.ready(window)
        self.assertIn("The package lists are 16 days old.", window.network.text())
        self.assertIn("Install system updates first", window.network.text())
        self.assertFalse(window.updates.isHidden())
        self.assertTrue(window.next.isEnabled())
        # After the updates the lists are new, and the usual words come back.
        self.age = 60.0
        window.describe_apps()
        self.assertIn("Terminal opens and asks for your password once", window.network.text())

    def test_new_package_lists_need_no_updates(self):
        window = self.window()
        self.ready(window)
        self.assertTrue(window.updates.isHidden())
        self.assertIn("Terminal opens", window.network.text())

    def test_lists_age_is_the_age_of_the_newest_package_in_the_list(self):
        folder = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))
        self.addCleanup(shutil.rmtree, folder)
        lists = folder / "core.db"
        with tarfile.open(lists, "w:gz") as archive:
            for name, day in (("bash-5.3-1", 2), ("zstd-1.6-1", 10), ("glibc-2.43-1", 8)):
                entry = tarfile.TarInfo(f"{name}/desc")
                entry.mtime = datetime(2026, 12, day, tzinfo=timezone.utc).timestamp()
                archive.addfile(entry)
        now = datetime(2026, 12, 26, tzinfo=timezone.utc).timestamp()
        with patch.object(setup_apps.time, "time", return_value=now):
            self.assertAlmostEqual(LISTS_AGE(lists) / 86400, 16)
        self.assertIsNone(LISTS_AGE(folder / "missing.db"))
        (folder / "broken.db").write_bytes(b"not a list")
        self.assertIsNone(LISTS_AGE(folder / "broken.db"))

    def test_terminal_stays_open_to_show_why_pacman_stopped(self):
        # A trial lost pacman's error, because Terminal closed as soon as pacman stopped.
        window = self.window()
        with patch.object(setup_apps.QProcess, "start") as start:
            window.run_terminal("Kazeni apps", ["install"], "Installing", lambda code: None)
        self.assertEqual(start.call_args.args, (setup_apps.FOOT, ["--title", "Kazeni apps", "--hold", "--",
                                                                  setup_apps.SUDO, "install"]))

    def test_one_transaction_with_one_recovery_entry_and_a_report_of_what_is_missing(self):
        window = self.window()
        self.ready(window)
        chosen = window.chosen()
        with patch.object(window, "run_terminal") as terminal:
            window.next.click()
        title, command, _, done = terminal.call_args.args
        self.assertEqual(command, [setup_apps.STORE, "install", "--checkpoint", "--", *chosen])
        # The download stopped halfway: pacman installs nothing.
        done(1)
        self.assertIn("LibreOffice, Thunderbird, GIMP, Kdenlive, OBS Studio, Signal, KeePassXC, Neovim and lazygit "
                      "were not installed", window.error.text())
        self.assertFalse(window.updates.isHidden())
        self.assertFalse((self.state / "welcome-complete").exists())
        # Some of them arrived in a second try. They cannot be chosen again.
        self.present |= {"gimp", "neovim"}
        done(1)
        self.assertNotIn("gimp", window.ticks)
        self.assertIn("LibreOffice", window.error.text())
        self.assertNotIn("GIMP", window.error.text())
        self.present |= set(chosen)
        with patch.object(window, "close") as close:
            done(0)
        close.assert_called_once()
        self.assertTrue((self.state / "welcome-complete").is_file())
        self.assertTrue((self.state / "apps-offered").is_file())

    def test_a_closed_terminal_does_not_mean_that_pacman_has_finished(self):
        window = self.window()
        self.ready(window)
        running, waits, ended = [True, True, False], [], []
        with patch.object(setup_apps, "helper_running", side_effect=lambda: running.pop(0)), \
                patch.object(setup_apps.QTimer, "singleShot", side_effect=lambda ms, owner, call: waits.append(call)), \
                patch.object(setup_apps, "FOOT", "/usr/bin/true"):
            window.run_terminal("Kazeni apps", ["install"], "Installing", ended.append)
            for _ in range(500):
                if waits:
                    break
                self.app.processEvents()
                time.sleep(.01)
            waits.pop()()
            self.assertIn("pacman is still working", window.network.text())
            self.assertTrue(window.busy)
            self.assertFalse(window.next.isEnabled())
            self.assertEqual(ended, [])
            waits.pop()()
        self.assertEqual((ended, window.busy, waits), ([0], False, []))

    def test_a_network_check_that_hangs_is_not_started_again(self):
        window = self.window()
        self.check_network.stop()
        self.addCleanup(self.check_network.start)
        with patch.object(setup_apps.QProcess, "start") as start:
            window.check_network()
            window.check_network()
        start.assert_called_once()

    def test_closing_stops_checks_before_their_answers_can_reach_deleted_controls(self):
        window = self.window(apps=True)
        start = setup_apps.QProcess.start

        def slow_check(process, program, arguments):
            start(process, "/usr/bin/sleep", ["15"])
            self.assertTrue(process.waitForStarted(2000))

        with patch.object(setup_apps.QProcess, "start", slow_check):
            CHECK_NETWORK(window)
            PLAN_CHOICE(window)
        checks = window.form.widget().findChildren(setup_apps.QProcess)
        self.assertEqual(len(checks), 2)
        with patch.object(window, "network_checked") as network, patch.object(window, "planned_choice") as plan:
            window.close()
            for check in checks:
                self.assertEqual(check.state(), setup_apps.QProcess.ProcessState.NotRunning)
                check.errorOccurred.emit(setup_apps.QProcess.ProcessError.FailedToStart)
            network.assert_not_called()
            plan.assert_not_called()
        self.assertFalse(window.poll.isActive())
        self.assertFalse(window.planner.isActive())

    def test_offline_never_starts_an_install(self):
        window = self.window()
        self.ready(window)
        window.online = False
        with patch.object(window, "run_terminal") as terminal:
            window.add_apps()
        terminal.assert_not_called()

    def test_agent_guests_and_the_live_system_have_no_setup_window(self):
        with tempfile.TemporaryDirectory() as folder:
            there, gone = Path(folder) / "there", Path(folder) / "gone"
            there.touch()
            for task, port, installed in ((there, gone, there), (gone, there, there), (gone, gone, gone)):
                with self.subTest(task=task.name, port=port.name), patch.multiple(
                        setup_ui, TASK=task, AGENT_PORT=port, INSTALLED=installed), \
                        patch.object(setup_ui.sys, "argv", ["kazeni-setup", "--apps"]), \
                        patch.object(setup_ui, "SetupWindow", side_effect=AssertionError("opened")), \
                        patch.object(setup_ui, "QApplication", side_effect=AssertionError("started")):
                    self.assertEqual(setup_ui.main(), 0)

    def test_closing_the_window_answers_the_offer(self):
        window = self.window(apps=True)
        window.busy = True
        window.close()
        self.assertFalse((self.state / "apps-offered").exists())
        window.busy = False
        window.close()
        self.assertTrue((self.state / "apps-offered").is_file())
        self.assertFalse((self.state / "welcome-complete").exists())

    def test_nothing_chosen_finishes_and_skip_installs_nothing(self):
        window = self.window()
        for box in window.ticks.values():
            box.setChecked(False)
        self.assertEqual(window.next.text(), "Finish")
        self.assertTrue(window.next.isEnabled())
        with patch.object(window, "run_terminal") as terminal, patch.object(window, "close") as close:
            window.next.click()
            window.back.click()
        terminal.assert_not_called()
        self.assertEqual(close.call_count, 2)
        self.assertTrue((self.state / "apps-offered").is_file())

    def test_the_window_for_apps_alone_never_completes_the_welcome(self):
        window = self.window(apps=True)
        self.assertEqual(window.windowTitle(), "Add your apps")
        window.back.click()
        self.assertTrue((self.state / "apps-offered").is_file())
        self.assertFalse((self.state / "welcome-complete").exists())

    def test_closing_during_the_install_is_refused(self):
        window = self.window()
        window.busy = True
        window.close()
        self.assertTrue(window.isVisible() or window.error.text() == "Finish in Terminal first.")
        self.assertEqual(window.error.text(), "Finish in Terminal first.")
        window.busy = False

    def test_sign_in_opens_the_setup_the_offer_once_or_nothing(self):
        self.assertIs(setup_ui.first_boot_apps(self.state), False)
        self.state.mkdir(parents=True)
        (self.state / "welcome-complete").write_text("1\n")
        # An account from 0.52 had no offer of apps yet.
        self.assertIs(setup_ui.first_boot_apps(self.state), True)
        (self.state / "apps-offered").write_text("1\n")
        self.assertIsNone(setup_ui.first_boot_apps(self.state))

    def test_skipping_the_whole_setup_also_answers_the_offer(self):
        window = setup_ui.SetupWindow(True)
        self.addCleanup(close_window, window)
        window.back.click()
        self.assertTrue((self.state / "apps-offered").is_file())


@unittest.skipIf(setup_apps is None, "PySide6 is missing")
class Helpers(unittest.TestCase):
    def test_plans_and_texts(self):
        self.assertEqual(setup_apps.plan_sizes(plan("gimp", "babl")), (200 * 2**20, 600 * 2**20, json.loads(
            plan("gimp", "babl"))["packages"]))
        for output in ("", "nonsense", json.dumps({"error": "Choose at least one package."}), json.dumps([1])):
            with self.assertRaises(ValueError):
                setup_apps.plan_sizes(output)
        self.assertEqual(setup_apps.names_text(["gimp"]), "GIMP")
        self.assertEqual(setup_apps.names_text(["gimp", "signal-desktop", "unknown"]), "GIMP, Signal and unknown")
        self.assertEqual(setup_apps.human_size(1536 * 2**20), "1.5 GiB")
        self.assertEqual(setup_apps.install_command(["gimp"], False), [setup_apps.STORE, "install", "--", "gimp"])

    def test_only_a_helper_that_runs_as_root_counts_as_working(self):
        with tempfile.TemporaryDirectory() as folder:
            entry = Path(folder) / "77"
            entry.mkdir()
            (Path(folder) / "self").mkdir()
            for words, root, expected in (((setup_apps.SUDO, setup_apps.STORE, "install"), True, True),
                                          (("/usr/bin/python", "-I", setup_apps.UPDATE), True, True),
                                          (("/usr/bin/python", setup_apps.STORE, "plan"), False, False),
                                          (("/usr/bin/bash",), True, False)):
                (entry / "cmdline").write_bytes(b"\0".join(map(str.encode, words)) + b"\0")
                stat = type("S", (), dict(st_uid=0 if root else 1000, st_mode=0o40755))()
                with self.subTest(words=words), patch.object(setup_apps.Path, "stat", return_value=stat):
                    self.assertIs(setup_apps.helper_running(Path(folder)), expected)

    def test_pacman_failures_are_not_mistaken_for_empty_lists(self):
        with patch.object(setup_apps, "PACMAN", "/nonexistent/pacman"):
            self.assertIsNone(setup_apps.pacman_names("-Qq"))
            self.assertEqual(setup_apps.inventory(), (None, set()))
        for code, expected in ((0, {"gimp"}), (1, {"gimp"}), (2, None), (-9, None)):
            with patch.object(setup_apps.subprocess, "run", return_value=subprocess.CompletedProcess([], code, "gimp 1-1\n", "")):
                self.assertEqual(setup_apps.pacman_names("-Qq"), expected)

    def test_every_app_fits_one_transaction_of_the_store_helper(self):
        helper = (ROOT / "desktop/kazeni-store-action").read_text()
        limit = int(re.search(r"^MAX_PACKAGES = (\d+)$", helper, re.M)[1])
        self.assertLessEqual(len(BASICS) + len(OFFERED), limit)
        names = set(BASICS) | set(OFFERED)
        self.assertEqual(len(names), len(BASICS) + len(OFFERED))
        for name in names:
            self.assertRegex(name, r"^[a-z0-9@_+][a-z0-9@._+-]{0,127}$")
            self.assertNotIn(f"'{name}'", helper[helper.index("PROTECTED"):helper.index("PROTECTED_PREFIXES")])


class Image(unittest.TestCase):
    def test_the_basics_are_in_the_image_and_the_rest_is_not(self):
        packages = (ROOT / "iso/packages.x86_64").read_text().split()
        for name in ("chromium", "mpv", "papers", "xournalpp", "gnome-text-editor", "gnome-calculator", "file-roller",
                     "btop", "noto-fonts", "noto-fonts-cjk", "noto-fonts-emoji"):
            self.assertIn(name, packages)
        for name in ("libreoffice-fresh", "thunderbird", "gimp", "kdenlive", "obs-studio", "signal-desktop",
                     "keepassxc", "neovim", "lazygit", "obsidian", "firefox"):
            self.assertNotIn(name, packages)
        if setup_apps:
            self.assertEqual(set(BASICS) <= set(packages), True)

    def test_each_kind_of_file_has_a_default_program(self):
        defaults = dict(line.split("=", 1) for line in (ROOT / "desktop/mimeapps.list").read_text().splitlines()
                        if "=" in line and not line.startswith("#"))
        for kind, program in (("x-scheme-handler/https", "chromium.desktop"), ("text/html", "chromium.desktop"),
                              ("application/pdf", "org.gnome.Papers.desktop"), ("video/mp4", "mpv.desktop"),
                              ("video/x-matroska", "mpv.desktop"), ("audio/flac", "mpv.desktop"),
                              ("image/jpeg", "org.xfce.ristretto.desktop"), ("text/plain", "org.gnome.TextEditor.desktop"),
                              ("application/zip", "org.gnome.FileRoller.desktop"), ("inode/directory", "thunar.desktop")):
            self.assertEqual(defaults[kind], program)
        # A script or a program from the internet opens as text, or not at all. Nothing here runs it.
        self.assertEqual({defaults[kind] for kind in ("application/x-shellscript", "text/x-python", "text/x-python3")},
                         {"org.gnome.TextEditor.desktop"})
        for kind in ("application/x-executable", "application/x-desktop", "application/vnd.appimage",
                     "application/x-ms-dos-executable", "application/x-sharedlib"):
            self.assertNotIn(kind, defaults)
        # The list is the one of the whole system, below each account's own list.
        recipe = (ROOT / "packaging/PKGBUILD").read_text()
        self.assertIn('"$tree/desktop/mimeapps.list" "$pkgdir/usr/share/applications/hyprland-mimeapps.list"', recipe)
        self.assertIn("XDG_CURRENT_DESKTOP=Hyprland", (ROOT / "desktop/session/start").read_text())

    def test_chromium_starts_for_new_accounts_on_wayland_with_video_decoding_and_no_kazeni_service(self):
        flags = (ROOT / "desktop/chromium-flags.conf").read_text()
        options = [line for line in flags.splitlines() if line and not line.startswith("#")]
        self.assertEqual(options, ["--ozone-platform-hint=auto", "--enable-features=AcceleratedVideoDecodeLinuxGL"])
        # The password store stays Chromium's own choice, and nothing points at a Kazeni address.
        self.assertNotIn("password-store", flags)
        self.assertNotRegex(flags, r"https?://")
        recipe = (ROOT / "packaging/PKGBUILD").read_text()
        self.assertIn('install -Dm644 -t "$pkgdir/etc/skel/.config" "$tree/desktop/chromium-flags.conf"', recipe)
        self.assertIn("etc/skel/.config/chromium-flags.conf", recipe[recipe.index("backup=(etc/skel"):])

    def test_mpv_shows_video_without_graphics_acceleration(self):
        # A trial without a GPU played only the sound until mpv was allowed the software renderer.
        options = [line for line in (ROOT / "desktop/mpv.conf").read_text().splitlines() if line and not line.startswith("#")]
        self.assertEqual(options, ["gpu-sw=yes", "hwdec=auto-safe"])
        recipe = (ROOT / "packaging/PKGBUILD").read_text()
        self.assertIn('install -Dm644 -t "$pkgdir/etc/mpv" "$tree/desktop/mpv.conf"', recipe)
        self.assertIn("etc/mpv/mpv.conf", recipe[recipe.index("backup=(etc/skel"):])

    def test_cjk_text_gets_the_forms_of_its_language(self):
        # fontconfig chose Noto Sans CJK KR for Japanese and Chinese text until this rule.
        rule = ElementTree.parse(ROOT / "desktop/64-kazeni-cjk.conf").getroot()
        chosen = {(match.find("test[@name='lang']/string").text, match.find("test[@name='family']/string").text):
                  match.find("edit/string").text for match in rule.iter("match")}
        self.assertEqual(chosen[("ja", "sans-serif")], "Noto Sans CJK JP")
        self.assertEqual(chosen[("zh-cn", "serif")], "Noto Serif CJK SC")
        self.assertEqual(chosen[("zh-tw", "monospace")], "Noto Sans Mono CJK TC")
        self.assertEqual(chosen[("zh-hk", "sans-serif")], "Noto Sans CJK HK")
        self.assertEqual(chosen[("ko", "sans-serif")], "Noto Sans CJK KR")
        self.assertEqual(chosen[("zh-hans", "sans-serif")], "Noto Sans CJK SC")
        self.assertEqual(chosen[("zh-hant", "serif")], "Noto Serif CJK TC")
        for (language, family), font in chosen.items():
            form = {"ja": "JP", "ko": "KR", "zh-cn": "SC", "zh-sg": "SC", "zh-hans": "SC", "zh-tw": "TC", "zh-hant": "TC",
                    "zh-hk": "HK", "zh-mo": "HK"}[language]
            name = {"sans-serif": "Noto Sans CJK", "serif": "Noto Serif CJK", "monospace": "Noto Sans Mono CJK"}[family]
            self.assertEqual(font, f"{name} {form}")
        recipe = (ROOT / "packaging/PKGBUILD").read_text()
        # Fontconfig's hook makes the link in /etc once. A link in the package would come back with every update.
        self.assertIn('ln -s ../conf.avail/64-kazeni-cjk.conf "$pkgdir/usr/share/fontconfig/conf.default/64-kazeni-cjk.conf"', recipe)
        self.assertNotIn("$pkgdir/etc/fonts", recipe)

    def test_the_image_has_a_font_cache_although_its_build_sets_a_date(self):
        hook = (ROOT / "desktop/kazeni-font-cache.hook").read_text()
        self.assertIn("Target = usr/share/fonts/*", hook)
        # pacman splits Exec like a shell. Run it on a folder of its own, with an fc-cache that reports what it saw.
        command = shlex.split(next(line for line in hook.splitlines() if line.startswith("Exec = "))[7:])
        self.assertEqual(command[:2], ["/bin/sh", "-c"])
        folder = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))
        self.addCleanup(shutil.rmtree, folder)
        fonts, report = folder / "fonts", folder / "report"
        (fonts / "noto").mkdir(parents=True)
        fake = folder / "fc-cache"
        fake.write_text(f'#!/bin/sh\necho "${{SOURCE_DATE_EPOCH:-none}} $(stat -c %Y {fonts}/noto) $*" > {report}\n')
        fake.chmod(0o755)
        script = command[2].replace("/usr/share/fonts", str(fonts)).replace("/usr/bin/fc-cache", str(fake))
        for date, expected in (("1798330806", "none 1798330806 -s"), (None, "none {} -s"), ("soon", "none {} -s")):
            os.utime(fonts / "noto", (1798330900, 1798330900))
            env = {key: value for key, value in os.environ.items() if key != "SOURCE_DATE_EPOCH"}
            if date:
                env["SOURCE_DATE_EPOCH"] = date
            subprocess.run(["/bin/sh", "-c", script], env=env, check=True)
            # The cache records the folder time that the image will have, and fc-cache runs without the date.
            self.assertEqual(report.read_text().strip(), expected.format(1798330900))
        recipe = (ROOT / "packaging/PKGBUILD").read_text()
        live = recipe[recipe.index("package_kazeni-live() {"):]
        # After fontconfig.hook, and only in the image: the installer removes kazeni-live.
        self.assertIn('"$pkgdir/usr/share/libalpm/hooks/zz-kazeni-font-cache.hook"', live)
        self.assertNotIn("kazeni-font-cache", recipe[:recipe.index("package_kazeni-live() {")])

    def test_the_launcher_and_the_store_open_the_page_again(self):
        launcher = (ROOT / "desktop/quickshell/Launcher.qml").read_text()
        entry = launcher[launcher.index('title: "Add your apps"'):]
        self.assertIn('run: () => Kazeni.run(["kazeni-setup", "--apps"])', entry[:500])
        self.assertIn('entry.runInTerminal ? Kazeni.run(["foot"].concat(entry.workingDirectory ? ["--working-directory=" + '
                      'entry.workingDirectory] : [], ["--"], Array.prototype.slice.call(entry.command)))', launcher)
        self.assertIn('SETUP, ["--apps"]', (ROOT / "desktop/store_ui.py").read_text())
        # Agent guests and the live system never run the first start.
        hypr = (ROOT / "desktop/hypr/hyprland.lua").read_text()
        start = hypr[hypr.index("kazeni-setup --first-boot") - 200:hypr.index("kazeni-setup --first-boot")]
        self.assertIn("[ ! -e /dev/kazeni-task ]", start)
        self.assertIn("[ ! -e /dev/virtio-ports/org.kazeni.agent ]", start)


if __name__ == "__main__":
    unittest.main()
