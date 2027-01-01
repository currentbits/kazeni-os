"""Standalone Studio split-desktop selection and control lifecycle."""
import os
import threading
import time
import unittest

from tests.qt_cleanup import delete_widget
from tests.test_agent_studio_desktop import A, B, FakeService, W, frame

if W is not None:
    from PySide6.QtTest import QTest
    from kazeni.mission_ui import application
    from kazeni.studio_split import SplitDesktops


def task(key, **overrides):
    return dict(dict(id=key, mode="coding", state="running", title="Guest " + key[:4]), **overrides)


@unittest.skipIf(W is None, "Install PySide6 for Mission Control")
class SplitDesktopsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        self.service = FakeService(dict(preview=lambda args: frame(width=200 if args["session"] == A else 300)))
        self.view = SplitDesktops(None, self.service)
        self.view.resize(900, 550)
        self.view.set_tasks([task(A), task(B), task("c" * 24, state="closed"), task("d" * 24, mode="report")])
        self.view.show()
        self.addCleanup(delete_widget, self.view)
        self.addCleanup(self.view.shutdown)
        self.left, self.right = self.view.panels

    def wait(self, predicate):
        deadline = time.monotonic() + 3
        while not predicate():
            self.assertLess(time.monotonic(), deadline, "Timed out waiting for split desktop operation")
            QTest.qWait(10)

    def choose_both(self):
        for picker, key in zip(self.view.pickers, (A, B)):
            picker.setCurrentIndex(picker.findData(key))

    def watch_both(self):
        self.choose_both()
        for panel in self.view.panels:
            panel.watch_button.click()
        self.wait(lambda: self.left.seen() and self.right.seen())

    def take_left(self):
        self.left.take_button.click()
        self.wait(lambda: self.left.review is not None)
        self.left.confirm_button.click()
        self.wait(lambda: self.left.control is not None)

    def test_select_independent_streams_and_resize(self):
        self.assertEqual(self.view.pickers[0].count(), 3)
        self.choose_both()
        self.assertEqual(self.view.pickers[0].findData(B), -1)
        self.assertEqual(self.view.pickers[1].findData(A), -1)
        self.assertFalse(self.service.named("preview"))
        opened = []
        self.view.open_session.connect(opened.append)
        self.view.chat_buttons[1].click()
        self.assertEqual(opened, [B])
        self.watch_both()
        self.assertEqual([panel.screen.image.width() for panel in self.view.panels], [200, 300])
        self.view.set_tasks([task(B), task(A, title="Updated")])
        self.assertTrue(all(panel.watching for panel in self.view.panels))
        before = self.view.splitter.sizes()[0]
        self.view.splitter.setSizes([530, 350])
        self.assertGreater(self.view.splitter.sizes()[0], before)
        self.assertEqual(self.view.size().width(), 900)

    def test_control_view_only_swap_and_hide(self):
        self.watch_both()
        self.right.request_take()
        self.assertFalse(self.right.can_take)
        self.assertFalse(self.service.named("desktop_take"))
        self.take_left()
        self.view.swap.click()
        self.wait(lambda: len(self.service.named("desktop_release")) == 1)
        self.assertEqual(self.service.named("desktop_release")[0]["session"], A)
        self.assertEqual([panel.session for panel in self.view.panels], [B, A])
        self.assertFalse(any(panel.watching for panel in self.view.panels))

        for panel in self.view.panels:
            panel.watch_button.click()
        self.wait(lambda: self.left.seen() and self.right.seen())
        self.take_left()
        self.view.hide()
        self.wait(lambda: len(self.service.named("desktop_release")) == 2)
        self.assertEqual(self.service.named("desktop_release")[1]["session"], B)
        self.assertFalse(any(panel.watching or panel.frame_timer.isActive() for panel in self.view.panels))

    def test_finished_session_releases_control_without_resetting_other_stream(self):
        self.watch_both()
        self.take_left()
        self.view.set_tasks([task(A, state="closed"), task(B)])
        self.wait(lambda: len(self.service.named("desktop_release")) == 1)
        self.assertIsNone(self.left.session)
        self.assertTrue(self.right.watching)
        self.view.shutdown()
        self.assertTrue(all(panel.closed for panel in self.view.panels))

    def test_swap_waits_for_an_abandoned_take_to_release(self):
        self.watch_both()
        gate = self.service.gates["desktop_take"] = threading.Event()
        self.addCleanup(gate.set)
        self.left.take_button.click()
        self.wait(lambda: self.left.review is not None)
        self.left.confirm_button.click()
        self.wait(lambda: len(self.service.named("desktop_take")) == 1)

        self.view.swap.click()
        self.left.watch_button.click()
        self.wait(self.left.seen)
        self.left.take_button.click()
        self.wait(lambda: self.left.review is not None)
        self.left.confirm_button.click()
        self.assertIn("previous input lease", self.left.note.text())
        self.assertEqual(len(self.service.named("desktop_take")), 1)

        gate.set()
        self.wait(lambda: len(self.service.named("desktop_release")) == 1)
        self.wait(lambda: not self.left.pending)
        self.left.confirm_button.click()
        self.wait(lambda: self.left.control is not None)
        self.assertEqual([args["session"] for args in self.service.named("desktop_take")], [A, B])
