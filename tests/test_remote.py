"""Remote permissions, pairing, replay protection and transport boundaries."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from kazeni import coding, controller, remote
from kazeni.mission import Mission

LOGIN = "test@example.invalid"
HOST = "host.trial.ts.net:8443"


class Access(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = base / "demo"
        subprocess.run(["git", "init", "-q", repo], check=True)
        subprocess.run(["git", "-C", repo, "-c", "user.name=Test", "-c", "user.email=" + LOGIN,
                        "commit", "-qm", "snapshot", "--allow-empty"], check=True)
        self.mission = Mission(repo, state_dir=base/"state")
        self.gateway = remote.Gateway(self.mission)
        self.key = "a"*24

    def pair(self, *scopes, task=None):
        invitation = self.gateway.invite(LOGIN, scopes=scopes, task=task)
        return self.gateway.exchange(LOGIN, invitation["code"])["token"]

    def test_a_burst_of_connections_waits_instead_of_failing(self):
        with remote.server(self.gateway, HOST) as service:  # Nothing accepts connections yet.
            for _ in range(16):
                client = self.enterContext(socket.socket(socket.AF_UNIX))
                client.setblocking(False)
                client.connect(service.server_address)

    def test_single_use_and_login_bound(self):
        invite = self.gateway.invite(LOGIN)
        code = invite["code"]
        with self.assertRaises(remote.Unauthorized):
            self.gateway.exchange("stranger", code)
        def redeem(_):
            try:
                return self.gateway.exchange(LOGIN, code)["token"]
            except remote.Unauthorized:
                return None
        with ThreadPoolExecutor(max_workers=5) as pool:
            tokens = list(filter(None, pool.map(redeem, range(5))))
        self.assertEqual(len(tokens), 1)
        self.assertTrue(self.gateway.grants()[0]["paired"])
        token = tokens[0]
        self.assertEqual(self.gateway.call(LOGIN, token, {"op": "status"})["repo"], "demo")
        with self.assertRaises(remote.Unauthorized):
            self.gateway.grant("stranger", token)
        self.gateway.revoke(invite["id"])
        with self.assertRaises(remote.Unauthorized):
            self.gateway.grant(LOGIN, token)
        for file in (self.gateway.db, self.mission._owner.tasks / "access.jsonl"):
            self.assertNotIn(code.encode(), file.read_bytes())
            self.assertNotIn(token.encode(), file.read_bytes())

    def test_expiry_and_logout(self):
        code = self.gateway.invite(LOGIN)["code"]
        token = self.pair()
        with patch.object(time, "time", return_value=time.time()+121):
            with self.assertRaises(remote.Unauthorized):
                self.gateway.exchange(LOGIN, code)
        with patch.object(time, "time", return_value=time.time()+1801):
            with self.assertRaises(remote.Unauthorized):
                self.gateway.grant(LOGIN, token)
        self.gateway.call(LOGIN, token, {"op": "logout"})
        with self.assertRaises(remote.Unauthorized):
            self.gateway.grant(LOGIN, token)

    def test_no_escalation_or_session_escape(self):
        token = self.pair()
        for op in ("take", "key", "approve", "launch", "frame", "exec", "cancel", "vault"):
            with self.assertRaises(PermissionError):
                self.gateway.call(LOGIN, token, {"op": op})
        with self.assertRaises(ValueError):
            self.gateway.call(LOGIN, token, dict(op="status", _device=self.key))
        with self.assertRaises(ValueError):
            self.pair("control")
        token = self.pair("view", "manage", task=self.key)
        with self.assertRaises(PermissionError):
            self.gateway.call(LOGIN, token, dict(op="frame", task="b"*24))
        with self.assertRaises(PermissionError):
            self.gateway.call(LOGIN, token, dict(op="launch", mode="coding", commit="a"*40))
        with patch.object(self.mission._owner, "list_tasks", return_value=[
                dict(id=self.key, mode="coding", title="hidden", agent={"prompt": "private"}),
                dict(id="d"*24, mode="report")]):
            data = self.gateway.call(LOGIN, token, dict(op="status"))
            self.assertEqual([task["id"] for task in data["tasks"]], [self.key])
            self.assertNotIn("hidden", json.dumps(data))
            self.assertNotIn("private", json.dumps(data))
            self.assertEqual(data["runs"], [])

    def test_disconnect_before_frame_returns(self):
        token = self.pair("view")
        def revoke(*args):
            self.gateway.revoke(self.gateway.grants()[0]["id"])
            return {"png": "private"}
        with patch.object(remote, "operate", side_effect=revoke), self.assertRaises(remote.Unauthorized):
            self.gateway.call(LOGIN, token, dict(op="frame", task=self.key))

    def test_slow_request_ends_at_one_deadline(self):
        service = self.enterContext(remote.server(self.gateway, HOST))
        thread = threading.Thread(target=service.serve_forever, args=(.01,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(service.shutdown)
        head = (f"POST /api HTTP/1.1\r\nHost: {HOST}\r\nOrigin: https://{HOST}\r\n"
                f"Tailscale-User-Login: {LOGIN}\r\nContent-Type: application/json\r\n")
        for start, drip in (("", "X"), (head + "Content-Length: 4000\r\n\r\n", " ")):
            with (self.subTest(start=start[:4]), patch.object(remote, "READ_SECONDS", .4),
                  patch.object(self.gateway, "call") as call, socket.socket(socket.AF_UNIX) as sock):
                sock.connect(service.server_address)
                sock.sendall(start.encode())
                began = time.monotonic()
                with self.assertRaises(OSError):
                    while time.monotonic() - began < 5:
                        sock.sendall(drip.encode())
                        time.sleep(.05)
                self.assertLess(time.monotonic() - began, 3)
                call.assert_not_called()
        deadline = time.monotonic() + 2
        while service.limit._value < 16 and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertEqual(service.limit._value, 16)

    def test_origin_login_and_assets(self):
        service = self.enterContext(remote.server(self.gateway, HOST))
        thread = threading.Thread(target=service.serve_forever, args=(.01,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(service.shutdown)
        def send(path, headers, body=None):
            with socket.socket(socket.AF_UNIX) as sock:
                sock.connect(service.server_address)
                conn = HTTPConnection(HOST)
                conn.sock = sock
                early_close = False
                try:
                    conn.request("GET" if body is None else "POST", path, body, headers)
                except BrokenPipeError:
                    # Origin and length checks may reject the headers before upload.
                    early_close = True
                reply = conn.getresponse()
                if early_close:
                    self.assertIn(reply.status, (400, 403))
                reply.read()
                self.assertEqual(reply.headers["Cache-Control"], "no-store")
                self.assertIn("frame-ancestors 'none'", reply.headers["Content-Security-Policy"])
                return reply.status
        self.assertEqual(send("/", {}), 403)
        headers = {"Tailscale-User-Login": LOGIN, "Content-Type": "application/json"}
        for path in remote.ASSETS:
            self.assertEqual(send(path, headers), 200)
        self.assertEqual(send("/../README.md", headers), 404)
        body = json.dumps(dict(op="pair", code=self.gateway.invite(LOGIN)["code"]))
        self.assertEqual(send("/api", headers, body), 403)
        headers["Origin"] = "https://evil.invalid"
        self.assertEqual(send("/api", headers, body), 403)
        headers["Origin"] = "https://" + HOST
        self.assertEqual(send("/api", headers, "x"*4097), 400)
        self.assertEqual(send("/api", headers, body), 200)
        self.assertEqual(send("/api", headers, body), 401)

    def test_exclusive_input_timeout_and_approval_replay(self):
        path = self.mission._owner.tasks / self.key
        path.mkdir()
        data = {"state": "running", "mode": "coding", "id": self.key}
        controller.record(path, data)
        session = coding.Session(path, data, Mock(), Mock(), Mock())
        session.send = Mock(return_value={"ok": True, "paused": False})
        def send(op, actor=None, **args):
            return session.handle(dict(op=op, operator=actor, **args))["ok"]
        with patch.object(coding.inputs, "deliver") as deliver:
            self.assertFalse(send("key", "owner", key="ret"))
            self.assertTrue(send("take", "owner"))
            self.assertTrue(data["paused"])
            self.assertFalse(send("take", "second"))
            self.assertFalse(send("release", "second"))
            self.assertFalse(send("key", "second", key="ret"))
            self.assertFalse(send("exec", command="echo blocked"))
            self.assertTrue(send("key", "owner", key="ret", owner_input=True))
            deliver.assert_called_once()
            with patch.object(time, "monotonic", return_value=time.monotonic()+61):
                self.assertFalse(send("key", "owner", key="ret"))
                self.assertFalse(data["paused"])
        self.assertTrue(send("request", package="tree"))
        old = data["request_id"]
        self.assertTrue(send("deny", "owner", package="tree", request_id=old))
        self.assertTrue(send("request", package="tree"))
        self.assertFalse(send("approve", "owner", package="tree", request_id=old))
        session.packages.sendall.assert_not_called()
