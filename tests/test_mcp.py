"""Tests for the local stdio MCP interface, using a fake controller."""
import base64
import io
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kazeni import mcp  # noqa: E402

PNG = mcp.PNG_SIGNATURE + b"\x00\x00\x00\rIHDR fake image body"


class FakeController:
    def __init__(self):
        self.calls = []
        self.tasks = {"t-1": {"id": "t-1", "state": "running"}}

    def list_tasks(self):
        self.calls.append(("list_tasks",))
        return list(self.tasks.values())

    def status(self, task_id):
        self.calls.append(("status", task_id))
        return self.tasks[task_id]

    def submit(self):
        self.calls.append(("submit",))
        self.tasks["t-2"] = {"id": "t-2", "state": "queued"}
        return self.tasks["t-2"]

    def cancel(self, task_id):
        self.calls.append(("cancel", task_id))
        if task_id == "locked":
            raise PermissionError("lease /secret/path expired")
        task = self.tasks[task_id]
        task["state"] = "cancelled"
        return task

    def screenshot(self, task_id):
        self.calls.append(("screenshot", task_id))
        self.tasks[task_id]
        return PNG


def run(controller, *messages, raw=b"", **kwargs):
    lines = b"".join(
        (m if isinstance(m, bytes) else json.dumps(m).encode()) + b"\n" for m in messages
    ) + raw
    out = io.BytesIO()
    mcp.serve(controller, io.BytesIO(lines), out, **kwargs)
    return [json.loads(line) for line in out.getvalue().splitlines()]


def request(id_, method, params=None):
    message = {"jsonrpc": "2.0", "id": id_, "method": method}
    if params is not None:
        message["params"] = params
    return message


def call(id_, name, arguments=None):
    params = {"name": name}
    if arguments is not None:
        params["arguments"] = arguments
    return request(id_, "tools/call", params)


INIT = request(0, "initialize", {
    "protocolVersion": "2025-11-25", "capabilities": {},
    "clientInfo": {"name": "test", "version": "1"},
})
INITIALIZED = {"jsonrpc": "2.0", "method": "notifications/initialized"}


