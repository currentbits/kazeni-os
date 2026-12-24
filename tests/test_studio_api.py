"""Contract tests for the Studio HTTP, MCP and CLI transports over one registry."""

import argparse
import base64
import contextlib
import http.client
import io
import json
import os
import select
from pathlib import Path
import socket
import stat
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kazeni import studio_api

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0" * 4 * 1024 * 1024).decode("ascii")
ID = {"type": "string", "pattern": r"^[A-Za-z0-9._-]{1,128}$"}


class Ops:
    SPECS = {
        "sessions": dict(description="List sessions.", required={},
                         optional={"limit": {"type": "integer", "minimum": 1, "maximum": 100}},
                         write=False, private=False),
        "conversation": dict(description="Read a conversation.", required={"session": ID}, optional={},
                             write=False, private=True),
        "reply": dict(description="Reply to a session.", required={"session": ID,
                                                                   "text": {"type": "string", "maxLength": 4000}},
                      optional={}, write=True, private=False),
        "save_workflow": dict(description="Save a workflow.",
                              required={"workflow": {"type": "object", "required": ["name"],
                                                     "properties": {"name": {"type": "string"}},
                                                     "additionalProperties": False}},
                              optional={}, write=True, private=True),
        "preview": dict(description="Preview PNG.", required={}, optional={}, write=False, private=False),
        "broken": dict(description="Fails.", required={}, optional={}, write=False, private=False),
    }

    def __init__(self):
        self.calls = []

    def call(self, mission, name, arguments, *, allow_write=False, allow_private=False):
        self.calls.append((name, arguments, allow_write, allow_private))
        if name == "sessions":
            return {"sessions": [{"id": "s1", "title": "Résumé"}][:arguments.get("limit", 50)]}
        if name == "conversation":
            if arguments["session"] != "s1":
                raise LookupError("Unknown session")
            return {"messages": ["hi"]}
        if name == "preview":
            return {"png": PNG}
        if name == "broken":
            raise OSError("/secret/path missing")
        return {"ok": True, "name": name}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="kz")
        state = Path(self.tmp.name) / "s"
        state.mkdir(mode=0o700)
        self.mission = SimpleNamespace(_owner=SimpleNamespace(tasks=state / ("f" * 64)))
        self.ops = Ops()

    def tearDown(self):
        self.tmp.cleanup()

    def service(self, **flags):
        return studio_api.Service(self.mission, ops=self.ops, **flags)


class ServiceTests(Base):
    def test_listing_follows_flags(self):
        names = lambda **f: [op["name"] for op in self.service(**f).operations()]
        self.assertEqual(names(), ["sessions", "preview", "broken"])
        self.assertEqual(names(allow_private=True), ["sessions", "conversation", "preview", "broken"])
        self.assertEqual(names(allow_write=True), ["sessions", "reply", "preview", "broken"])
        self.assertIn("save_workflow", names(allow_write=True, allow_private=True))

    def test_access_and_schema(self):
        service = self.service(allow_write=True)
        with self.assertRaisesRegex(PermissionError, "--allow-private"):
            service.call("save_workflow", {"workflow": {"name": "x"}})
        with self.assertRaisesRegex(PermissionError, "--allow-write and --allow-private"):
            self.service().call("save_workflow", {"workflow": {"name": "x"}})
        for bad in ({}, {"session": "s1"}, {"session": "s1", "text": 3}, {"session": "a b", "text": "x"},
                    {"session": "s1", "text": "x", "extra": 1}, {"session": "s1", "text": "x" * 4001}):
            with self.assertRaises(ValueError):
                service.call("reply", bad)
        with self.assertRaises(ValueError):
            self.service(allow_write=True, allow_private=True).call("save_workflow", {"workflow": {"name": "x", "y": 1}})
        with self.assertRaises(ValueError):
            self.service().call("sessions", {"limit": True})
        self.assertEqual(self.ops.calls, [])
        self.service(allow_write=True, allow_private=True).call("save_workflow", {"workflow": {"name": "x"}})
        self.assertEqual(self.ops.calls[-1], ("save_workflow", {"workflow": {"name": "x"}}, True, True))

    def test_parse_json_is_strict(self):
        for text in ('{"a":1,"a":2}', '[1]', '{"a":NaN}', 'x', '{"a":' * 40 + '1' + '}' * 40):
            with self.assertRaises(ValueError):
                studio_api.parse_json(text)
        with self.assertRaises(studio_api.RequestError):
            studio_api.parse_json(b" " * (studio_api.MAX_REQUEST_BYTES + 1))

    def test_errors_hide_os_details(self):
        with self.assertLogs("kazeni.studio_api", "ERROR"):
            status, message = studio_api.error(OSError("/secret"))
        self.assertEqual((status, message), (500, "Studio operation failed"))
        self.assertEqual(studio_api.error(PermissionError("no"))[0], 403)
        with self.assertLogs("kazeni.studio_api", "ERROR"):
            self.assertEqual(studio_api.error(KeyError("x"))[0], 500)

    def test_registry_is_validated(self):
        class Bad:
            SPECS = {"Bad-Name": dict(description="x", required={}, optional={})}
        with self.assertRaises(ValueError):
            studio_api.Service(self.mission, ops=Bad())

    def test_oversized_image_is_refused(self):
        self.ops.SPECS = dict(Ops.SPECS)
        big = "iVBORw0KGgo" + "A" * (7 * 1024 * 1024 + 100)
        with patch.object(self.ops, "call", return_value={"png": big}):
            with self.assertRaisesRegex(studio_api.RequestError, "5 MiB"):
                self.service().call("preview", {})


