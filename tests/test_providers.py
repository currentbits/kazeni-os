import json
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from kazeni import providers


MESSAGES = [
    {"role": "system", "content": "Use the tools when needed."},
    {"role": "user", "content": "Inspect the guest."},
]
TOOLS = [{"name": "inspect", "description": "Inspect the guest", "parameters": {"type": "object"}}]


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.body = {}
        self.status = 200
        self.headers = {}
        self.drop = False
        self.truncate = False
        self.requests = []
        test = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                test.requests.append((self.path, self.headers, json.loads(raw) if raw else None))
                if test.drop:
                    return
                body = json.dumps(test.body).encode()
                self.send_response(test.status)
                if test.status == 302:
                    self.send_header("Location", "/redirect")
                for name, value in test.headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body) + test.truncate))
                self.end_headers()
                self.wfile.write(body)

            do_GET = reply
            do_POST = reply

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.origin = f"http://127.0.0.1:{server.server_port}"
        self.endpoint = f"http://localhost:{server.server_port}/v1/"
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    def test_local_multiple_tool_calls_and_model_listing(self):
        self.body = {"choices": [{"message": {
            "content": "Inspecting now",
            "tool_calls": [
                {"type": "function", "function": {"name": "inspect", "arguments": '{"id":1}'}},
                {"type": "function", "function": {"name": "inspect", "arguments": "{}"}},
            ],
        }}]}
        with patch.dict("os.environ", {"http_proxy": "http://127.0.0.1:1", "no_proxy": ""}):
            reply = providers.complete("local", "demo", MESSAGES, TOOLS, endpoint=self.endpoint)
        self.assertEqual(reply, {"text": "Inspecting now", "calls": [
            {"name": "inspect", "arguments": {"id": 1}}, {"name": "inspect", "arguments": {}},
        ]})
        path, headers, payload = self.requests[0]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertNotIn("Authorization", headers)
        self.assertEqual(payload["tools"], [{"type": "function", "function": TOOLS[0]}])
        self.body = {"data": [{"id": "z"}, {"id": "a"}, {"id": "z"}]}
        self.assertEqual(providers.local_models(self.endpoint), ["a", "z"])
        self.assertEqual(self.requests[1][0], "/v1/models")

    def test_openai_responses(self):
        self.body = {"status": "completed", "output": [
            {"type": "reasoning"},
            {"type": "function_call", "name": "inspect", "arguments": "{}"},
            {"type": "message", "content": [{"type": "output_text", "text": "Ready"}]},
        ]}
        with patch.object(providers, "OPENAI_URL", self.origin + "/v1/responses"):
            reply = providers.complete("openai", "demo", MESSAGES, TOOLS, key="test-key")
        self.assertEqual(reply, {"text": "Ready", "calls": [{"name": "inspect", "arguments": {}}]})
        path, headers, payload = self.requests[0]
        self.assertEqual(path, "/v1/responses")
        self.assertEqual(headers["Authorization"], "Bearer test-key")
        self.assertEqual(payload["input"], MESSAGES)
        self.assertEqual(payload["tools"], [{**TOOLS[0], "type": "function", "strict": False}])
        self.assertFalse(payload["store"])

    def test_anthropic_messages(self):
        self.body = {"content": [{"type": "tool_use", "name": "inspect", "input": {"id": 2}}]}
        with patch.object(providers, "ANTHROPIC_URL", self.origin + "/v1/messages"):
            reply = providers.complete("anthropic", "demo", MESSAGES, TOOLS, key="test-key")
        self.assertEqual(reply, {"text": "", "calls": [{"name": "inspect", "arguments": {"id": 2}}]})
        path, headers, payload = self.requests[0]
        self.assertEqual(path, "/v1/messages")
        self.assertEqual(headers["x-api-key"], "test-key")
        self.assertEqual(payload["system"], MESSAGES[0]["content"])
        self.assertEqual(payload["messages"], MESSAGES[1:])
        self.assertEqual(payload["tools"][0]["input_schema"], TOOLS[0]["parameters"])

    def test_local_text_only(self):
        self.body = {"choices": [{"message": {"content": "Text only"}}]}
        self.assertEqual(
            providers.complete("local", "demo", MESSAGES, [], endpoint=self.endpoint),
            {"text": "Text only", "calls": []},
        )
        self.assertNotIn("tools", self.requests[0][2])

    def test_rejects_non_loopback_and_ambiguous_endpoints(self):
        for endpoint in (
            "http://localhost.example/v1", "http://127.0.0.1@other/v1",
            "http://0.0.0.0/v1", "http://127.0.0.1/v1?query", "http://127.1/v1",
            "http://[::ffff:127.0.0.1]/v1", "http://localhost:0", "http://localhost\\@example",
        ):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                providers.validate("local", "demo", endpoint=endpoint)
        providers.validate("local", "demo", endpoint="http://[::1]:11434/v1")
        self.assertEqual(self.requests, [])

    def test_does_not_follow_redirect_or_expose_error_body(self):
        self.status = 302
        self.body = {"error": "secret-value"}
        with self.assertRaisesRegex(providers.ProviderError, "HTTP 302"):
            providers.complete("local", "demo", MESSAGES, [], endpoint=self.endpoint, key="secret-value")
        self.assertEqual(len(self.requests), 1)

    def test_explicit_temporary_http_status_preserves_retry_after(self):
        self.body = {"error": "private provider response"}
        for status, header, delay in (
            (429, "3", 3), (503, formatdate(1000000007, usegmt=True), 7), (503, "invalid", None),
        ):
            self.status = status
            self.headers = {"Retry-After": header}
            with self.subTest(status=status, header=header), patch.object(providers, "time") as clock:
                clock.time.return_value = 1000000000
                with self.assertRaises(providers.TransientProviderError) as caught:
                    providers.complete("local", "demo", MESSAGES, [], endpoint=self.endpoint)
            self.assertEqual(caught.exception.retry_after, delay)
            self.assertEqual(str(caught.exception), f"Model provider returned HTTP {status}.")
        self.assertEqual(len(self.requests), 3)

    def test_other_http_errors_stay_terminal_even_with_retry_after(self):
        self.headers = {"Retry-After": "3"}
        for status in (401, 403, 500, 502, 504):
            self.status = status
            with self.subTest(status=status), self.assertRaises(providers.ProviderError) as caught:
                providers.complete("local", "demo", MESSAGES, [], endpoint=self.endpoint)
            self.assertNotIsInstance(caught.exception, providers.TransientProviderError)

    def test_connection_refused_is_retryable_for_tcp_and_device(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            endpoint = f"http://127.0.0.1:{sock.getsockname()[1]}/v1"
            with self.assertRaisesRegex(providers.TransientProviderError, "refused the connection"):
                providers.complete("local", "demo", MESSAGES, [], endpoint=endpoint)
        with tempfile.TemporaryDirectory() as directory, socket.socket(socket.AF_UNIX) as sock:
            path = Path(directory) / "model.sock"
            sock.bind(str(path))
            with self.assertRaisesRegex(providers.TransientProviderError, "refused the connection"):
                providers.complete("local", "demo", MESSAGES, [], model_socket=path)

    def test_post_send_drop_and_incomplete_body_stay_terminal(self):
        self.body = {"choices": [{"message": {"content": "Valid looking reply"}}]}
        for drop, truncate in ((True, False), (False, True)):
            self.drop, self.truncate = drop, truncate
            with self.subTest(drop=drop, truncate=truncate), self.assertRaises(providers.ProviderError) as caught:
                providers.complete("local", "demo", MESSAGES, [], endpoint=self.endpoint)
            self.assertNotIsInstance(caught.exception, providers.TransientProviderError)
        self.assertEqual(len(self.requests), 2)

    def test_limits_request_and_response(self):
        with patch.object(providers, "MAX_REQUEST_BYTES", 1):
            with self.assertRaisesRegex(ValueError, "size limit"):
                providers.complete("local", "demo", MESSAGES, [], endpoint=self.endpoint)
        self.assertEqual(self.requests, [])
        self.body = {"data": []}
        with patch.object(providers, "MAX_RESPONSE_BYTES", 1):
            with self.assertRaisesRegex(providers.ProviderError, "size limit"):
                providers.local_models(self.endpoint)

    def test_rejects_unknown_tool_and_malformed_arguments(self):
        for name, arguments in (
            ("other", "{}"), ("inspect", "[]"), ("inspect", '{"a":NaN}'),
            ("inspect", '{"a":1e999}'), ("inspect", "private response"),
        ):
            self.body = {"choices": [{"message": {"tool_calls": [
                {"type": "function", "function": {"name": name, "arguments": arguments}},
            ]}}]}
            with self.subTest(name=name, arguments=arguments):
                with self.assertRaisesRegex(providers.ProviderError, "invalid or incomplete reply") as caught:
                    providers.complete("local", "demo", MESSAGES, TOOLS, endpoint=self.endpoint)
                self.assertNotIsInstance(caught.exception, providers.TransientProviderError)
