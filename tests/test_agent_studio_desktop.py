"""Agent Studio guest desktop: opt-in frames, reviewed takeover, guarded input and release on every exit."""
import base64
import gc
import os
import threading
import time
import unittest

from kazeni import studio_api, studio_ops

try:
    from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from shiboken6 import isValid
    from kazeni.agent_studio_desktop import DesktopPanel, key_action, read_status
    from kazeni.mission_ui import application
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    W = None

A, B = "a" * 24, "b" * 24
CONTROL, CONTROL2 = "c" * 32, "d" * 32
TOKEN, TOKEN2 = "e" * 64, "f" * 64
SPECS = studio_api.load_specs(studio_ops)
ALL = ("preview", "desktop_status", "desktop_take", "desktop_release", "desktop_key", "desktop_type",
       "desktop_click")


def status(token=TOKEN, state="running", controlled=False, **extra):
    return dict(dict(id=A, state=state, paused=False, pending_package=None, started_at=time.time() - 60,
                     suspended_at=None, resumed_at=None, expires_at=time.time() + 3600, controlled=controlled,
                     token=token), **extra)


def png(width=200, height=100):
    image = G.QImage(width, height, G.QImage.Format_RGB32)
    image.fill(G.QColor("#92d8bd"))
    data = C.QByteArray()
    buffer = C.QBuffer(data)
    buffer.open(C.QIODevice.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(data)


def frame(captured=None, **kw):
    return dict(pending=False, captured_at=captured or time.time(), mime_type="image/png",
                data=base64.b64encode(png(**kw)).decode())


class FakeService:
    """Mimics studio_api.Service: .specs, .permitted and .call(name, arguments) -> (result, text)."""

    def __init__(self, results=None, *, allow=ALL, write=True, private=True):
        self.specs = {name: dict(SPECS[name], required=dict(SPECS[name]["required"])) for name in allow}
        self.write, self.private = write, private
        self.results = dict(dict(preview=lambda a: frame(), desktop_status=status(),
                                 desktop_take=dict(control=CONTROL), desktop_release=dict(ok=True),
                                 desktop_key=dict(ok=True), desktop_type=dict(ok=True),
                                 desktop_click=dict(ok=True)), **(results or {}))
        self.calls = []
        self.lock = threading.Lock()
        self.gates = {}

    def permitted(self, name):
        spec = self.specs[name]
        return (self.write or not spec["write"]) and (self.private or not spec["private"])

    def call(self, name, arguments):
        if not self.permitted(name):
            raise PermissionError(f"Studio operation {name} requires --allow-write")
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

    def named(self, name):
        with self.lock:
            return [args for op, args in self.calls if op == name]


class PureTests(unittest.TestCase):
    @unittest.skipIf(W is None, "Install PySide6 for Mission Control")
    def test_status_is_allowlisted(self):
        view = read_status(status(extra="<b>x</b>"))
        self.assertEqual(view["token"], TOKEN)
        self.assertNotIn("extra", view)
        for bad in (None, [], status(token="x"), status(controlled="no"), dict(status(), state=3)):
            with self.assertRaises(ValueError):
                read_status(bad)

    @unittest.skipIf(W is None, "Install PySide6 for Mission Control")
    def test_key_translation_uses_the_guest_vocabulary(self):
        M = Qt.KeyboardModifier
        self.assertEqual(key_action(Qt.Key_T, M.ControlModifier | M.AltModifier, "\x14"), ("key", "ctrl+alt+t"))
        self.assertEqual(key_action(Qt.Key_A, M.NoModifier, "a"), ("type", "a"))
        self.assertEqual(key_action(Qt.Key_A, M.ShiftModifier, "A"), ("type", "A"))
        self.assertEqual(key_action(Qt.Key_Space, M.NoModifier, " "), ("type", " "))
        self.assertEqual(key_action(Qt.Key_Return, M.NoModifier, "\r"), ("key", "ret"))
        self.assertEqual(key_action(Qt.Key_Backtab, M.ShiftModifier, ""), ("key", "shift+tab"))
        self.assertEqual(key_action(Qt.Key_F5, M.NoModifier, ""), ("key", "f5"))
        self.assertEqual(key_action(Qt.Key_Return, M.MetaModifier, ""), ("key", "super+ret"))
        self.assertIsNone(key_action(Qt.Key_Control, M.ControlModifier, ""))
        self.assertIsNone(key_action(Qt.Key_Eacute, M.NoModifier, "é"))
        self.assertIsNone(key_action(Qt.Key_Slash, M.ControlModifier, "/"))


@unittest.skipIf(W is None, "Install PySide6 for Mission Control")
class DesktopPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        self.service = FakeService()
        self.window = W.QWidget()
        layout = W.QVBoxLayout(self.window)
        layout.setContentsMargins(0, 0, 0, 0)
        self.panel = DesktopPanel(self.window, self.service)
        layout.addWidget(self.panel)
        self.window.resize(490, 500)
        self.window.show()
        self.addCleanup(lambda: isValid(self.window) and self.window.deleteLater())
        self.addCleanup(self.panel.shutdown)

    def settle(self, predicate=lambda: True, timeout=3.0):
        deadline = time.monotonic() + timeout
        while not (not self.panel.jobs and not self.panel.pending and predicate()):
            self.assertLess(time.monotonic(), deadline, "Timed out waiting for the desktop panel")
            QTest.qWait(10)
        QTest.qWait(20)

    def watch(self, session=A):
        self.panel.set_session(session)
        self.panel.watch_button.click()
        self.settle(lambda: self.panel.seen())

    def take(self, session=A):
        self.watch(session)
        self.assertTrue(self.panel.take_button.isEnabled())
        taken = len(self.service.named("desktop_take"))
        self.panel.take_button.click()
        self.settle(lambda: self.panel.review is not None)
        self.assertTrue(self.panel.review_box.isVisible())
        self.assertEqual(len(self.service.named("desktop_take")), taken)
        self.panel.confirm_button.click()
        self.settle(lambda: self.panel.control is not None)

    def test_fits_the_studio_column(self):
        hint = self.panel.minimumSizeHint()
        self.assertLessEqual(hint.width(), 355)
        self.assertLessEqual(hint.height(), 380)
        self.window.resize(355, 380)
        self.watch()
        QTest.qWait(30)
        self.assertLessEqual(self.panel.body.minimumSizeHint().width(), self.panel.scroll.viewport().width())
        self.assertFalse(self.panel.findChildren(W.QLabel, "title"))

    def test_session_ids_are_checked_and_the_same_id_does_not_reset(self):
        for bad in ("A" * 24, "a" * 23, 5, "a" * 32):
            with self.assertRaises(ValueError):
                self.panel.set_session(bad)
        self.watch()
        generation, calls = self.panel.generation, len(self.service.calls)
        self.panel.set_session(A)
        self.assertEqual(self.panel.generation, generation)
        self.assertTrue(self.panel.watching)
        self.assertEqual(len(self.service.calls), calls)
        self.panel.set_session(None)
        self.assertIsNone(self.panel.session)
        self.assertFalse(self.panel.watching)
        self.assertEqual(self.panel.state_label.text(), "No session")

    def test_frames_are_opt_in_and_reads_never_write(self):
        self.panel.set_session(A)
        self.settle(lambda: self.panel.status is not None)
        self.assertFalse(self.service.named("preview"))
        self.assertEqual(self.panel.state_label.text(), "Running")
        self.assertFalse(self.panel.take_button.isEnabled())
        self.panel.watch_button.click()
        self.settle(lambda: self.panel.seen())
        self.assertEqual(self.panel.screen.image.width(), 200)
        self.assertTrue(self.panel.property("live"))
        written = {name for name, _ in self.service.calls} - {"preview", "desktop_status"}
        self.assertEqual(written, set())
        self.panel.watch_button.click()
        self.assertTrue(self.panel.screen.image.isNull())
        self.assertFalse(self.panel.frame_timer.isActive())

    def test_reviewed_takeover_then_mapped_click_keys_text_and_release(self):
        self.take()
        self.assertEqual(self.service.named("desktop_take"), [dict(session=A, reviewed=TOKEN)])
        self.assertTrue(self.panel.property("controlled"))
        self.assertTrue(self.panel.release_button.isVisible())
        self.assertFalse(self.panel.take_button.isVisible())
        screen = self.panel.screen
        bounds = screen.image_rect()
        # The 2:1 frame is letterboxed; a click at its centre maps to the desktop centre.
        self.assertAlmostEqual(bounds.width() / bounds.height(), 2.0, delta=0.05)
        QTest.mouseClick(screen, Qt.LeftButton, Qt.NoModifier, bounds.center())
        QTest.mouseClick(screen, Qt.LeftButton, Qt.NoModifier, C.QPoint(bounds.right() - 1, bounds.bottom() - 1))
        QTest.mouseClick(screen, Qt.LeftButton, Qt.NoModifier, C.QPoint(bounds.center().x(), bounds.top() - 3))
        self.settle(lambda: len(self.service.named("desktop_click")) == 2)
        (first, last) = self.service.named("desktop_click")
        self.assertEqual(first["control"], CONTROL)
        self.assertLessEqual(abs(first["x"] - 100), 1)
        self.assertLessEqual(abs(first["y"] - 50), 1)
        self.assertTrue(198 <= last["x"] <= 199 and 98 <= last["y"] <= 99)
        self.panel.type_entry.setText("Hello, world!")
        self.panel.type_button.click()
        self.panel.key_entry.setText("Ctrl+Alt+T")
        self.panel.key_button.click()
        self.panel.quick_buttons["esc"].click()
        self.settle(lambda: len(self.service.named("desktop_key")) == 2)
        self.assertEqual(self.service.named("desktop_type"), [dict(session=A, control=CONTROL, text="Hello, world!")])
        self.assertEqual([a["key"] for a in self.service.named("desktop_key")], ["ctrl+alt+t", "esc"])
        screen.setFocus()
        QTest.keyClicks(screen, "ok")
        QTest.keyClick(screen, Qt.Key_L, Qt.ControlModifier)
        self.settle(lambda: len(self.service.named("desktop_key")) == 3)
        self.assertIn("ctrl+l", [a["key"] for a in self.service.named("desktop_key")])
        self.assertEqual("".join(a["text"] for a in self.service.named("desktop_type")[1:]), "ok")
        self.panel.release_button.click()
        self.settle()
        self.assertEqual(self.service.named("desktop_release"), [dict(session=A, control=CONTROL)])
        self.assertIsNone(self.panel.control)
        self.assertFalse(self.panel.type_button.isEnabled())

    def test_input_is_never_sent_unseen_or_without_control(self):
        self.watch()
        self.assertFalse(self.panel.send_click(5, 5))
        self.assertFalse(self.panel.type_entry.isEnabled())
        QTest.mouseClick(self.panel.screen, Qt.LeftButton, Qt.NoModifier, self.panel.screen.image_rect().center())
        self.panel.send_key("esc")
        self.settle()
        self.service.results["preview"] = dict(pending=True)
        self.panel.take_button.click()
        self.settle(lambda: self.panel.review is not None)
        self.panel.confirm_button.click()
        self.settle(lambda: self.panel.control is not None)
        # The latest frame becomes stale: input stops without releasing control.
        self.panel.frame_at = time.time() - 60
        self.panel.render()
        self.assertFalse(self.panel.input_ready())
        self.assertFalse(self.panel.send_click(5, 5))
        self.assertFalse(self.panel.send_text("x"))
        self.assertFalse(self.panel.type_button.isEnabled())
        self.settle()
        for op in ("desktop_click", "desktop_key", "desktop_type"):
            self.assertEqual(self.service.named(op), [], op)

    def test_take_needs_a_live_frame_review_and_cancel_sends_nothing(self):
        self.panel.set_session(A)
        self.settle()
        self.panel.request_take()
        self.settle()
        self.assertFalse(self.service.named("desktop_take"))
        self.assertIn("Watch", self.panel.note.text())
        self.watch()
        self.panel.take_button.click()
        self.settle(lambda: self.panel.review is not None)
        self.assertIn("60 s", self.panel.review_text.text())
        self.panel.cancel_button.click()
        self.assertFalse(self.panel.review_box.isVisible())
        self.service.results["desktop_status"] = status(controlled=True)
        self.panel.take_button.click()
        self.settle()
        self.assertIsNone(self.panel.review)
        self.assertIn("Another operator", self.panel.note.text())
        self.assertFalse(self.service.named("desktop_take"))

    def test_read_only_connection_cannot_take(self):
        self.service.write = False
        self.watch()
        self.assertFalse(self.panel.take_button.isEnabled())
        self.assertIn("Read-only connection", self.panel.note.text())
        self.panel.request_take()
        self.settle()
        self.assertFalse(self.service.named("desktop_take"))

    def test_hide_releases(self):
        self.take()
        self.window.hide()
        self.settle(lambda: self.service.named("desktop_release"))
        self.assertEqual(self.service.named("desktop_release"), [dict(session=A, control=CONTROL)])
        self.assertIsNone(self.panel.control)
        self.assertFalse(self.panel.frame_timer.isActive())

    def test_minimise_releases(self):
        self.take()
        self.window.showMinimized()
        self.window.setWindowState(Qt.WindowMinimized)
        C.QCoreApplication.sendEvent(self.window, C.QEvent(C.QEvent.WindowStateChange))
        self.settle(lambda: self.service.named("desktop_release"))
        self.assertIsNone(self.panel.control)

    def test_session_switch_and_shutdown_release_the_old_lease(self):
        self.take()
        self.panel.set_session(B)
        self.settle(lambda: self.service.named("desktop_release"))
        self.assertEqual(self.service.named("desktop_release"), [dict(session=A, control=CONTROL)])
        self.assertFalse(self.panel.watching)
        self.service.results["desktop_take"] = dict(control=CONTROL2)
        self.take(B)
        self.panel.shutdown()
        self.settle(lambda: len(self.service.named("desktop_release")) == 2)
        self.assertEqual(self.service.named("desktop_release")[1], dict(session=B, control=CONTROL2))
        self.assertEqual(self.panel.state_label.text(), "Closed")

    def test_late_take_after_session_switch_is_released(self):
        self.watch()
        gate = self.service.gates["desktop_take"] = threading.Event()
        self.panel.take_button.click()
        self.settle(lambda: self.panel.review is not None)
        self.panel.confirm_button.click()
        QTest.qWait(30)
        self.panel.set_session(B)
        gate.set()
        self.settle(lambda: self.service.named("desktop_release"))
        self.assertEqual(self.service.named("desktop_release"), [dict(session=A, control=CONTROL)])
        self.assertIsNone(self.panel.control)

    def test_late_take_after_the_panel_is_gone_is_released_by_the_worker(self):
        self.watch()
        gate = self.service.gates["desktop_take"] = threading.Event()
        self.panel.take_button.click()
        self.settle(lambda: self.panel.review is not None)
        self.panel.confirm_button.click()
        QTest.qWait(30)
        self.panel.shutdown()
        self.window.deleteLater()
        QTest.qWait(30)
        gc.collect()
        gate.set()
        deadline = time.monotonic() + 3
        while not self.service.named("desktop_release"):
            self.assertLess(time.monotonic(), deadline)
            QTest.qWait(10)
        self.assertEqual(self.service.named("desktop_release"), [dict(session=A, control=CONTROL)])

    def test_late_take_while_hidden_is_released(self):
        self.watch()
        gate = self.service.gates["desktop_take"] = threading.Event()
        self.panel.take_button.click()
        self.settle(lambda: self.panel.review is not None)
        self.panel.confirm_button.click()
        QTest.qWait(30)
        self.window.hide()
        QTest.qWait(30)
        gate.set()
        self.settle(lambda: self.service.named("desktop_release"))
        self.assertIsNone(self.panel.control)

    def test_lost_lease_drops_control_and_stale_results_are_ignored(self):
        self.take()
        self.service.results["desktop_click"] = ValueError("Take control of this desktop again.")
        self.assertTrue(self.panel.send_click(3, 4))
        self.settle(lambda: self.panel.control is None)
        self.assertIn("Control ended", self.panel.note.text())
        # A slow frame from the previous session must not appear in the next one.
        gate = self.service.gates["preview"] = threading.Event()
        self.panel.frame_at = 0
        self.panel.jobs.pop("frame", None)
        self.panel.poll_frame()
        self.panel.set_session(B)
        gate.set()
        self.settle()
        self.assertTrue(self.panel.screen.image.isNull())

    def test_control_expires_locally_after_idle(self):
        self.take()
        self.panel.control_until = time.monotonic() - 1
        self.panel._tick()
        self.settle(lambda: self.service.named("desktop_release"))
        self.assertIsNone(self.panel.control)
        self.assertIn("minute", self.panel.note.text())


if __name__ == "__main__":
    unittest.main()
