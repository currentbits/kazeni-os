"""Drive the packaged greeter against a disposable greetd protocol peer."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tests.qt_cleanup import close_window

try:
    from desktop.session import login
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtNetwork import QLocalServer
    from PySide6.QtTest import QTest
except ModuleNotFoundError as e:
    if e.name != 'PySide6':
        raise
    login = None

SESSION = Path(__file__).resolve().parents[1] / "desktop/session"
EVDEV = Path("/usr/share/X11/xkb/rules/evdev.lst")


@unittest.skipUnless(login, "Install PySide6 to run greeter tests")
class TestLogin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = login.QApplication.instance() or login.QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.server = QLocalServer()
        self.addCleanup(self.server.close)
        self.assertTrue(self.server.listen(temp.name + "/socket"))
        self.window = login.Greeter("tester", Path(__file__).resolve().parents[1] / "design/assets")
        self.addCleanup(close_window, self.window)
        self.window.resize(1280, 800)
        self.window.show()
        self.started = []
        self.window.authenticated.connect(lambda: self.started.append(True))
        self.window.channel.connectToServer(self.server.fullServerName())
        self.assertTrue(self.server.waitForNewConnection(1000))
        self.peer = self.server.nextPendingConnection()
        self.addCleanup(self.peer.close)
        self.app.processEvents()

    def request(self):
        self.app.processEvents()
        if not self.peer.bytesAvailable():
            self.assertTrue(self.peer.waitForReadyRead(500))
        data = bytes(self.peer.readAll())
        self.assertEqual(login.HEADER.unpack(data[:4])[0], len(data) - 4)
        return json.loads(data[4:])

    def reply(self, kind, **kwargs):
        data = json.dumps(dict(type=kind, **kwargs)).encode()
        packet = login.HEADER.pack(len(data)) + data
        # The socket may split the header or payload anywhere.
        for part in (packet[:2], packet[2:9], packet[9:]):
            self.peer.write(part)
            self.peer.flush()
            self.app.processEvents()

    def wait(self, done):
        for _ in range(500):
            if done():
                return
            QTest.qWait(10)
        self.fail("This took too long")

    def enter(self, text):
        self.window.field.setText(text)
        QTest.keyClick(self.window.field, login.Qt.Key_Return)

    def test_password_is_only_sent_for_secret_prompt_and_session_is_fixed(self):
        self.assertTrue(self.window.field.hasFocus())
        self.enter("example")
        self.assertEqual(self.request(), dict(type="create_session", username="tester"))
        self.assertEqual(self.window.field.text(), "")
        self.reply("auth_message", auth_message_type="info", auth_message="Notice")
        self.assertIsNone(self.request()["response"])
        self.reply("auth_message", auth_message_type="secret", auth_message="Password")
        self.assertEqual(self.request(), dict(type="post_auth_message_response", response="example"))
        self.reply("auth_message", auth_message_type="secret", auth_message="Next factor")
        self.assertEqual(self.window.field.echoMode(), login.QLineEdit.Password)
        self.enter("factor")
        self.assertEqual(self.request()["response"], "factor")
        self.reply("success")
        self.assertEqual(self.request(), dict(type="start_session", cmd=[login.START], env=[]))
        self.assertFalse(self.started)
        self.reply("success")
        self.assertTrue(self.started)

    def test_failed_authentication_and_switch(self):
        self.enter("incorrect")
        self.request()
        self.reply("error", error_type="auth_error", description="private error")
        self.assertEqual(self.request(), dict(type="cancel_session"))
        self.reply("success")
        self.assertNotIn("private", self.window.feedback.text())
        self.assertTrue(self.window.field.isEnabled())
        self.window.switch.click()
        self.assertEqual(self.window.field.echoMode(), login.QLineEdit.Normal)
        self.enter("another")
        self.assertEqual(self.window.field.echoMode(), login.QLineEdit.Password)
        self.enter("new password")
        self.assertEqual(self.request(), dict(type="create_session", username="another"))
        self.reply("auth_message", auth_message_type="visible", auth_message="Identifier")
        self.assertIsNone(self.window.pending)
        self.assertEqual(self.window.field.text(), "")
        self.assertFalse(self.started)

    def test_power_needs_two_clicks_and_escape_cancels(self):
        self.window.off.click()
        with patch.object(login, "SYSTEMCTL", "/bin/false"):
            QTest.keyClick(self.window, login.Qt.Key_Escape)
            self.window.off.click()
            self.assertIn("Press again", self.window.feedback.text())
            self.assertFalse(self.window.findChildren(login.QProcess))
            self.window.off.click()
            # The system refuses while packages change, and nobody may think that the button is broken.
            self.wait(lambda: "still busy" in self.window.feedback.text())
        with patch.object(login, "SYSTEMCTL", "/bin/true"):
            self.window.off.click()
            self.window.off.click()
            self.wait(lambda: not self.window.findChildren(login.QProcess))
            self.assertEqual(self.window.feedback.text(), "")

    def test_bad_frame_disables_input(self):
        self.peer.write(login.HEADER.pack(100000))
        self.peer.flush()
        self.app.processEvents()
        self.assertFalse(self.window.field.isEnabled())
        self.assertFalse(self.started)

    def press(self, symbol, text=""):
        event = QKeyEvent(login.QEvent.KeyPress, 0, login.Qt.NoModifier, 0, symbol, 0, text)
        self.app.sendEvent(self.window.windowHandle(), event)

    def test_one_layout_is_only_a_label(self):
        keyboard = self.window.keyboard
        self.assertEqual(keyboard.accessibleName(), "Keyboard layout: English (US)")
        self.assertIn("English (US)", keyboard.text())
        switched = []
        self.window.other_layout.connect(lambda: switched.append(True))
        QTest.mouseClick(keyboard, login.Qt.LeftButton)
        self.press(login.NEXT_GROUP)
        self.assertFalse(switched)
        self.assertEqual(self.window.layout_index, 0)

    def test_layout_follows_the_keys_and_a_click_asks_for_the_other_one(self):
        self.window.close()
        self.window = login.Greeter("tester", Path(__file__).resolve().parents[1] / "design/assets",
                                    ["English (US)", "Russian"])
        self.addCleanup(close_window, self.window)
        self.window.resize(1280, 800)
        self.window.show()
        self.app.processEvents()
        for symbol, text, expected in ((login.NEXT_GROUP, "", "Russian"), (login.NEXT_GROUP, "", "English (US)"),
                                       (0x6c6, "ф", "Russian"), (0x31, "1", "Russian"), (0x61, "a", "English (US)")):
            self.press(symbol, text)
            self.assertEqual(self.window.keyboard.accessibleName(), f"Keyboard layout: {expected}")
        switched = []
        self.window.other_layout.connect(lambda: switched.append(True))
        QTest.mouseClick(self.window.keyboard, login.Qt.LeftButton)
        self.assertEqual(switched, [True])
        # A restart in the middle of a sign-in would lose it.
        self.window.request = "create_session"
        self.window.change_layout()
        self.assertEqual(switched, [True])

    def test_layout_names_never_stop_the_sign_in(self):
        with patch.dict(sys.modules, setup_region=None):
            self.assertEqual(login.layout_names({"XKB_DEFAULT_LAYOUT": "us,ru", "XKB_DEFAULT_VARIANT": ",phonetic"}),
                             ["us", "ru:phonetic"])
        self.assertEqual(login.layout_names({}), ["English (US)"] if EVDEV.is_file() else ["us"])


class TestScripts(unittest.TestCase):
    """The two scripts around the sign-in, with a damaged configuration and stand-ins for the programs."""

    def run_script(self, name, config, original, program, body):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").write_bytes(config)
            text = (SESSION / name).read_text().replace(original, str(root / "config"))
            for path, content in (("/etc/kazeni-installed", ""),
                                  ("/usr/local/bin/kazeni-hardware", "echo accelerated"), (program, body)):
                stand_in = root / Path(path).name
                stand_in.write_text("#!/bin/sh\n" + content.replace("ROOT", tmp) + "\n")
                stand_in.chmod(0o755)
                text = text.replace(path, str(stand_in))
            return subprocess.run(["/bin/sh", "-c", text], capture_output=True, text=True, timeout=10,
                                  env={"PATH": "/usr/bin:/bin"}, check=False)

    def test_a_damaged_locale_file_does_not_stop_the_session(self):
        for config, expected in ((b'LANG="C.UTF-8\nLC_TIME=fr_FR.UTF-8', {"LANG=C.UTF-8", "LC_TIME=fr_FR.UTF-8"}),
                                 (b"LC_TIME='de_DE.UTF-8'\n$(touch x)\n((\nLC_A B=1\nLC_ALL=C\nLC_PAPER=$(id)\nPATH=/x\n",
                                  {"LANG=C.UTF-8", "LC_TIME=de_DE.UTF-8", "PATH=/usr/local/sbin:/usr/local/bin:/usr/bin"}),
                                 (b"\x00\xff\n", {"LANG=C.UTF-8"})):
            with self.subTest(config=config):
                result = self.run_script("start", config, "/etc/locale.conf", "/usr/bin/systemd-cat", "env")
                self.assertEqual(result.returncode, 0, result.stderr)
                lines = set(result.stdout.splitlines())
                self.assertLessEqual(expected, lines)
                self.assertFalse([line for line in lines if line.startswith(("LC_ALL", "LC_PAPER"))])

    def test_greeter_reads_a_damaged_keyboard_and_swaps_two_layouts(self):
        session = ('echo "$XKB_DEFAULT_LAYOUT/$XKB_DEFAULT_VARIANT/$XKB_DEFAULT_OPTIONS"\n'
                   "[ -e ROOT/again ] && exit 0\ntouch ROOT/again\nexit 10")
        for config, status, expected in (
            (b'XKBLAYOUT="us,ru\nXKBVARIANT=,phonetic\nXKBOPTIONS=grp:alt_shift_toggle\n((', 0,
             ["us,ru/,phonetic/grp:alt_shift_toggle", "ru,us/phonetic,/grp:alt_shift_toggle"]),
            (b"XKBLAYOUT=us,gr\nXKBVARIANT=\n", 0, ["us,gr//", "gr,us//"]),
            # Without a second layout the code means nothing, so the script tries software rendering.
            (b"XKBLAYOUT=$(id)\n", 0, ["us//", "us//"]),
        ):
            with self.subTest(config=config):
                result = self.run_script("greeter", config, "/etc/vconsole.conf", "/usr/bin/dbus-run-session", session)
                self.assertEqual((result.returncode, result.stdout.splitlines()), (status, expected), result.stderr)
