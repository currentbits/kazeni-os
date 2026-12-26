"""Verify the owner boundary and exercise Bash through the guest PTY protocol."""
import base64
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from kazeni import coding, mcp


class TerminalPolicyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.task = Path(temp.name)
        (self.task / "vm").mkdir()
        self.data = dict(mode="coding", state="running", expires_at=time.time() + 60)
        self.owner = Mock(coding=False, task_id=None, allow_run=True, allow_input=True)
        self.owner.path.return_value = self.task
        self.owner.status.return_value = self.data

    def test_owner_only_and_bounded_input(self):
        reply = dict(ok=True, output="AP8=", running=True)
        with patch.object(coding, "_request", return_value=reply) as request:
            self.assertEqual(coding.terminal(self.owner, "task", "write", data=b"\x00\x03"),
                             dict(ok=True, output=b"\x00\xff", running=True))
            self.assertEqual(request.call_args.args[1]["data"], "AAM=")
            for fields in (dict(coding=True), dict(task_id="task"), dict(allow_input=False),
                           dict(allow_run=False)):
                scoped = Mock(coding=False, task_id=None, allow_run=True, allow_input=True)
                scoped.configure_mock(**fields)
                self.assertFalse(coding.terminal(scoped, "task", "open")["ok"])
                scoped.path.assert_not_called()
            for op, kwargs in (("write", {"data": b"x" * 16385}), ("write", {"data": "text"}),
                               ("open", {"rows": False}), ("resize", {"cols": 501}),
                               ("poll", {"data": b"x"}), ("unexpected", {})):
                self.assertFalse(coding.terminal(self.owner, "task", op, **kwargs)["ok"])
            request.assert_called_once()

        with self.assertRaises(ValueError):
            coding.action(self.owner, "task", "terminal")
        self.assertFalse(any("terminal" in tool["name"] for tool in mcp.coding_tools(True)))

    def test_worker_rechecks_session_policy_and_requests(self):
        session = coding.Session(self.task, self.data, Mock(), Mock(), Mock())
        with patch.object(session, "send", return_value=dict(ok=True, output="AP8=", running=True)) as send:
            def open_terminal(**fields):
                request = dict(op="terminal", action="open", data="", rows=24, cols=80,
                               deadline=time.monotonic() + 2)
                return session.handle({**request, **fields})

            self.assertTrue(open_terminal()["ok"])
            send.assert_called_once_with("terminal", action="open", data="", rows=24, cols=80)
            for field, value in (("fleet_id", "fleet"), ("delegated_from", "parent"),
                                 ("paused", True), ("operator", "viewer"), ("state", "suspended"),
                                 ("expires_at", time.time() - 10)):
                with patch.dict(self.data, {field: value}):
                    self.assertFalse(open_terminal()["ok"])
                    self.assertFalse(coding.terminal(self.owner, "task", "open")["ok"])
            for marker in ("agent.json", "cancel", "vm/suspend.request"):
                path = self.task / marker
                path.touch()
                self.assertFalse(open_terminal()["ok"])
                self.assertFalse(coding.terminal(self.owner, "task", "open")["ok"])
                path.unlink()
            self.assertFalse(open_terminal(deadline=time.monotonic() - 1)["ok"])
            self.assertFalse(open_terminal(rows=0)["ok"])
            self.assertFalse(open_terminal(operator="viewer")["ok"])
            send.assert_called_once()

    def test_terminal_session_uses_a_distinct_guest_operation(self):
        session = coding.Session(self.task, self.data, Mock(), Mock(), Mock())
        token = "c" * 48
        with patch.object(session, "send", return_value=dict(ok=False, error="Unknown operation")) as send:
            response = session.handle(dict(op="terminal_session", action="open", session=token,
                                           data="", rows=24, cols=80, deadline=time.monotonic() + 2))
            self.assertFalse(response["ok"])
            self.assertIn("does not support", response["error"])
            send.assert_called_once_with("terminal_session", action="open", session=token,
                                         data="", rows=24, cols=80)


class GuestTerminalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.checkout = self.root / "guest"
        self.checkout.mkdir()
        repo = self.root / "repo"
        repo.mkdir()
        git = ["git", "-C", str(repo)]
        subprocess.run([*git, "init", "--quiet"], check=True)
        (repo / "source").touch()
        subprocess.run([*git, "add", "source"], check=True)
        subprocess.run([*git, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "commit", "--quiet", "-m", "seed"], check=True)
        archive = self.root / "source.tar"
        archive.write_bytes(subprocess.check_output([*git, "archive", "HEAD"]))
        guest, self.host = socket.socketpair()
        bridge = Path(__file__).resolve().parents[1] / "desktop" / "coding-agent"
        script = """
import os
from pathlib import Path
import runpy
import sys

fd, script, checkout, runtime, archive = sys.argv[1:]
bridge = runpy.run_path(script)
with os.fdopen(int(fd), "r+b", buffering=0) as wire:
    bridge["serve"](wire, bridge["Agent"](Path(checkout), Path(runtime)), Path(archive))
"""
        with guest:
            self.process = subprocess.Popen(
                [sys.executable, "-c", script, str(guest.fileno()), str(bridge), str(self.checkout),
                 str(self.root), str(archive)], pass_fds=(guest.fileno(),), stdout=subprocess.DEVNULL,
            )
        self.addCleanup(self.cleanup_guest)
        self.host.settimeout(4)
        self.reader = self.host.makefile("rb")
        self.addCleanup(self.reader.close)
        hello = json.loads(self.reader.readline())
        self.assertTrue(hello.get("ready"), hello)

    def cleanup_guest(self):
        self.host.close()
        try:
            self.process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
            self.fail("Guest did not stop when the control connection closed")

    def request(self, op, **fields):
        self.host.sendall(coding.encode(dict(op=op, **fields)))
        return json.loads(self.reader.readline())

    def terminal(self, action, data=b"", rows=24, cols=80):
        response = self.request("terminal", action=action, rows=rows, cols=cols,
                                data=base64.b64encode(data).decode())
        self.assertTrue(response.get("ok"), response)
        return coding._terminal_reply(response)

    def reachable_output(self, pattern, response=None):
        output = bytearray(response["output"] if response else b"")
        until = time.monotonic() + 4
        while not re.search(pattern, output) and time.monotonic() < until:
            output.extend(self.terminal("poll")["output"])
            time.sleep(0.01)
        match = re.search(pattern, output)
        self.assertIsNotNone(match, output[-1000:])
        return match

    def wait_for_command(self, arguments, folder):
        """Ctrl+C reaches a command only after the shell has started it."""
        until = time.monotonic() + 4
        while time.monotonic() < until:
            for process in Path("/proc").glob("[0-9]*"):
                try:
                    if (process / "cmdline").read_bytes() == arguments and (process / "cwd").samefile(folder):
                        return
                except OSError:
                    continue  # It ended, or belongs to another user.
            time.sleep(0.01)
        self.fail(f"{arguments!r} did not start")

    def test_persistent_interactive_session(self):
        start = self.terminal("open")
        self.assertTrue(start["running"])
        self.reachable_output(rb"\$ ", start)
        saved = self.terminal("write", b"export KAZENI_TEST=kept; mkdir sub; cd sub\r")
        self.reachable_output(rb"/sub\$ ", saved)
        self.assertTrue(self.terminal("open", rows=30, cols=92)["running"])
        state = self.terminal(
            "write", b"printf 'STATE:%s:%s:%s\\n' \"$KAZENI_TEST\" \"$TERM\" \"$PWD\"; stty size\r",
        )
        expected = b"STATE:kept:xterm-256color:" + os.fsencode(self.checkout / "sub") + b"\r\n30 92\r\n"
        self.reachable_output(re.escape(expected), state)
        self.terminal("resize", rows=31, cols=93)
        self.reachable_output(rb"31 93\r\n", self.terminal("write", b"stty size\r"))

        wait = self.terminal("write", b"printf 'WAITING\\n'; sleep 60\r")
        self.reachable_output(rb"WAITING\r\n", wait)
        self.wait_for_command(b"sleep\x0060\x00", self.checkout / "sub")
        interrupt = self.terminal("write", b"\x03")
        self.reachable_output(rb"/sub\$ ", interrupt)
        self.reachable_output(rb"STATUS:130\r\n",
                              self.terminal("write", b"printf 'STATUS:%s\\n' \"$?\"\r"))
        (self.root / "kazeni-pause").touch()
        self.assertEqual(self.request("terminal", action="write", data="DQo=", rows=24, cols=80),
                         dict(ok=False, error="Paused in Kitsu"))
        (self.root / "kazeni-pause").unlink()
        self.assertTrue(self.request("exec", command="true")["ok"])

        self.terminal("write", b"exit\r")
        until = time.monotonic() + 4
        while self.terminal("poll")["running"] and time.monotonic() < until:
            time.sleep(0.01)
        self.assertFalse(self.terminal("poll")["running"])
        self.assertTrue(self.terminal("open")["running"])
        self.assertFalse(self.terminal("close")["running"])

    def test_browser_session_is_isolated_from_native_terminal(self):
        self.reachable_output(rb"\$ ", self.terminal("open"))
        self.reachable_output(rb"\$ ", self.terminal("write", b"export NATIVE_ONLY=kept\r"))
        token = "b" * 48

        def browser(action, data=b"", session=token):
            return self.request("terminal_session", action=action, rows=24, cols=80, session=session,
                                data=base64.b64encode(data).decode())

        self.assertTrue(browser("open")["running"])
        self.assertFalse(browser("poll", session="a" * 48)["ok"])
        self.assertFalse(browser("open", session="a" * 48)["ok"])
        output = base64.b64decode(browser("write", b'printf "BROWSER:%s\\n" "$NATIVE_ONLY"\r')["output"])
        until = time.monotonic() + 4
        while b"BROWSER:\r\n" not in output and time.monotonic() < until:
            output += base64.b64decode(browser("poll")["output"])
            time.sleep(0.01)
        self.assertIn(b"BROWSER:\r\n", output)
        self.assertFalse(browser("close")["running"])
        self.reachable_output(rb"NATIVE:kept\r\n",
                              self.terminal("write", b'printf "NATIVE:%s\\n" "$NATIVE_ONLY"\r'))

    def test_output_is_bounded_and_close_stops_disowned_jobs(self):
        start = self.terminal("open")
        self.reachable_output(rb"\$ ", start)
        self.terminal("write", b"yes A | head -c 100000; printf 'OUTPUT-END\\n'; touch ready\r")
        until = time.monotonic() + 4
        while not (self.checkout / "ready").exists() and time.monotonic() < until:
            time.sleep(0.01)
        self.assertTrue((self.checkout / "ready").exists())
        output = self.terminal("poll")["output"]
        self.assertLessEqual(len(output), coding.TERMINAL_OUTPUT_LIMIT)
        self.assertIn(b"OUTPUT-END\r\n", output)

        job = self.terminal("write", b"sleep 60 & disown; printf 'JOB:%s\\n' \"$!\"\r")
        match = self.reachable_output(rb"JOB:(\d+)\r\n", job)
        status = Path("/proc") / match[1].decode() / "stat"
        self.assertTrue(status.is_file())
        self.assertFalse(self.terminal("close")["running"])

        def alive():
            try:
                return status.read_text().split(") ", 1)[1][0] != "Z"
            except (FileNotFoundError, ProcessLookupError):
                return False

        until = time.monotonic() + 4
        while alive() and time.monotonic() < until:
            time.sleep(0.01)
        self.assertFalse(alive())
