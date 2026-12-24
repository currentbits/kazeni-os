"""Installer policy checks. These tests never open a block device."""
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "iso/airootfs/usr/local/bin/kazeni-install"
loader = importlib.machinery.SourceFileLoader("setup_helper", str(HELPER))
setup = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(setup)
REQUEST = dict(token="reviewed", confirm="ERASE /dev/vda", username="trial-kazeni",
               password="passphrase example", hostname="kazeni")
TARGET = dict(path="/dev/vda", token="reviewed")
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

    def test_device_policy(self):
        disk = dict(type="disk", path="/dev/vda", size=setup.MIN_SIZE, ro=False, rm=False,
                    mountpoints=[None], fstype=None, pttype=None, serial="test-target")
        for path in ("/dev/sdb", "/dev/nvme0n1", "/dev/vda"):
            self.assertTrue(setup.eligible(dict(disk, path=path)))
        for key, value in (("path", "/dev/sda1"), ("path", "/dev/loop0"), ("path", "/dev/vda/.."),
                           ("type", "part"), ("size", setup.MIN_SIZE - 1), ("serial", None),
                           ("serial", "  "), ("ro", True), ("rm", True), ("mountpoints", ["/boot"]),
                           ("fstype", "ext4"), ("pttype", "gpt"), ("children", [{}])):
            with self.subTest(key=key, value=value):
                self.assertFalse(setup.eligible(dict(disk, **{key: value})))

    def test_exact_confirmation_and_unique_identity(self):
        self.assertEqual(setup.select(REQUEST, [TARGET]), "/dev/vda")
        for targets in ([], [TARGET, TARGET], [dict(TARGET, token="changed")],
                        [dict(TARGET, path="/dev/vdb")]):
            with self.assertRaises(ValueError):
                setup.select(REQUEST, targets)
        with patch.object(setup, "inventory", return_value=[TARGET]), patch("builtins.open") as opened:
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
                                 ("confirm", 123), ("script", "untrusted")):
                with self.subTest(field=field), self.assertRaises(ValueError):
                    setup.install(dict(REQUEST, **{field: value}))
            scan.assert_not_called()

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
        self.assertIn('["/usr/local/bin/kazeni-install"]="0:0:755"', (ROOT / "iso/profiledef.sh").read_text())


try:
    from desktop import setup_ui
except ModuleNotFoundError as error:
    if error.name != "PySide6":
        raise
    setup_ui = None


@unittest.skipUnless(setup_ui, "Needs Mission Control Qt environment")
class SetupUI(unittest.TestCase):
    def test_encrypted_setup_needs_recovery_acknowledgement(self):
        window = setup_ui.SetupWindow()
        self.addCleanup(window.close)
        window.target = dict(TARGET, size=setup.MIN_SIZE)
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

    def test_review_and_confirmation(self):
        window = setup_ui.SetupWindow()
        self.addCleanup(window.close)
        window.target = dict(TARGET, size=setup.MIN_SIZE)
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
            self.assertEqual(setup_ui.read_preferences(), dict(theme="Orbit", showKitsu=False, reduceMotion=True))
            self.assertTrue((setup_ui.state_directory() / "welcome-complete").is_file())

    def test_first_boot_can_open_agent_guide_only_by_choice(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, XDG_STATE_HOME=tmp), \
                patch.object(setup_ui.QProcess, "startDetached", return_value=(True, 123)) as launch:
            window = setup_ui.SetupWindow(True)
            self.assertFalse(window.first_agent.isChecked())
            window.first_agent.setChecked(True)
            window.next.click()
            launch.assert_called_once_with("/usr/local/bin/kazeni-mission", ["--open", "setup"])
