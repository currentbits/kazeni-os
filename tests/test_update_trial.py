"""The update trial waits for the interactive root shell before typing its next step."""
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, call, patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("update_trial", ROOT / "scripts/update-test.py")
update_trial = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update_trial)


class RootReadiness(unittest.TestCase):
    def setUp(self):
        self.machine = Mock()
        self.server = Mock(address="10.0.2.2:9876")
        self.trial = update_trial.Trial(self.machine, self.server, {"secrets": ("test-secret", "", "")})
        self.trial.start = Mock()
        self.trace = Mock()
        for name, method in (("start", self.trial.start), ("expect", self.machine.expect),
                             ("send", self.machine.send), ("wait", self.server.wait)):
            self.trace.attach_mock(method, name)
        token = patch.object(update_trial.secrets, "token_hex", return_value="ready-token")
        token.start()
        self.addCleanup(token.stop)
        self.server.wait.return_value = "root ready ready-token"

    def become_root(self):
        self.trial.become_root("kernel-sudo", self.trial.password)

    def test_waits_for_prompt_and_then_for_root_report_without_typing_a_probe(self):
        self.become_root()
        name, script = self.trial.start.call_args.args
        self.assertEqual(name, "kernel-sudo")
        self.assertNotIn(self.trial.password, script)
        self.assertEqual(self.trace.mock_calls, [
            call.start(name, script),
            call.expect(name, "Kazeni trial password for tester"),
            call.send(self.trial.password, "\n"),
            call.wait(name, 90),
        ])
        self.machine.capture.assert_not_called()

    def test_missing_prompt_never_sends_password(self):
        self.machine.expect.side_effect = RuntimeError("prompt did not appear")
        with self.assertRaisesRegex(RuntimeError, "prompt did not appear"):
            self.become_root()
        self.machine.send.assert_not_called()
        self.server.wait.assert_not_called()

    def test_missing_or_stale_proof_stops_at_sudo_without_more_keys_or_screenshots(self):
        for report in (None, "root ready previous-token"):
            with self.subTest(report=report):
                self.machine.reset_mock()
                self.server.wait.side_effect = RuntimeError("timed out") if report is None else None
                self.server.wait.return_value = report
                with self.assertRaisesRegex(RuntimeError, "kernel-sudo: sudo did not confirm an interactive root shell"):
                    self.become_root()
                self.machine.send.assert_called_once_with(self.trial.password, "\n")
                self.machine.capture.assert_not_called()

    def test_guest_script_reports_once_at_a_root_prompt_and_never_at_a_tester_prompt(self):
        self.become_root()
        script = self.trial.start.call_args.args[1]
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            trace = home / "trace"
            commands = {
                "sudo": 'while [ "$1" != -- ]; do shift; done; shift; exec "$@"',
                "id": 'echo "$TRIAL_UID"',
                "pkill": 'printf "%s\\n" "$@" >> "$TRACE"; exit 1',
                "curl": 'printf "%s\\n" "$@" >> "$TRACE"',
            }
            for name, code in commands.items():
                command = home / name
                command.write_text(f"#!/bin/bash\n{code}\n")
                command.chmod(0o700)
            env = dict(os.environ, HOME=directory, PATH=f"{directory}{os.pathsep}{os.defpath}", TRACE=str(trace))
            for uid in ("1000", "0"):
                with self.subTest(uid=uid):
                    subprocess.run(["bash", "-c", script], input=":\nexit\n", text=True, capture_output=True,
                                   env=dict(env, TRIAL_UID=uid), check=True, timeout=5)
                    if uid == "1000":
                        self.assertFalse(trace.exists())
                    else:
                        self.assertEqual(trace.read_text().splitlines(), [
                            "-x", "hypridle", "-fsS", "--max-time", "10", "-X", "PUT", "--data-binary",
                            "root ready ready-token", "http://10.0.2.2:9876/report/kernel-sudo",
                        ])