class HTTPTests(Base):
    @contextlib.contextmanager
    def server(self, **flags):
        ready = threading.Event()
        holder = {}

        def run():
            def on_ready(server):
                holder["server"] = server
                ready.set()
            studio_api.serve(self.mission, ops=self.ops, ready=on_ready, **flags)

        with patch.object(studio_api, "_interrupt_on_term", contextlib.nullcontext):
            thread = threading.Thread(target=run, daemon=True)
            thread.start()
            self.assertTrue(ready.wait(5))
            try:
                yield studio_api.socket_address(self.mission)
            finally:
                holder["server"].shutdown()
                thread.join(5)

    def request(self, path, method="GET", body=None, headers=None):
        sock = socket.socket(socket.AF_UNIX)
        sock.connect(str(self.path))
        conn = http.client.HTTPConnection("localhost")
        conn.sock = sock
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        data = json.loads(response.read())
        conn.close()
        return response.status, data

    def post(self, name, value, **headers):
        body = value if isinstance(value, bytes) else json.dumps(value).encode()
        return self.request(f"/v1/studio/operations/{name}", "POST", body,
                            {"Content-Type": "application/json", **headers})

    def test_endpoints(self):
        with self.server(allow_private=True) as self.path:
            self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
            status, listing = self.request("/v1/studio/operations")
            self.assertEqual(status, 200)
            self.assertEqual([op["name"] for op in listing["operations"]],
                             ["sessions", "conversation", "preview", "broken"])
            self.assertEqual(self.post("sessions", {"limit": 1}),
                             (200, {"sessions": [{"id": "s1", "title": "Résumé"}]}))
            self.assertEqual(self.request("/v1/studio/operations/sessions", "POST")[0], 200)
            self.assertEqual(self.post("conversation", {"session": "zz"}), (404, {"error": "Unknown session"}))
            self.assertEqual(self.post("reply", {"session": "s1", "text": "x"})[0], 403)
            self.assertEqual(self.post("nope", {})[0], 404)
            self.assertEqual(self.post("sessions", b'{"limit":1,"limit":2}')[0], 400)
            self.assertEqual(self.post("sessions", {"limit": 0})[0], 400)
            with self.assertLogs("kazeni.studio_api", "ERROR"):
                self.assertEqual(self.post("broken", {}), (500, {"error": "Studio operation failed"}))
            self.assertEqual(self.post("sessions", {}, Origin="http://evil")[0], 403)
            self.assertEqual(self.request("/v1/studio/operations/sessions", "POST", b"{}",
                                          {"Content-Type": "text/plain"})[0], 415)
            sock = socket.socket(socket.AF_UNIX)
            sock.connect(str(self.path))
            sock.sendall(b"POST /v1/studio/operations/sessions HTTP/1.1\r\nHost: x\r\n"
                         b"Content-Type: application/json\r\nContent-Length: 70000\r\n\r\n")
            self.assertIn(b" 413 ", sock.recv(4096))
            sock.close()
            self.assertEqual(self.request("/v1/studio/operations?x=1")[0], 400)
            self.assertEqual(self.request("/v1/studio/operations/sessions")[0], 405)
            status, result = self.post("preview", {})
            self.assertEqual((status, result["png"]), (200, PNG))
        self.assertFalse(self.path.exists())

    def test_rejection_receives_split_request_before_closing(self):
        with self.server() as path:
            for endpoint, headers, status in (
                ("sessions", "Origin: http://example.invalid", 403),
                ("unknown", "Content-Type: application/json", 404),
                ("sessions", "Content-Type: text/plain", 415),
            ):
                with self.subTest(status=status), socket.socket(socket.AF_UNIX) as sock:
                    sock.settimeout(3)
                    sock.connect(str(path))
                    request = (f"POST /v1/studio/operations/{endpoint} HTTP/1.1\r\nHost: localhost\r\n"
                               f"{headers}\r\nContent-Length: 2\r\n\r\n")
                    sock.sendall(request.encode())
                    self.assertFalse(select.select([sock], [], [], .05)[0])
                    sock.sendall(b"{}")
                    response = http.client.HTTPResponse(sock)
                    response.begin()
                    self.assertEqual(response.status, status)
                    self.assertIn("error", json.load(response))

    def test_refuses_shared_state_directory(self):
        os.chmod(Path(self.tmp.name) / "s", 0o755)
        with patch.object(studio_api, "_interrupt_on_term", contextlib.nullcontext):
            with self.assertRaises(PermissionError):
                studio_api.serve(self.mission, ops=self.ops)


