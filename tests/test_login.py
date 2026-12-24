"""Drive the packaged greeter against a disposable greetd protocol peer."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

try:
    from desktop.session import login
    from PySide6.QtNetwork import QLocalServer
    from PySide6.QtTest import QTest
except ModuleNotFoundError as e:
    if e.name != 'PySide6':
        raise
    login = None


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
        self.addCleanup(self.window.close)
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
        with patch.object(login, "QProcess") as process:
            self.window.off.click()
            QTest.keyClick(self.window, login.Qt.Key_Escape)
            self.window.off.click()
            process.startDetached.assert_not_called()
            self.window.off.click()
            process.startDetached.assert_called_once_with("/usr/bin/systemctl", ["poweroff"])

    def test_bad_frame_disables_input(self):
        self.peer.write(login.HEADER.pack(100000))
        self.peer.flush()
        self.app.processEvents()
        self.assertFalse(self.window.field.isEnabled())
        self.assertFalse(self.started)
