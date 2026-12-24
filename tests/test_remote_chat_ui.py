"""Qt conversation refresh, plain-text rendering and send error recovery."""
import os
import threading
import unittest
from unittest.mock import patch

from kazeni import agent_dispatch

try:
    from PySide6.QtTest import QTest
    from kazeni.mission_ui import application
    from kazeni.remote_chat_dialog import RemoteChatDialog
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    RemoteChatDialog = None


@unittest.skipIf(RemoteChatDialog is None, "Install PySide6 to run Mission Control")
class ChatDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def settle(self, dialog):
        for _ in range(250):
            QTest.qWait(20)
            if dialog.job is None:
                return
        self.fail("Conversation request did not finish")

    def test_async_plain_text_and_failed_send_keeps_draft(self):
        turn = "c" * 32
        question = "<img src='http://example.invalid/'> Which branch?"
        data = dict(state="question", step=1, limit=3, turn=turn, question=question, queued=False,
                    events=[dict(kind="question", text=question)])
        qt_thread = threading.get_ident()
        background_threads = []

        def state(*_args):
            background_threads.append(threading.get_ident())
            return data

        dialog = RemoteChatDialog(None, object(), "a" * 32)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        with (patch.object(agent_dispatch, "chat_state", side_effect=state),
              patch.object(agent_dispatch, "chat_send", side_effect=OSError("Worker disconnected")) as send):
            dialog.show()
            self.settle(dialog)
            self.assertTrue(background_threads)
            self.assertNotEqual(background_threads[0], qt_thread)
            self.assertIn(question, dialog.thread.toPlainText())
            self.assertIn("Waiting for your reply", dialog.status.text())
            dialog.entry.setPlainText("Use main")
            self.assertTrue(dialog.send_button.isEnabled())
            dialog.send_button.click()
            self.settle(dialog)
            send.assert_called_once_with(dialog.mission, dialog.dispatch_id, "Use main", question_id=turn)
            self.assertEqual(dialog.entry.toPlainText(), "Use main")
            self.assertIn("Worker disconnected", dialog.note.text())
            self.assertTrue(dialog.send_button.isEnabled())

            data.update(state="finished", turn=None, question="")
            dialog.refresh()
            self.settle(dialog)
            self.assertFalse(dialog.send_button.isEnabled())
            self.assertFalse(dialog.timer.isActive())
