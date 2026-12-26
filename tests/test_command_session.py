"""Command Centre session detail: conversation, replies, live desktop and isolation between sessions."""
import base64
import os
import threading
import time
import unittest

from kazeni import studio_api, studio_ops

try:
    from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
    from PySide6.QtTest import QTest
    from kazeni.command_session import Bubble, SessionPanel, decode_frame
    from kazeni.mission_ui import application
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    W = None

A, B = "a" * 24, "b" * 24
TURN, TURN2 = "1" * 32, "2" * 32
SPECS = studio_api.load_specs(studio_ops)


def chat(state="question", turn=TURN, events=None, **extra):
    return dict(dict(state=state, step=3, limit=16, turn=turn, question="Which branch?", queued=False,
                     events=events if events is not None else [
                         dict(kind="message", text="Looking at the tests"),
                         dict(kind="question", text="Which branch?")],
                     prompt="Fix the tests"), **extra)


def png(width=32, height=20, color="#92d8bd"):
    image = G.QImage(width, height, G.QImage.Format_RGB32)
    image.fill(G.QColor(color))
    data = C.QByteArray()
    buffer = C.QBuffer(data)
    buffer.open(C.QIODevice.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(data)


def frame(captured, **kw):
    return dict(pending=False, captured_at=captured, mime_type="image/png",
                data=base64.b64encode(png(**kw)).decode())


class FakeService:
    """Mimics studio_api.Service: .specs, .permitted and .call(name, arguments) -> (result, text)."""

    def __init__(self, results=None, *, allow=None, write=True, session=None):
        names = allow if allow is not None else ("conversation", "reply", "preview")
        self.specs = {}
        for name in names:
            spec = dict(SPECS[name], required=dict(SPECS[name]["required"]))
            if session:
                spec["required"]["session"] = dict(spec["required"]["session"], pattern=f"^{session}$")
            self.specs[name] = spec
        self.write = write
        self.results = dict(results or {})
        self.calls = []
        self.lock = threading.Lock()
        self.gates = {}

    def permitted(self, name):
        return self.write or not self.specs[name]["write"]

    def call(self, name, arguments):
        with self.lock:
            self.calls.append((name, dict(arguments)))
        gate = self.gates.get(name)
        if gate is not None:
            gate.wait(5)
        result = self.results.get(name)
        if callable(result):
            result = result(arguments)
        if isinstance(result, Exception):
            raise result
        return result, ""

    def names(self):
        with self.lock:
            return [name for name, _ in self.calls]


@unittest.skipIf(W is None, "Install PySide6 for Mission Control")
class SessionPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        self.window = W.QWidget()
        layout = W.QVBoxLayout(self.window)
        layout.setContentsMargins(0, 0, 0, 0)
        self.panel = SessionPanel(self.window)
        layout.addWidget(self.panel)
        self.window.resize(800, 545)
        self.window.show()
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.panel.shutdown)

    def settle(self, predicate=lambda: True, timeout=3.0):
        deadline = time.monotonic() + timeout
        while not (not self.panel.jobs and predicate()):
            self.assertLess(time.monotonic(), deadline, "Timed out waiting for the session panel")
            QTest.qWait(10)
        QTest.qWait(20)

    def bubbles(self):
        return [w for w in self.panel.thread.widget().findChildren(Bubble) if not w.isHidden()]

    def test_conversation_is_plain_text_and_reads_do_not_write(self):
        service = FakeService({"conversation": chat(events=[dict(kind="message", text="<b>bold</b><img src=x>")])})
        self.panel.set_session(service, A)
        self.settle(lambda: self.panel.chat is not None)
        self.panel.refresh()
        self.settle()
        texts = [b.body.text() for b in self.bubbles()]
        self.assertEqual(texts, ["Fix the tests", "<b>bold</b><img src=x>"])
        self.assertTrue(all(b.body.textFormat() == C.Qt.PlainText for b in self.bubbles()))
        self.assertEqual(self.panel.state.text(), "Needs your reply")
        self.assertEqual(set(service.names()), {"conversation"})
        self.assertFalse(self.panel.send.isEnabled())

    def test_reply_targets_the_exact_turn_and_signals_change(self):
        service = FakeService({"conversation": chat(), "reply": dict(queued=True)})
        changed = []
        self.panel.changed.connect(lambda: changed.append(True))
        self.panel.set_session(service, A)
        self.settle(lambda: self.panel.chat is not None)
        self.assertIn(TURN[:8], self.panel.target.text())
        self.panel.entry.setPlainText("  Use main  ")
        self.assertTrue(self.panel.send.isEnabled())
        service.results["conversation"] = chat(turn=None, queued=True)
        self.panel.send.click()
        self.settle(lambda: changed)
        self.assertIn(("reply", dict(session=A, turn=TURN, text="Use main")), service.calls)
        self.assertEqual(self.panel.entry.toPlainText(), "")
        self.assertEqual(changed, [True])
        self.settle(lambda: self.panel.chat["queued"])
        self.assertFalse(self.panel.send.isEnabled())
        self.panel.entry.setPlainText("Again")
        self.assertFalse(self.panel.send.isEnabled())

    def test_reply_rejected_keeps_draft(self):
        service = FakeService({"conversation": chat(), "reply": ValueError("Choose the current chat turn")})
        self.panel.set_session(service, A)
        self.settle(lambda: self.panel.chat is not None)
        self.panel.entry.setPlainText("Keep me")
        self.panel.submit()
        self.settle(lambda: "reply" in service.names())
        self.assertEqual(self.panel.entry.toPlainText(), "Keep me")
        self.assertIn("Not sent", self.panel.hint.text())
        self.assertTrue(self.panel.send.isEnabled())

    def test_drafts_survive_same_session_and_never_cross_sessions(self):
        service = FakeService({"conversation": chat()})
        self.panel.set_session(service, A)
        self.settle(lambda: self.panel.chat is not None)
        self.panel.entry.setPlainText("draft for A")
        self.panel.set_session(service, A)
        self.assertEqual(self.panel.entry.toPlainText(), "draft for A")
        self.panel.set_session(FakeService({"conversation": chat()}), A)
        self.assertEqual(self.panel.entry.toPlainText(), "draft for A")
        self.panel.set_session(service, B)
        self.assertEqual(self.panel.entry.toPlainText(), "")
        self.panel.set_session(service, A, worker="desk")
        self.assertEqual(self.panel.entry.toPlainText(), "")
        self.panel.set_session(service, A)
        self.assertEqual(self.panel.entry.toPlainText(), "draft for A")
        self.panel.clear()
        self.assertEqual(self.panel.entry.toPlainText(), "")
        self.assertTrue(self.panel.composer.isHidden())
        self.settle()

    def test_late_results_after_selection_change_are_discarded(self):
        slow = FakeService({"conversation": chat(events=[dict(kind="message", text="from A")]),
                            "preview": frame(time.time())})
        slow.gates["conversation"] = gate = threading.Event()
        self.panel.set_session(slow, A)
        fast = FakeService({"conversation": chat(state="working", turn=None,
                                                 events=[dict(kind="message", text="from B")])})
        self.panel.set_session(fast, B)
        self.settle(lambda: self.panel.chat is not None)
        gate.set()
        QTest.qWait(150)
        self.assertEqual([b.body.text() for b in self.bubbles()], ["Fix the tests", "from B"])
        self.assertEqual(self.panel.state.text(), "Working")

    def test_non_chat_session_shows_empty_state_and_stops_polling(self):
        service = FakeService({"conversation": ValueError("Conversation unavailable")})
        self.panel.set_session(service, A)
        self.settle(lambda: self.panel.chat_note)
        self.assertIn("No conversation", self.panel.empty.text())
        self.assertTrue(self.panel.composer.isHidden())
        self.assertFalse(self.panel.chat_timer.isActive())
        self.assertTrue(self.panel.error.isHidden())

    def test_restricted_grant_hides_reply_and_desktop(self):
        service = FakeService({"conversation": chat()}, allow=("conversation",))
        self.panel.set_session(service, A)
        self.settle(lambda: self.panel.chat is not None)
        self.assertTrue(self.panel.composer.isHidden())
        self.assertIn("Read-only", self.panel.notice.text())
        self.assertFalse(self.panel.watch_button.isEnabled())
        self.assertEqual(self.panel.desk_state.text(), "Unavailable")

        readonly = FakeService({"conversation": chat()}, write=False)
        self.panel.set_session(readonly, B)
        self.settle(lambda: self.panel.chat is not None)
        self.assertTrue(self.panel.composer.isHidden())

        single = FakeService({"conversation": chat()}, session=B)
        self.panel.set_session(single, A, worker="desk")
        self.settle()
        self.assertEqual(single.calls, [])
        self.assertIn("does not include", self.panel.empty.text())

    def test_permission_error_and_invalid_worker_reply(self):
        service = FakeService({"conversation": PermissionError("The worker refused this Studio operation")})
        self.panel.set_session(service, A, worker="desk")
        self.settle(lambda: self.panel.chat_note)
        self.assertIn("does not allow", self.panel.empty.text())
        bad = FakeService({"conversation": dict(state="<script>", step=1, limit=2, events=[])})
        self.panel.set_session(bad, B, worker="desk")
        self.settle(lambda: self.panel.chat_note)
        self.assertIn("invalid conversation", self.panel.empty.text())

    def test_transient_error_keeps_history(self):
        service = FakeService({"conversation": chat()})
        self.panel.set_session(service, A)
        self.settle(lambda: self.panel.chat is not None)
        service.results["conversation"] = OSError("connection reset")
        self.panel.refresh()
        self.settle(lambda: not self.panel.error.isHidden())
        self.assertIn("Could not reach", self.panel.error.text())
        self.assertEqual(len(self.bubbles()), 3)

    def test_desktop_is_opt_in_and_pauses_when_hidden(self):
        service = FakeService({"conversation": chat(), "preview": lambda _: frame(time.time())})
        self.panel.set_session(service, A)
        self.settle(lambda: self.panel.chat is not None)
        self.assertNotIn("preview", service.names())
        self.assertTrue(self.panel.screen.isHidden())
        self.panel.watch_button.click()
        self.settle(lambda: not self.panel.screen.image.isNull())
        self.assertEqual(self.panel.desk_state.text(), "Live · Read-only")
        self.assertTrue(self.panel.frame_timer.isActive())
        self.assertEqual(self.panel.split.direction(), W.QBoxLayout.LeftToRight)
        self.window.hide()
        self.assertFalse(self.panel.frame_timer.isActive())
        self.assertFalse(self.panel.chat_timer.isActive())
        self.window.show()
        self.assertTrue(self.panel.frame_timer.isActive())
        self.panel.pause_button.click()
        self.assertFalse(self.panel.frame_timer.isActive())
        self.assertIn("Paused", self.panel.desk_state.text())
        self.panel.pause_button.click()
        self.settle()

        # A new session starts with the desktop off and without the previous frame.
        self.panel.set_session(service, B)
        self.assertTrue(self.panel.screen.image.isNull())
        self.assertFalse(self.panel.watch_button.isChecked())
        self.assertFalse(self.panel.frame_timer.isActive())
        self.settle()
        before = service.names().count("preview")
        self.panel.set_session(service, A)
        self.assertTrue(self.panel.watch_button.isChecked())
        self.assertTrue(self.panel.screen.image.isNull())
        self.settle(lambda: service.names().count("preview") > before)
        self.panel.watch_button.click()
        self.assertTrue(self.panel.screen.image.isNull())
        self.assertFalse(self.panel.frame_timer.isActive())
        self.settle()

    def test_frames_from_old_session_and_stale_frames_are_ignored(self):
        now = time.time()
        slow = FakeService({"conversation": chat(), "preview": frame(now, color="#ff0000")})
        self.panel.set_session(slow, A)
        self.panel.watch_button.click()
        self.settle(lambda: not self.panel.screen.image.isNull())
        slow.results["preview"] = frame(now - 5, color="#0000ff")
        self.panel.poll_frame()
        self.settle()
        self.assertEqual(self.panel.screen.image.pixelColor(1, 1), G.QColor("#ff0000"))

        slow.gates["preview"] = gate = threading.Event()
        slow.results["preview"] = frame(now + 5, color="#00ff00")
        self.panel.poll_frame()
        other = FakeService({"conversation": chat(), "preview": dict(pending=True)})
        self.panel.set_session(other, B)
        self.panel.watch_button.click()
        gate.set()
        self.settle(lambda: "preview" in other.names())
        QTest.qWait(100)
        self.assertTrue(self.panel.screen.image.isNull())
        self.assertIn("Waiting", self.panel.desk_state.text())

    def test_desktop_errors(self):
        service = FakeService({"conversation": chat(),
                               "preview": ValueError("Choose a running coding desktop.")})
        self.panel.set_session(service, A)
        self.panel.watch_button.click()
        self.settle(lambda: self.panel.frame_error)
        self.assertIn("while the coding VM is running", self.panel.screen.message)
        self.assertEqual(self.panel.frame_timer.interval(), 5000)
        service.results["preview"] = PermissionError("refused")
        self.panel.poll_frame()
        self.settle(lambda: not self.panel.can_preview)
        self.assertFalse(self.panel.watch_button.isEnabled())
        self.assertFalse(self.panel.frame_timer.isActive())

    def test_decode_frame_rejects_untrusted_payloads(self):
        good = frame(10.0)
        self.assertEqual(decode_frame(good)[1].width(), 32)
        self.assertIsNone(decode_frame(dict(pending=True)))
        for bad in (dict(good, mime_type="image/svg+xml"), dict(good, data="not base64!"),
                    dict(good, data=base64.b64encode(b"GIF89a....").decode()), dict(good, captured_at="now"),
                    dict(good, pending="no"), dict(good, data="A" * (8 * 1024 * 1024)), "frame"):
            with self.assertRaises(ValueError):
                decode_frame(bad)
        with self.assertRaises(ValueError):
            decode_frame(frame(10.0, width=9000, height=4))

    def test_layout_fits_target_sizes(self):
        service = FakeService({"conversation": chat(), "preview": lambda _: frame(time.time())})
        self.panel.set_session(service, A)
        self.panel.watch_button.click()
        self.settle(lambda: not self.panel.screen.image.isNull())
        for width, height, direction in ((800, 545, W.QBoxLayout.LeftToRight),
                                         (630, 460, W.QBoxLayout.TopToBottom)):
            self.window.resize(width, height)
            # Both scroll bars can show for a few milliseconds before the layout settles.
            stacked = direction == W.QBoxLayout.TopToBottom
            self.settle(lambda: self.panel.scroll.verticalScrollBar().isVisible() == stacked
                        and not self.panel.scroll.horizontalScrollBar().isVisible(), 10)
            self.assertEqual(self.panel.split.direction(), direction)
            self.assertLessEqual(self.panel.body.minimumSizeHint().width(), width)
            self.assertFalse(self.panel.scroll.horizontalScrollBar().isVisible())
        self.assertGreater(self.panel.body.minimumSizeHint().height(), 460)
        self.assertTrue(self.panel.scroll.verticalScrollBar().isVisible())
        self.window.resize(800, 545)
        self.settle(lambda: self.panel.body.minimumSizeHint().height() <= 545, 10)
        self.assertLessEqual(self.panel.body.minimumSizeHint().height(), 545)
        self.settle()

    def test_shutdown_stops_work_and_ignores_late_results(self):
        service = FakeService({"conversation": chat()})
        service.gates["conversation"] = gate = threading.Event()
        self.panel.set_session(service, A)
        self.panel.shutdown()
        gate.set()
        QTest.qWait(150)
        self.assertIsNone(self.panel.chat)
        self.assertFalse(self.panel.chat_timer.isActive())
        self.assertFalse(self.panel.frame_timer.isActive())
        self.panel.refresh()
        QTest.qWait(50)
        self.assertEqual(service.names(), ["conversation"])

    def test_rejects_invalid_session_ids(self):
        with self.assertRaises(ValueError):
            self.panel.set_session(FakeService(), "c" * 32)
        with self.assertRaises(ValueError):
            self.panel.set_session(None, A)


if __name__ == "__main__":
    unittest.main()
