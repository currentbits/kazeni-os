"""Private on-device model lifetime and readiness checks."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler
from socketserver import UnixStreamServer
from unittest.mock import patch

from kazeni import device, providers


class DeviceTests(unittest.TestCase):
    def test_waits_until_healthy_and_calls_the_private_socket(self):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                requests.append(self.path)
                self.send_response(503 if len(requests) == 1 else 200)
                self.end_headers()

            def do_POST(self):
                requests.append(self.path)
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"choices": [{"message": {"content": "Ready"}}]}).encode())

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "model.sock"
            with UnixStreamServer(str(path), Handler) as server:
                thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
                thread.start()
                try:
                    self.assertFalse(device.ready(path))
                    self.assertTrue(device.ready(path))
                    result = providers.complete("local", "demo", [], [], model_socket=path)
                    self.assertEqual(result["text"], "Ready")
                    self.assertEqual(requests, ["/health", "/health", "/v1/chat/completions"])
                finally:
                    server.shutdown()
                    thread.join()

    def test_model_stops_even_when_agent_raises(self):
        with patch("kazeni.device.subprocess.Popen") as start, patch("kazeni.device.ready", return_value=True), \
                patch("kazeni.device.model_install.verify"), patch("kazeni.device.vm.stop") as stop:
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                with device.serve() as path:
                    self.assertTrue(path.parent.is_dir())
                    raise RuntimeError("interrupted")
            stop.assert_called_once_with(start.return_value)
            self.assertFalse(path.parent.exists())
            self.assertIn("--no-agent", start.call_args.args[0])
            self.assertIn("--offline", start.call_args.args[0])
            self.assertEqual(set(start.call_args.kwargs["env"]), {"PATH", "HOME"})
