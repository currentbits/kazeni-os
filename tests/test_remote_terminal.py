"""Browser PTY screen rendering, ownership, and expiry."""
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from kazeni import remote_terminal


TASK = "a" * 24


class TerminalServiceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.mission = Mock(repo=root / "project")
        self.mission._owner.tasks = root / "tasks"
        self.mission._owner.path.return_value = root / "tasks" / TASK
        self.status = dict(mode="coding", state="running", expires_at=time.time() + 60, vm_pid=42,
                           boot_attempt=1)
        self.mission._owner.status.return_value = self.status
        self.mission.terminal.side_effect = lambda task, action, **kwargs: dict(
            ok=True, output=b"", running=action != "close")
        self.service = remote_terminal.TerminalService()
        self.addCleanup(self.service.revoke, "device")

    def call(self, action, handle="", data="", **kwargs):
        return self.service.call(kwargs.get("mission", self.mission), kwargs.get("device", "device"),
                                 kwargs.get("task", TASK), action, handle, data)

    def test_guest_output_becomes_plain_fixed_screen_and_input_is_utf8(self):
        self.mission.terminal.side_effect = [
            dict(ok=True, output=b"old\r\x1b[2K\x1b[31mnew\x1b[0m\x1b]title\x07\xc3", running=True),
            dict(ok=True, output=b"\xa9\x1b[?1h", running=True),
            dict(ok=True, output=b"", running=False),
        ]
        start = self.call("open")
        self.assertRegex(start["handle"], r"^[0-9a-f]{48}$")
        updated = self.call("write", start["handle"], "é\r\x03")
        self.assertEqual(updated["cursor"], dict(x=4, y=0))
        self.assertTrue(updated["application"])
        rows = updated["screen"].split("\n")
        self.assertEqual(len(rows), 24)
        self.assertTrue(all(len(row) == 80 for row in rows))
        self.assertEqual(rows[0].rstrip(), "newé")
        self.mission.terminal.assert_called_with(
            TASK, "write", data=b"\xc3\xa9\r\x03", rows=24, cols=80, session=start["handle"],
            expected_vm=(42, None, 1))
        self.assertFalse(self.call("close", start["handle"])["running"])

    def test_handle_scope_and_vm_restart(self):
        handle = self.call("open")["handle"]
        other_project = Mock(repo=self.mission.repo.with_name("other"), _owner=self.mission._owner)
        for kwargs in (dict(device="other"), dict(task="b" * 24), dict(mission=other_project)):
            with self.assertRaises(PermissionError):
                self.call("poll", handle, **kwargs)
        self.status["boot_attempt"] += 1
        with self.assertRaises(PermissionError):
            self.call("write", handle, "x")
        self.mission.terminal.assert_called_once()

    def test_manual_policy_and_invalid_arguments(self):
        for action, data in (("open", "extra"), ("write", "é" * 2049), ("resize", "")):
            with self.assertRaises(ValueError):
                self.call(action, "c" * 48 if action == "write" else "", data=data)
        self.status["fleet_id"] = "fleet"
        with self.assertRaises(PermissionError):
            self.call("open")
        self.mission.terminal.assert_not_called()

    def test_revoke_closes_handles_for_device(self):
        first = self.call("open")["handle"]
        second = self.call("open", device="other")["handle"]
        self.addCleanup(self.service.revoke, "other")
        self.service.revoke("device")
        self.mission.terminal.assert_called_with(
            TASK, "close", data=b"", rows=24, cols=80, session=first, expected_vm=(42, None, 1))
        with self.assertRaises(PermissionError):
            self.call("poll", first)
        self.assertTrue(self.call("poll", second, device="other")["running"])

    def test_idle_cleanup_runs_without_a_followup_request(self):
        closed = threading.Event()
        original = self.mission.terminal.side_effect

        def exchange(task, action, **fields):
            if action == "close":
                closed.set()
            return original(task, action, **fields)

        self.mission.terminal.side_effect = exchange
        with patch.object(remote_terminal, "IDLE_SECONDS", 0.02):
            handle = self.call("open")["handle"]
            self.assertTrue(closed.wait(2))
        with self.assertRaises(PermissionError):
            self.call("poll", handle)
