import os
from pathlib import Path
import socket
import tempfile
from threading import Thread
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

from kazeni import peers


class PeerTests(unittest.TestCase):
    def setUp(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.worker = self.mission(work / "worker")
        self.controller = self.mission(work / "controller")
        self.client_cert, self.client_pin = peers.identity(self.controller)
        self.worker_cert, self.worker_pin = peers.identity(self.worker)
        self.listener = self.enterContext(peers.server(self.worker, port=0, loopback=True))
        thread = Thread(target=self.listener.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.listener.shutdown)
        remote = ModuleType("kazeni.remote")
        remote.operate = lambda mission, request, scopes, actor: {
            "request": request, "scopes": sorted(scopes), "actor": actor,
            "worker": mission is self.worker,
        }
        self.remote = remote
        self.enterContext(patch.dict("sys.modules", {"kazeni.remote": remote}))

    @staticmethod
    def mission(path):
        path.mkdir(mode=0o700)
        return SimpleNamespace(_owner=SimpleNamespace(tasks=path))

    def register_worker(self, cert=None, pin=None):
        peers.register(self.controller, "worker", cert or self.worker_cert, pin or self.worker_pin,
                       address="127.0.0.1", port=self.listener.server_address[1], loopback=True)

    def test_tls_registration_scopes_and_revocation(self):
        self.register_worker()
        self.assertEqual(peers.names(self.controller), ["worker"])
        self.assertEqual(peers.fingerprint(self.controller, "worker"), self.worker_pin)
        self.assertEqual(os.stat(self.client_cert.parent / "key.pem").st_mode & 0o777, 0o600)
        peers.register(self.worker, "controller", self.client_cert, self.client_pin,
                       scopes=["view"])
        self.assertEqual(peers.names(self.worker), [])
        result = peers.call(self.controller, "worker", {"op": "status"},
                            expected_fingerprint=self.worker_pin)
        self.assertEqual(result, {"request": {"op": "status"}, "scopes": ["status", "view"],
                                  "actor": "peer:" + self.client_pin, "worker": True})
        with self.assertRaises(PermissionError):
            peers.call(self.controller, "worker", {}, expected_fingerprint=self.client_pin)
        peers.revoke(self.worker, "controller")
        with self.assertRaises(OSError):
            peers.call(self.controller, "worker", {})
        peers.revoke(self.controller, "worker")
        with self.assertRaises(LookupError):
            peers.call(self.controller, "worker", {})

    def test_rejects_unregistered_client_with_other_client_registered(self):
        self.register_worker()
        peers.register(self.worker, "other", self.worker_cert, self.worker_pin)
        with self.assertRaises(OSError):
            peers.call(self.controller, "worker", {})

    def test_revocation_after_handshake_blocks_dispatch(self):
        self.register_worker()
        peers.register(self.worker, "controller", self.client_cert, self.client_pin)
        entry = peers._worker(self.controller, "worker")
        context = peers._context(self.controller, False, [entry])
        with socket.create_connection(self.listener.server_address, timeout=2) as raw:
            with context.wrap_socket(raw) as secure:
                peers.revoke(self.worker, "controller")
                secure.sendall(peers._frame({"op": "status"}, peers.REQUEST_LIMIT))
                self.assertEqual(secure.recv(4), b"")

    def test_rejects_wrong_server_and_unverified_fingerprint(self):
        with self.assertRaises(ValueError):
            self.register_worker(pin=self.client_pin)
        self.register_worker(cert=self.client_cert, pin=self.client_pin)
        peers.register(self.worker, "controller", self.client_cert, self.client_pin)
        with self.assertRaises(OSError):
            peers.call(self.controller, "worker", {})

    def test_limits_and_redacts_errors(self):
        self.register_worker()
        peers.register(self.worker, "controller", self.client_cert, self.client_pin)
        with self.assertRaises(ValueError):
            peers.call(self.controller, "worker", {"data": "x" * peers.REQUEST_LIMIT})

        self.remote.operate = lambda *_: {"data": "x" * peers.RESULT_LIMIT}
        self.assertEqual(peers.call(self.controller, "worker", {}),
                         {"ok": False, "error": "Worker request failed"})

        def denied(*_):
            raise PermissionError("/private/owner/path")

        self.remote.operate = denied
        self.assertEqual(peers.call(self.controller, "worker", {}),
                         {"ok": False, "error": "Permission denied"})

    def test_address_policy(self):
        for address in ("localhost", "0.0.0.0", "127.0.0.1", "192.168.1.1", "::1"):
            with self.subTest(address=address), self.assertRaises(ValueError):
                peers.register(self.controller, "worker", self.worker_cert, self.worker_pin,
                               address=address)
        peers.register(self.controller, "worker", self.worker_cert, self.worker_pin,
                       address="100.64.10.1")
        with patch.object(peers.subprocess, "check_output", return_value="0.0.0.0\n"):
            with self.assertRaises(OSError):
                peers.server(self.worker)


if __name__ == "__main__":
    unittest.main()