class MCPTests(Base):
    def session(self, messages, **flags):
        lines = b"".join(json.dumps(m).encode() + b"\n" for m in messages)
        out = io.BytesIO()
        with patch.object(studio_api, "_interrupt_on_term", contextlib.nullcontext):
            studio_api.serve_mcp(self.mission, ops=self.ops, stdin=io.BytesIO(lines), stdout=out, **flags)
        return [json.loads(line) for line in out.getvalue().splitlines()]

    def test_tools(self):
        replies = self.session([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "studio_sessions", "arguments": {"limit": 1}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
             "params": {"name": "studio_reply", "arguments": {"session": "s1", "text": "x"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
             "params": {"name": "studio_sessions", "arguments": {"limit": "1"}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "studio_preview"}},
        ])
        self.assertEqual(replies[0]["result"]["serverInfo"]["name"], "kazeni-studio")
        tools = {tool["name"]: tool for tool in replies[1]["result"]["tools"]}
        self.assertEqual(set(tools), {"studio_sessions", "studio_preview", "studio_broken"})
        expected = {op["name"]: op["input_schema"] for op in self.service().operations()}
        self.assertEqual(tools["studio_sessions"]["inputSchema"], expected["sessions"])
        self.assertEqual(replies[2]["result"]["structuredContent"]["sessions"][0]["id"], "s1")
        self.assertEqual(replies[3]["error"]["code"], -32602)
        self.assertTrue(replies[4]["result"]["isError"])
        self.assertEqual(replies[5]["result"]["structuredContent"]["png"], PNG)

    def test_write_tools_need_flags(self):
        replies = self.session([{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}],
                               allow_write=True, allow_private=True)
        tools = {tool["name"]: tool for tool in replies[0]["result"]["tools"]}
        self.assertIn("studio_save_workflow", tools)
        self.assertFalse(tools["studio_reply"]["annotations"]["readOnlyHint"])


class CLITests(Base):
    def run_cli(self, argv, stdin=b""):
        parser = argparse.ArgumentParser()
        parser.add_argument("--repo", type=Path, default=Path.cwd())
        studio_api.configure(parser.add_subparsers(dest="action", required=True))
        args = parser.parse_args(argv)
        out, err = io.StringIO(), io.StringIO()
        with patch("kazeni.mission.Mission", return_value=self.mission) as mission, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = studio_api.main(args, ops=self.ops)
        self.assertEqual(mission.call_args.kwargs["state_dir"], args.state_dir)
        return code, out.getvalue(), err.getvalue()

    def test_tools_and_calls(self):
        code, out, _ = self.run_cli(["studio", "--allow-private", "tools"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["operations"], self.service(allow_private=True).operations())
        code, out, _ = self.run_cli(["studio", "call", "sessions", "--json", '{"limit":1}'])
        self.assertEqual((code, json.loads(out)["sessions"][0]["id"]), (0, "s1"))
        path = Path(self.tmp.name) / "args.json"
        path.write_text('{"session":"s1","text":"hello"}')
        code, out, _ = self.run_cli(["studio", "--allow-write", "call", "reply", "--file", str(path)])
        self.assertEqual((code, json.loads(out)), (0, {"ok": True, "name": "reply"}))

    def test_errors(self):
        code, _, err = self.run_cli(["studio", "call", "reply", "--json", '{"session":"s1","text":"x"}'])
        self.assertEqual((code, json.loads(err)["status"]), (3, 403))
        code, _, err = self.run_cli(["studio", "call", "sessions", "--json", '{"limit":'])
        self.assertEqual((code, json.loads(err)), (1, {"error": "Invalid JSON", "status": 400}))
        with self.assertLogs("kazeni.studio_api", "ERROR"):
            code, _, err = self.run_cli(["studio", "call", "broken"])
        self.assertEqual((code, json.loads(err)["error"]), (1, "Studio operation failed"))


if __name__ == "__main__":
    unittest.main()
