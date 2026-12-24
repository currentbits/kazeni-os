"""Exercise the Studio terminal using Mission's guest RPC interface."""
import os
from threading import Event, get_ident
import time
import unittest
from unittest.mock import Mock

from kazeni.terminal_screen import SCROLLBACK, TerminalScreen

try:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from kazeni.studio_terminal import StudioTerminal
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    StudioTerminal = None


def task(key, state="running", **fields):
    return {"id": key, "title": key, "mode": "coding", "state": state, **fields}


class TerminalScreenTests(unittest.TestCase):
    def test_cursor_addressing_color_and_split_sequences(self):
        screen = TerminalScreen(3, 10)
        screen.feed(b"progress\r\x1b[2K\x1b[3")
        screen.feed(b"2mready\x1b[0m\x1b[2;3H\xc3")
        screen.feed(b"\xa9")
        self.assertEqual("".join(cell[0] for cell in screen.lines[0]).rstrip(), "ready")
        self.assertEqual(screen.lines[0][0][1].fg, 2)
        self.assertEqual(screen.lines[1][2][0], "é")
        self.assertEqual((screen.x, screen.y), (3, 1))

    def test_alternate_screen_and_control_strings_are_bounded(self):
        screen = TerminalScreen(3, 10)
        screen.feed(b"shell$ \x1b[?1049h\x1b[?1h")
        screen.feed(b"\x1b]52;c;clipboard" + b"x" * 10000 + b"\x1b")
        screen.feed(b"\\\x1bPqdata\x1b\\\x1b[" + b"9" * 1000 + b"Hpaint")
        self.assertEqual("".join(cell[0] for cell in screen.lines[0]).rstrip(), "paint")
        self.assertTrue(screen.application)
        screen.resize(4, 12)
        screen.feed(b"\x1b[?1049l\x1b[?1lnext")
        self.assertEqual("".join(cell[0] for cell in screen.lines[0]).rstrip(), "shell$ next")
        self.assertFalse(screen.application)
        screen.feed(b"\r\nline" * 400)
        self.assertEqual(len(screen.history), SCROLLBACK)
        self.assertTrue(all(len(line) == 12 for line in screen.lines))


