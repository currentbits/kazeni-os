"""Installer policy checks. These tests never open a block device."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests.qt_cleanup import close_window

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "iso/airootfs/usr/local/bin/kazeni-install"
loader = importlib.machinery.SourceFileLoader("setup_helper", str(HELPER))
setup = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(setup)
REQUEST = dict(token="reviewed", disk="blank", confirm="ERASE /dev/vda", username="trial-kazeni",
               password="passphrase example", hostname="kazeni",
               keyboard="de", timezone="Europe/Berlin", locale="de_DE.UTF-8")
TARGET = dict(path="/dev/vda", size=setup.MIN_SIZE, token="reviewed", state="blank", confirm="ERASE /dev/vda", serial="test-target",
              model="Disk", note="", parts=[], table="")
USED = dict(TARGET, path="/dev/sdb", token="used-disk", state="used", serial="WD-123", model="Old Laptop Disk",
            confirm="ERASE /dev/sdb WD-123", table="GPT", parts=[
                dict(name="sdb1", size=100 * 2**20, label="SYSTEM", kind="EFI", format="FAT"),
                dict(name="sdb2", size=16 * 2**20, label="Microsoft reserved partition", kind="Windows", format=""),
                dict(name="sdb3", size=200 * 2**30, label="Windows", kind="Windows", format="NTFS")])
ENCRYPTED = dict(REQUEST, passphrase="independent disk secret",
                 recovery="12345-23456-34567-45678-56789-67890-78901-89012")


class Installation(unittest.TestCase):
    def test_require_complete_independent_keys_before_touching_disk(self):
        setup.validate(ENCRYPTED)
        with patch.object(setup, "inventory") as scan:
            for change in (dict(passphrase="short"), dict(passphrase=REQUEST["password"]),
                           dict(passphrase="invalid\npassphrase"), dict(recovery=""),
                           dict(recovery=ENCRYPTED["recovery"][:-1]), dict(password=ENCRYPTED["recovery"])):
                with self.assertRaises(ValueError):
                    setup.install(dict(ENCRYPTED, **change))
            with self.assertRaises(ValueError):
                setup.install(dict(REQUEST, passphrase=ENCRYPTED["passphrase"]))
            scan.assert_not_called()

    def test_key_material_and_failure_cleanup(self):
        def fake(*args, **kwargs):
            self.assertNotIn(ENCRYPTED["passphrase"], args)
            self.assertNotIn(ENCRYPTED["recovery"], args)
            if "luksAddKey" in args:
                fd, = kwargs["pass_fds"]
                self.assertEqual(os.read(fd, 100), ENCRYPTED["recovery"].encode())
            if "luksUUID" in args:
                return "disk-uuid"
        with patch.object(setup, "run", side_effect=fake) as run:
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                with setup.volume("/dev/test", ENCRYPTED) as volume:
                    self.assertEqual(volume, ("/dev/mapper/kazeni-root", "disk-uuid"))
                    raise RuntimeError("interrupted")
            run.assert_any_call("cryptsetup", "open", "--test-passphrase", "--key-file=-",
                                "/dev/test", data=ENCRYPTED["recovery"])
            run.assert_called_with("cryptsetup", "close", "kazeni-root")
        with patch.object(setup, "run") as run, setup.volume("/dev/test", REQUEST) as volume:
            self.assertEqual(volume, ("/dev/test", None))
            run.assert_not_called()

    def test_encrypted_boot_options(self):
        plain = "root=UUID=root-id rootflags=subvol=@ rw"
        self.assertEqual(setup.boot_options("root-id", None), plain)
        self.assertEqual(setup.boot_options("root-id", "volume-id"),
                         f"rd.luks.name=volume-id=kazeni-root {plain}")

    def test_exact_confirmation_and_unique_identity(self):
        self.assertEqual(setup.select(REQUEST, [(TARGET, {})])[0]["path"], "/dev/vda")
        for targets in ([], [TARGET, TARGET], [dict(TARGET, token="changed")],
                        [dict(TARGET, confirm="ERASE /dev/vdb")], [dict(TARGET, state="used")]):
            with self.assertRaises(ValueError):
                setup.select(REQUEST, [(target, {}) for target in targets])
        with patch.object(setup, "inventory", return_value=([(TARGET, {})], [])), \
                patch.object(setup, "check_region"), patch("builtins.open") as opened:
            with self.assertRaisesRegex(ValueError, "Confirmation"):
                setup.install(dict(REQUEST, confirm="erase /dev/vda"))
            opened.assert_not_called()

    def test_invalid_requests_stop_before_inventory(self):
        self.assertEqual(setup.validate(REQUEST)[0], REQUEST["username"])
        with patch.object(setup, "inventory") as scan:
            for field, value in (("username", "root"), ("username", "-u"), ("username", "user:0"),
                                 ("hostname", "demo-"), ("hostname", "two\nlines"),
                                 ("password", "short"), ("password", "secret\nroot:unsafe"),
                                 ("password", " " * 16), ("password", "x" * 129),
                                 ("confirm", 123), ("script", "untrusted"), ("keyboard", 1),
                                 ("disk", "any"), ("disk", "")):
                with self.subTest(field=field), self.assertRaises(ValueError):
                    setup.install(dict(REQUEST, **{field: value}))
            scan.assert_not_called()

    def test_region_is_checked_before_the_disk_and_never_reaches_a_command_line(self):
        refused = setup.subprocess.CompletedProcess([], 2, "", "Choose a keyboard from the list.\n")
        with patch.object(setup.subprocess, "run", return_value=refused) as run, \
                patch.object(setup, "inventory") as scan:
            with self.assertRaisesRegex(ValueError, "Choose a keyboard"):
                setup.install(dict(ENCRYPTED, keyboard="xx"))
            scan.assert_not_called()
        self.assertEqual(run.call_args.args[0], [setup.REGION, "check"])
        sent = json.loads(run.call_args.kwargs["input"])
        self.assertEqual(sent, dict(keyboard="xx", timezone="Europe/Berlin", locale="de_DE.UTF-8",
                                    passphrase=ENCRYPTED["passphrase"]))
        self.assertNotIn("passphrase", json.loads(setup.region_request(ENCRYPTED)))

    def test_the_first_update_never_takes_an_old_list_for_a_new_one(self):
        with tempfile.TemporaryDirectory() as work:
            offline = Path(work) / "usr/local/share/kazeni/offline"
            offline.mkdir(parents=True)
            for repo in ("core.db", "extra.db"):
                (offline / repo).write_text(repo)
            setup.package_lists(Path(work))
            for path in (Path(work) / "var/lib/pacman/sync").iterdir():
                self.assertEqual((path.read_text(), path.stat().st_mtime), (path.name, 0))

    def test_cleanup_runs_on_copy_failure(self):
        with patch.object(setup, "run") as run:
            with self.assertRaisesRegex(RuntimeError, "copy failed"):
                with setup.mounted("/mnt/test", "-o", "subvol=@", "/dev/example"):
                    raise RuntimeError("copy failed")
            run.assert_called_with("umount", "/mnt/test")

    def test_live_privilege_is_limited_to_helper(self):
        sudoers = (ROOT / "iso/airootfs/etc/sudoers.d/kazeni-live").read_text()
        self.assertEqual(sudoers.strip(), "live ALL=(root) NOPASSWD: /usr/local/bin/kazeni-install list, "
                         "/usr/local/bin/kazeni-install apply")
        self.assertIn('chmod 440 "$pkgdir/etc/sudoers.d/kazeni-live"', (ROOT / "packaging/PKGBUILD").read_text())
        self.assertTrue(os.access(HELPER, os.X_OK))


try:
    from desktop import setup_ui
except ModuleNotFoundError as error:
    if error.name != "PySide6":
        raise
    setup_ui = None


@unittest.skipUnless(setup_ui, "Needs Mission Control Qt environment")
class SetupUI(unittest.TestCase):
    def test_encrypted_setup_needs_recovery_acknowledgement(self):
        window = self.installer()
        window.navigate("storage")
        self.assertTrue(window.encrypt.isChecked())
        window.phrase.setText(ENCRYPTED["passphrase"])
        window.next.click()
        self.assertEqual(window.page, "storage")
        window.again.setText(ENCRYPTED["passphrase"])
        window.next.click()
        self.assertEqual(window.page, "backup")
        self.assertFalse(window.next.isEnabled())
        window.saved.setChecked(True)
        window.next.click()
        self.assertEqual(window.page, "account")
        window.username.setText("tester")
        window.password.setText(ENCRYPTED["passphrase"])
        window.repeat.setText(ENCRYPTED["passphrase"])
        window.next.click()
        self.assertEqual(window.page, "account")
        window.password.setText(REQUEST["password"])
        window.repeat.setText(REQUEST["password"])
        window.next.click()
        window.confirmation.setText(REQUEST["confirm"])
        with patch.object(window, "run_helper") as send:
            window.next.click()
            payload = send.call_args.args[1]
            setup.validate(payload)
            self.assertEqual(payload["passphrase"], ENCRYPTED["passphrase"])
        self.assertFalse(window.keys)

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.assets = patch.object(setup_ui, "ASSETS", ROOT / "design/assets")
        cls.assets.start()
        cls.addClassCleanup(cls.assets.stop)
        cls.app = setup_ui.QApplication.instance() or setup_ui.QApplication([])

    def installer(self, keyboard="de", missing="^`~"):
        window = setup_ui.SetupWindow()
        self.addCleanup(close_window, window)
        window.target = dict(TARGET, size=setup.MIN_SIZE)
        window.region = dict(keyboard=keyboard, timezone="Europe/Berlin", locale="de_DE.UTF-8")
        window.region_text = "Berlin, Germany\nFormats    German, Germany"
        window.typable = frozenset(map(chr, range(32, 127))) - set(missing)
        shift = patch.object(setup_ui.region, "digits_need_shift", return_value=False)
        shift.start()
        self.addCleanup(shift.stop)
        return window

    def test_keyboard_applies_at_once_and_leads_to_matching_formats(self):
        window = setup_ui.SetupWindow()
        self.addCleanup(close_window, window)
        window.next.click()
        self.assertEqual(window.page, "keyboard")
        with patch.object(setup_ui, "switch_layout", return_value="") as switch:
            window.keyboard.search.setText("german austria")
            switch.assert_not_called()
            window.keyboard.commit()
            switch.assert_called_once_with("at")
        with patch.object(setup_ui.region, "typable", side_effect=setup_ui.region.RegionError("No keymap")):
            window.next.click()
            self.assertEqual((window.page, window.error.text()), ("keyboard", "No keymap"))
        with patch.object(setup_ui.region, "typable", return_value=frozenset("abc")):
            window.next.click()
        self.assertEqual(window.page, "region")
        self.assertEqual(window.region, dict(keyboard="at", timezone="Europe/Vienna", locale="de_AT.UTF-8"))
        window.zone.search.setText("zurich")
        with patch.object(window, "run_helper"):
            window.next.click()
        self.assertEqual((window.page, window.region["timezone"]), ("disk", "Europe/Zurich"))

    def test_a_failed_layout_switch_keeps_the_previous_keyboard(self):
        window = setup_ui.SetupWindow()
        self.addCleanup(close_window, window)
        window.navigate("keyboard")
        window.keyboard.search.setText("french")
        with patch.object(setup_ui, "switch_layout", return_value="No desktop"):
            window.next.click()
        self.assertEqual((window.page, window.region["keyboard"], window.keyboard.value()), ("keyboard", "us", "us"))

    def test_passphrase_must_be_typable_at_startup(self):
        window = self.installer()
        window.navigate("storage")
        self.assertIn("^ ` ~", window.notice.text())
        for field in (window.phrase, window.again):
            field.setText("sixteen ^ letters and more")
        window.next.click()
        self.assertEqual(window.page, "storage")
        self.assertIn("^", window.error.text())
        event = setup_ui.QApplication
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        window.phrase.clear()
        event.sendEvent(window.phrase, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_1,
                                                 Qt.KeyboardModifier.KeypadModifier, "1"))
        self.assertEqual((window.phrase.text(), window.error.text()), ("", setup_ui.KEYPAD))

    def test_paired_layouts_need_a_latin_login_password(self):
        window = self.installer("ru", "")
        window.navigate("account")
        window.username.setText("tester")
        for field in (window.password, window.repeat):
            field.setText("очень длинный пароль")
        window.next.click()
        self.assertEqual(window.page, "account")
        self.assertIn("US English", window.error.text())

    def test_password_must_be_typable_and_is_asked_again_after_a_new_layout(self):
        window = self.installer()
        window.navigate("account")
        window.username.setText("tester")
        for field in (window.password, window.repeat):
            field.setText("a very long пароль")
        with patch.object(setup_ui.region, "desktop_accepts", return_value=False):
            window.next.click()
        self.assertEqual(window.page, "account")
        self.assertIn("cannot type this password", window.error.text())
        for field in (window.password, window.repeat):
            field.setText("a very long password")
        with patch.object(setup_ui.region, "desktop_accepts", return_value=True):
            window.next.click()
        self.assertEqual(window.page, "review")
        # The way back to the keyboard forgets the password and the disk keys.
        window.back.click()
        self.assertEqual((window.page, window.secret, window.password.text()), ("account", "", ""))
        window.keys = {"passphrase": "typed before"}
        window.back.click()
        self.assertEqual((window.page, window.keys, window.phrase.text()), ("storage", {}, ""))

    def test_review_and_confirmation(self):
        window = self.installer()
        window.navigate("account")
        window.username.setText("tester")
        window.password.setText(REQUEST["password"])
        window.repeat.setText(REQUEST["password"])
        window.next.click()
        self.assertEqual(window.page, "review")
        window.confirmation.setText("ERASE /dev/vdb")
        self.assertFalse(window.next.isEnabled())
        window.confirmation.setText(REQUEST["confirm"])
        with patch.object(window, "run_helper") as send:
            window.next.click()
            send.assert_called_once_with("apply", dict(REQUEST, username="tester"))
        self.assertFalse(window.secret)

    def test_first_boot_writes_shell_preferences(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, XDG_STATE_HOME=tmp):
            window = setup_ui.SetupWindow(True)
            window.themes.buttons()[1].click()
            window.kitsu.setChecked(False)
            window.motion.setChecked(True)
            window.next.click()
            self.assertEqual(window.page, "apps")
            self.assertEqual(setup_ui.read_preferences(), dict(theme="Orbit", showKitsu=False, reduceMotion=True))
            # The offer of apps comes back until its step ends, also after the window was closed.
            complete = setup_ui.state_directory() / "welcome-complete"
            window.close()
            self.assertFalse(complete.exists())
            window.back.click()
            self.assertTrue(complete.is_file())

    def test_skipping_the_first_boot_setup_completes_it(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, XDG_STATE_HOME=tmp):
            window = setup_ui.SetupWindow(True)
            window.back.click()
            self.assertTrue((setup_ui.state_directory() / "welcome-complete").is_file())
            self.assertFalse((setup_ui.state_directory() / "shell.json").exists())

    def test_first_boot_can_open_agent_guide_only_by_choice(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, XDG_STATE_HOME=tmp), \
                patch.object(setup_ui.QProcess, "startDetached", return_value=(True, 123)) as launch:
            window = setup_ui.SetupWindow(True)
            self.assertFalse(window.first_agent.isChecked())
            window.first_agent.setChecked(True)
            window.next.click()
            launch.assert_not_called()
            window.back.click()
            launch.assert_called_once_with("/usr/local/bin/kazeni-mission", ["--open", "setup"])

    def test_only_a_default_route_counts_as_a_network(self):
        head = "Iface\tDestination\tGateway\tFlags\n"
        zero = "0" * 32
        for route, route6, expected in (
            (head, f"{zero} 00 {zero} 00 {zero} ffffffff 00000001 00000000 00200200       lo\n", False),
            (head + "docker0\t000011AC\t00000000\t0001\n", "", False),
            (head + "wlan0\t00000000\tFE02A8C0\t0003\n", "", True),
            (head, f"{zero} 00 {zero} 00 {'f' * 32} 00000400 00000001 00000000 00000003    wlan0\n", True),
        ):
            with tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / "route").write_text(route)
                (Path(tmp) / "ipv6_route").write_text(route6)
                self.assertIs(setup_ui.has_route(Path(tmp)), expected)
        self.assertFalse(setup_ui.has_route(Path("/nonexistent")))