class Handshake(unittest.TestCase):
    def test_initialize_and_list(self):
        init, listed = run(FakeController(), INIT, INITIALIZED, request(1, "tools/list"))
        self.assertEqual(init["id"], 0)
        self.assertEqual(init["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual(init["result"]["capabilities"], {"tools": {"listChanged": False}})
        self.assertEqual(init["result"]["serverInfo"]["name"], "kazeni")
        names = [t["name"] for t in listed["result"]["tools"]]
        self.assertEqual(names, ["list_tasks", "task_status", "submit_task", "cancel_task", "task_screenshot", "kazeni_help"])
        for tool in listed["result"]["tools"]:
            self.assertFalse(tool["inputSchema"]["additionalProperties"])

    def test_version_negotiation(self):
        for requested, expected in [
            ("2024-11-05", "2024-11-05"), ("2025-06-18", "2025-06-18"), ("1999-01-01", "2025-11-25"),
        ]:
            with self.subTest(requested=requested):
                (init,) = run(FakeController(), request(0, "initialize", {"protocolVersion": requested}))
                self.assertEqual(init["result"]["protocolVersion"], expected)

    def test_ping_and_unknown_method(self):
        ping, unknown = run(FakeController(), request("a", "ping"), request("b", "resources/list"))
        self.assertEqual(ping, {"jsonrpc": "2.0", "id": "a", "result": {}})
        self.assertEqual(unknown["error"]["code"], mcp.METHOD_NOT_FOUND)


class Tools(unittest.TestCase):
    def setUp(self):
        self.controller = FakeController()

    def tool(self, name, arguments=None):
        responses = run(self.controller, INIT, call(1, name, arguments))
        return responses[-1]["result"]

    def test_bundled_help_reports_effective_scope_without_accessing_tasks(self):
        index = self.tool("kazeni_help", {"topic": "index"})["structuredContent"]
        self.assertEqual(index["version"], mcp.SERVER_VERSION)
        self.assertFalse(any(index["permissions"].values()))
        self.assertIn("recovery", index["topics"])
        for topic in index["topics"]:
            guide = self.tool("kazeni_help", {"topic": topic})["structuredContent"]
            self.assertTrue(guide["markdown"].startswith("#"))
        self.controller.coding = self.controller.allow_input = self.controller.allow_run = True
        self.controller.task_id = "private-session"
        result = self.tool("kazeni_help", {"topic": "index"})["structuredContent"]
        self.assertIn("desktop_key", result["tools"])
        self.assertEqual(result["permissions"], dict(task_bound=True, submit=False, cancel=True,
                                                     coding=True, input=True))
        self.assertNotIn("private-session", str(result))
        self.assertEqual(self.controller.calls, [])

    def test_help_only_accepts_named_topics(self):
        for args in ({}, {"topic": []}, {"topic": "../README.md"}, {"topic": "index", "path": "/"}):
            self.assertTrue(self.tool("kazeni_help", args)["isError"])

    def test_list_tasks(self):
        result = self.tool("list_tasks", {})
        self.assertFalse(result["isError"])
        self.assertEqual(result["structuredContent"], {"tasks": [{"id": "t-1", "state": "running"}]})
        self.assertEqual(json.loads(result["content"][0]["text"]), result["structuredContent"])

    def test_status_submit_cancel(self):
        self.assertEqual(self.tool("task_status", {"task_id": "t-1"})["structuredContent"]["state"], "running")
        self.assertEqual(self.tool("submit_task")["structuredContent"]["id"], "t-2")
        self.assertEqual(self.tool("cancel_task", {"task_id": "t-1"})["structuredContent"]["state"], "cancelled")
        self.assertEqual(self.controller.calls, [("status", "t-1"), ("submit",), ("cancel", "t-1")])

    def test_screenshot_is_image(self):
        result = self.tool("task_screenshot", {"task_id": "t-1"})
        image = result["content"][0]
        self.assertEqual(image["type"], "image")
        self.assertEqual(image["mimeType"], "image/png")
        self.assertEqual(base64.b64decode(image["data"]), PNG)

    def test_screenshot_rejects_non_png(self):
        self.controller.screenshot = lambda task_id: b"GIF89a"
        with self.assertLogs("kazeni.mcp", "ERROR"):
            result = self.tool("task_screenshot", {"task_id": "t-1"})
        self.assertTrue(result["isError"])

    def test_old_protocol_has_no_structured_content(self):
        old = request(0, "initialize", {"protocolVersion": "2024-11-05"})
        _, listed, called = run(self.controller, old, request(1, "tools/list"), call(2, "list_tasks"))
        self.assertNotIn("structuredContent", called["result"])
        self.assertTrue(all("title" not in t for t in listed["result"]["tools"]))

    def test_invalid_task_ids_never_reach_controller(self):
        for bad in ["", "../etc/passwd", "a b", "x" * 129, 7, None, "-flag", "t;rm -rf /"]:
            with self.subTest(task_id=bad):
                result = self.tool("task_status", {"task_id": bad})
                self.assertTrue(result["isError"])
        result = self.tool("task_status", {})
        self.assertTrue(result["isError"])
        self.assertEqual(self.controller.calls, [])

    def test_unexpected_arguments_rejected(self):
        for name, args in [
            ("submit_task", {"repo": "/home"}), ("submit_task", {"command": "sh"}),
            ("list_tasks", {"path": "/"}), ("task_screenshot", {"task_id": "t-1", "input": "click"}),
            ("submit_task", ["x"]),
        ]:
            with self.subTest(name=name, args=args):
                self.assertTrue(self.tool(name, args)["isError"])
        self.assertEqual(self.controller.calls, [])

    def test_unknown_tool_is_protocol_error(self):
        for name in ["exec", "type", "__init__", "_tool_list_tasks", None]:
            with self.subTest(name=name):
                (_, response) = run(self.controller, INIT, call(1, name, {}))
                self.assertEqual(response["error"]["code"], mcp.INVALID_PARAMS)

    def test_controller_errors_do_not_leak(self):
        self.assertEqual(self.tool("task_status", {"task_id": "missing"})["content"][0]["text"], "Unknown task")
        text = self.tool("cancel_task", {"task_id": "locked"})["content"][0]["text"]
        self.assertNotIn("/secret", text)
        self.controller.submit = mock.Mock(side_effect=RuntimeError("token=abc"))
        with self.assertLogs("kazeni.mcp", "ERROR"):
            result = self.tool("submit_task")
        self.assertTrue(result["isError"])
        self.assertNotIn("abc", json.dumps(result))

    def test_tool_error_message_is_shown(self):
        self.controller.submit = mock.Mock(side_effect=mcp.ToolError("Lease expired"))
        self.assertEqual(self.tool("submit_task")["content"][0]["text"], "Lease expired")


class Transport(unittest.TestCase):
    def test_parse_error_and_invalid_requests(self):
        responses = run(
            FakeController(), b"{not json", b"\xff\xfe", b"[" * 5000, b"[]", b'{"id":1,"method":"ping"}',
            request(True, "ping"), {"jsonrpc": "2.0", "id": 3, "method": "ping", "params": [1]},
        )
        codes = [r["error"]["code"] for r in responses]
        self.assertEqual(codes, [mcp.PARSE_ERROR, mcp.PARSE_ERROR, mcp.PARSE_ERROR, mcp.INVALID_REQUEST,
                                 mcp.INVALID_REQUEST, mcp.INVALID_REQUEST, mcp.INVALID_PARAMS])

    def test_notifications_and_responses_get_no_reply(self):
        responses = run(
            FakeController(), INITIALIZED,
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}},
            {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "submit_task"}},
            {"jsonrpc": "2.0", "id": 9, "result": {}}, b"", b"   ",
        )
        self.assertEqual(responses, [])

    def test_oversized_message_dropped_then_continues(self):
        big = json.dumps(request(1, "ping", {"pad": "x" * 500})).encode()
        with self.assertLogs("kazeni.mcp", "WARNING"):
            responses = run(FakeController(), big, request(2, "ping"), max_message_bytes=200)
        self.assertEqual(responses[0]["error"]["code"], mcp.INVALID_REQUEST)
        self.assertEqual(responses[1], {"jsonrpc": "2.0", "id": 2, "result": {}})

    def test_final_line_without_newline(self):
        responses = run(FakeController(), raw=json.dumps(request(1, "ping")).encode())
        self.assertEqual(responses, [{"jsonrpc": "2.0", "id": 1, "result": {}}])

    def test_output_is_one_json_object_per_line(self):
        controller = FakeController()
        controller.tasks["t-1"]["note"] = "line\nbreak ✓"
        out = io.BytesIO()
        stream = io.BytesIO((json.dumps(INIT) + "\n" + json.dumps(call(1, "list_tasks")) + "\n").encode())
        mcp.serve(controller, stream, out)
        lines = out.getvalue().split(b"\n")
        self.assertEqual(lines[-1], b"")
        self.assertEqual(len(lines), 3)

    def test_default_streams_keep_stdout_clean(self):
        controller = FakeController()

        def noisy():
            print("debug output from controller")
            return []

        controller.list_tasks = noisy
        stdin = io.TextIOWrapper(io.BytesIO((json.dumps(call(1, "list_tasks")) + "\n").encode()))
        stdout = io.TextIOWrapper(io.BytesIO())
        stderr = io.StringIO()
        with mock.patch.object(sys, "stdin", stdin), mock.patch.object(sys, "stdout", stdout), \
                mock.patch.object(sys, "stderr", stderr):
            mcp.serve(controller)
        lines = stdout.buffer.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0])["result"]["structuredContent"], {"tasks": []})
        self.assertIn("debug output", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