@unittest.skipIf(StudioTerminal is None, "PySide6 is not installed")
class StudioTerminalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.mission = Mock()
        self.terminal = StudioTerminal(self.mission)
        self.terminal.update_tasks([task("first"), task("second")])
        self.addCleanup(self.terminal.deleteLater)
        self.addCleanup(self.terminal.shutdown)

    def wait(self, condition):
        deadline = time.monotonic() + 4
        while not condition():
            if time.monotonic() >= deadline:
                self.fail("Timed out waiting for the Studio terminal")
            QTest.qWait(10)

    def run_command(self, command):
        self.terminal.command.setText(command)
        QTest.keyClick(self.terminal.command, Qt.Key_Return)

    def test_selects_manual_guests_and_waits_until_ready(self):
        t = self.terminal
        self.assertEqual(t.sessions.count(), 2)
        t.focus_session("starting")
        t.update_tasks([task("first"), task("agent", agent={"state": "working"}),
                        task("fleet", fleet_id="leader"), task("report", mode="report"),
                        task("starting", "provisioning")])
        self.assertEqual(t.sessions.count(), 2)
        self.assertEqual(t.current, "starting")
        self.assertEqual(t.status.text(), "Starting guest")
        self.assertFalse(t.command.isEnabled())
        t.update_tasks([task("starting")])
        self.assertEqual(t.status.text(), "Guest ready")
        self.assertTrue(t.command.isEnabled())
        for fields, label in (({"paused": True}, "Paused in Kitsu"),
                              ({"operator": "remote-owner"}, "Remote operator has control"),
                              ({"suspend_requested": True}, "Suspending"),
                              ({"state": "suspended"}, "Suspended"),
                              ({"state": "closed", "outcome": "expired"}, "Stopped · expired")):
            with self.subTest(fields=fields):
                t.update_tasks([task("starting", **fields)])
                self.assertEqual(t.status.text(), label)
                self.assertFalse(t.command.isEnabled())
                self.assertFalse(t.run_button.isEnabled())
        self.mission.execute.assert_not_called()
        requested = Mock()
        t.new_session.connect(requested)
        t.new_button.click()
        requested.assert_called_once_with()

    def test_guest_calls_and_transcripts_remain_with_their_sessions(self):
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        worker_threads = []

        def execute(key, command):
            worker_threads.append(get_ident())
            if key == "first":
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("Test did not release first command")
            return {"ok": True, "output": f"<b>{key} output</b>\x1b[0m\u202e\n", "exit_code": 7}

        t = self.terminal
        self.mission.execute.side_effect = execute
        self.run_command("printf first")
        self.wait(entered.is_set)
        self.assertEqual(t.status.text(), "Running command…")
        self.run_command("echo draft")
        self.assertFalse(t.run_button.isEnabled())
        self.mission.execute.assert_called_once_with("first", "printf first")

        t.focus_session("second")
        self.assertEqual(t.command.text(), "")
        self.assertNotIn("printf first", t.output.toPlainText())
        self.run_command("printf second")
        self.wait(lambda: "Exit 7" in t.output.toPlainText())
        release.set()
        self.wait(lambda: "first" not in t._jobs)
        second = t.output.toPlainText()
        self.assertIn("<b>second output</b>", second)
        self.assertNotIn("first", second)
        self.assertNotIn("\x1b", second)
        self.assertNotIn("\u202e", second)
        self.assertEqual(self.mission.execute.call_args_list[1].args, ("second", "printf second"))
        self.assertTrue(all(thread != get_ident() for thread in worker_threads))

        t.focus_session("first")
        self.assertIn("first output", t.output.toPlainText())
        self.assertIn("Exit 7", t.output.toPlainText())
        self.assertNotIn("second", t.output.toPlainText())
        QTest.keyClick(t.command, Qt.Key_Up)
        self.assertEqual(t.command.text(), "printf first")
        QTest.keyClick(t.command, Qt.Key_Down)
        self.assertEqual(t.command.text(), "")
        QTest.keyClicks(t.command, "unsent draft")
        t.focus_session("second")
        QTest.keyClick(t.command, Qt.Key_Up)
        self.assertEqual(t.command.text(), "printf second")
        t.focus_session("first")
        self.assertEqual(t.command.text(), "unsent draft")
        QTest.keyClick(t.command, Qt.Key_Up)
        QTest.keyClick(t.command, Qt.Key_Down)
        self.assertEqual(t.command.text(), "unsent draft")
        t.update_tasks([task("first", "closed"), task("second")])
        self.assertIn("first output", t.output.toPlainText())
        self.assertFalse(t.command.isEnabled())

    def test_validation_and_worker_errors(self):
        t = self.terminal
        self.run_command("é" * 8193)
        self.assertIn("16 KiB", t.error.text())
        self.mission.execute.assert_not_called()
        self.mission.execute.side_effect = [{"ok": False, "error": "Paused in Kitsu"},
                                            OSError("Guest channel closed"),
                                            {"ok": True, "output": "a" * 5000, "exit_code": 0}]
        self.run_command("ls")
        self.wait(lambda: "Paused in Kitsu" in t.output.toPlainText())
        self.assertEqual(t.error.text(), "")
        self.run_command("ls")
        self.wait(lambda: "Guest channel closed" in t.output.toPlainText())
        self.run_command("cat file")
        self.wait(lambda: "Exit 0" in t.output.toPlainText())
        self.assertIn("line truncated", t.output.toPlainText())
        self.assertLess(len(t.output.toPlainText()), 5000)

    def test_close_clears_state_during_a_guest_call(self):
        entered, release, completed = Event(), Event(), Event()
        self.addCleanup(release.set)

        def execute(*_):
            entered.set()
            release.wait(5)
            completed.set()
            return {"ok": True, "output": "late output", "exit_code": 0}

        t = self.terminal
        self.mission.execute.side_effect = execute
        self.run_command("echo secret")
        self.wait(entered.is_set)
        t.shutdown()
        release.set()
        self.wait(completed.is_set)
        t.update_tasks([task("first")])
        t.focus_session("first")
        self.assertEqual(t.sessions.count(), 0)
        self.assertEqual(t.output.toPlainText(), "")
        self.assertEqual(t.command.text(), "")
        self.assertFalse(t.new_button.isEnabled())

    def test_interactive_keys_resize_pause_and_end(self):
        calls = []

        def terminal(key, action, *, data, rows, cols):
            calls.append((key, action, data, rows, cols, get_ident()))
            output = b"\x1b]52;c;ignored\x07guest$ " if action == "open" else data.removesuffix(b"\x03")
            return {"ok": True, "output": output, "running": action != "close"}

        t = self.terminal
        self.mission.terminal.side_effect = terminal
        t.resize(800, 500)
        t.show()
        self.mission.terminal.assert_not_called()
        t.shell_button.click()
        self.wait(lambda: t.screen.accept_input)
        self.assertTrue(t.screen.hasFocus())
        self.assertIn("guest$ ", t.screen.toPlainText())
        self.assertNotIn("ignored", t.screen.toPlainText())
        QTest.keyClicks(t.screen, "echo hello")
        QTest.keyClick(t.screen, Qt.Key_C, Qt.ControlModifier)
        self.wait(lambda: any(b"\x03" in item[2] for item in calls))
        sent = b"".join(item[2] for item in calls if item[1] == "write")
        self.assertEqual(sent, b"echo hello\x03")
        self.assertTrue(all(item[-1] != get_ident() for item in calls))

        t.resize(1000, 620)
        self.wait(lambda: any(item[1] == "resize" and item[4] > calls[0][4] for item in calls))
        t.update_tasks([task("first", paused=True), task("second")])
        self.wait(lambda: t._shell_job is None)
        previous = len(calls)
        QTest.keyClicks(t.screen, "unsent")
        QTest.qWait(170)
        self.assertEqual(len(calls), previous)
        self.assertFalse(t.screen.accept_input)
        t.update_tasks([task("first"), task("second")])
        self.wait(lambda: any(item[1] == "poll" for item in calls[previous:]))
        t.end_button.click()
        self.wait(lambda: t.shell_status.text() == "Guest shell ended")
        self.assertEqual([item[1] for item in calls].count("open"), 1)
        self.assertEqual([item[1] for item in calls].count("close"), 1)
        self.mission.execute.assert_not_called()

    def test_interactive_polls_only_visible_session_and_reconnects(self):
        t = self.terminal
        t.resize(800, 500)
        t.show()
        fail = Event()
        calls = []

        def terminal(key, action, **_):
            calls.append((key, action))
            if action == "poll" and fail.is_set():
                return {"ok": False, "error": "Guest control disconnected"}
            return {"ok": True, "output": key.encode() if action == "open" else b"", "running": True}

        self.mission.terminal.side_effect = terminal
        t.shell_button.click()
        self.wait(lambda: ("first", "poll") in calls)
        t.hide()
        self.wait(lambda: t._shell_job is None)
        before = len(calls)
        QTest.qWait(170)
        self.assertEqual(len(calls), before)
        t.show()
        self.wait(lambda: ("first", "poll") in calls[before:])
        t.focus_session("second")
        self.wait(lambda: t._shell_job is None)
        before = len(calls)
        QTest.qWait(170)
        self.assertEqual(len(calls), before)
        t.shell_button.click()
        self.wait(lambda: t.screen.accept_input)
        self.assertIn("second", t.screen.toPlainText())
        self.assertNotIn("first", t.screen.toPlainText())

        fail.set()
        self.wait(lambda: t.shell_status.text() == "Guest shell disconnected")
        self.assertIn("Guest control disconnected", t.shell_error.text())
        self.assertFalse(t.screen.accept_input)
        fail.clear()
        t.reconnect_button.click()
        self.wait(lambda: t.screen.accept_input)
        self.assertEqual(calls.count(("second", "open")), 2)
        t.shutdown()
        self.assertEqual(t.screen.toPlainText(), "")
        self.assertFalse(t._poll_timer.isActive())
        self.assertFalse(any(action == "close" for _, action in calls))
