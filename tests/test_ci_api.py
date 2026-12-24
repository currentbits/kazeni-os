"""Contract tests for the CI HTTP and MCP entry points."""

import base64
import http.client
import io
import json
from pathlib import Path
import socket
import stat
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kazeni import ci_api

RUN = "a" * 24
NEW = "b" * 24
COMMIT = "c" * 40
WORKFLOW_COMMIT = "d" * 40
BINARY = bytes(range(256))


def record(run_id=RUN):
    return {
        "id": run_id, "commit": COMMIT, "workflow_commit": WORKFLOW_COMMIT, "filename": "verify.yml",
        "workflow_sha256": "e" * 64, "workflow": {"name": "Verify"},
        "jobs": {"verify": {"state": "success"}}, "state": "success", "event": None,
    }


class Engine:
    def __init__(self, path):
        self.owner = SimpleNamespace(repo=path / "repo", tasks=path / ("f" * 64))
        self.records = {RUN: record()}
        self.entries = ["=== verify [success] ===", "résultat"]
        self.cancelled = threading.Event()
        self.stopped = threading.Event()
        self.submissions = []

    def list(self):
        return list(self.records.values())

    def status(self, run_id):
        if run_id not in self.records:
            raise LookupError("Unknown CI run")
        return self.records[run_id]

    def logs(self, run_id, job=None):
        self.status(run_id)
        if job not in (None, "verify"):
            raise ValueError("Unknown job")
        yield from self.entries

    def artifact(self, run_id, job, name):
        self.status(run_id)
        if (job, name) != ("verify", "binary"):
            raise ValueError("Unknown artifact")
        return BINARY

    def cancel(self, run_id):
        run = self.status(run_id)
        self.cancelled.set()
        return run

    def run(self, manifest, *, event, retry_of, notify, cancelled, failed_only):
        self.submissions.append((manifest, event, retry_of, failed_only))
        run = dict(record(NEW), state="running")
        self.records[NEW] = run
        notify(run)
        while not cancelled() and not self.cancelled.wait(.01):
            pass
        self.records[NEW] = dict(run, state="cancelled")
        self.stopped.set()
        return self.records[NEW]


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, socket_path):
        super().__init__("localhost", timeout=5)
        self.socket_path = socket_path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self.socket_path))


class Fixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.engine = Engine(self.root)


class HTTP(Fixture):
    def call(self, method, path, body=None, headers=None):
        connection = UnixConnection(ci_api.socket_address(self.engine))
        try:
            if isinstance(body, dict):
                body = json.dumps(body)
                headers = {"Content-Type": "application/json", **(headers or {})}
            early_close = False
            try:
                connection.request(method, "/v1/ci" + path, body=body, headers=headers or {})
            except BrokenPipeError:
                # The server can reject the headers before the body is sent.
                early_close = True
            response = connection.getresponse()
            if early_close:
                self.assertIn(response.status, (413, 415))
            data = response.read()
            if response.headers["Content-Type"] == "application/json":
                data = json.loads(data)
            return response.status, data, response.headers
        finally:
            connection.close()

    def start(self, allow_run=False):
        self.path = ci_api.socket_address(self.engine)
        service = self.enterContext(ci_api.Service(self.engine, allow_run=allow_run))
        server = self.enterContext(ci_api.http_server(service, None))
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)

    def test_reads_fixed_repository_and_rejects_writes_by_default(self):
        self.start()
        self.assertTrue(self.path.is_socket())
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(self.call("GET", "/runs")[1]["runs"][0]["id"], RUN)
        self.assertEqual(self.call("GET", "/runs/" + RUN)[1], record())
        self.assertEqual(self.call("GET", "/runs/" + NEW)[0], 404)
        self.assertEqual(self.call("GET", f"/runs/{RUN}/logs?job=verify")[1],
                         {"entries": self.engine.entries, "next_offset": None})
        status, content, headers = self.call("GET", f"/runs/{RUN}/artifacts/verify/binary")
        self.assertEqual((status, content), (200, BINARY))
        self.assertEqual(headers["Content-Disposition"], 'attachment; filename="binary"')
        with patch.object(ci_api.ci, "plan", return_value={"workflow": {}}) as plan:
            self.assertEqual(self.call("POST", "/plan", {"workflow": "other.yml", "ref": "main"})[0], 200)
            plan.assert_called_once_with(self.engine.owner.repo, "main", "other.yml")
        with patch("kazeni.actions_import.import_committed", return_value={"yaml": None}) as translate:
            self.assertEqual(self.call("POST", "/import", {"workflow": "ci.yml", "partial": True})[:2],
                             (200, {"yaml": None}))
            translate.assert_called_once_with(self.engine.owner.repo, "ci.yml", "HEAD", partial=True)
            self.assertEqual(self.call("POST", "/import", {"workflow": "ci.yml", "partial": 1})[0], 400)
            self.assertEqual(self.call("POST", "/import", {"workflow": "ci.yml", "output": "x.yml"})[0], 400)
        self.assertEqual(self.call("POST", "/runs")[0], 403)
        self.assertEqual(self.call("POST", f"/runs/{RUN}/retry")[0], 403)
        self.assertEqual(self.call("POST", f"/runs/{RUN}/cancel")[0], 403)

    def test_request_validation_and_log_pagination(self):
        self.start()
        for fields in ({"repo": "/tmp"}, {"workflow": "../../verify.yml"}, {"image": "runner"},
                       {"event": "push"}, {"policy": "ignore"}, {"ref": 7}):
            self.assertEqual(self.call("POST", "/plan", fields)[0], 400)
        for query in ("?offset=1&offset=2", "?offset=invalid", "?limit=101", "?path=%2Fetc%2Fpasswd"):
            self.assertEqual(self.call("GET", "/runs" + query)[0], 400)
        self.assertEqual(self.call("POST", "/plan", "[" * (ci_api.MAX_REQUEST_BYTES + 1))[0], 413)
        self.assertEqual(self.call("POST", "/plan", headers={
            "Content-Length": str(ci_api.MAX_REQUEST_BYTES + 1),
            "Content-Type": "application/json",
        })[0], 413)
        self.assertEqual(self.call("POST", "/plan", "{}", {"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.call("GET", "/runs", headers={"Origin": "http://localhost"})[0], 403)
        self.assertEqual(self.call("GET", f"/runs/{RUN}/artifacts/verify/%2e%2e")[0], 400)
        self.engine.entries = ["α" * 16] * 4
        with patch.object(ci_api, "MAX_LOG_BYTES", 70):
            page = self.call("GET", f"/runs/{RUN}/logs")[1]
            self.assertEqual(page, {"entries": self.engine.entries[:2], "next_offset": 2})
            next_page = self.call("GET", f"/runs/{RUN}/logs?offset=2")[1]
            self.assertEqual(next_page, {"entries": self.engine.entries[2:], "next_offset": None})
        long_line = "😀" * (ci_api.MAX_LOG_ENTRY_CHARS * 3)
        self.engine.entries = [long_line]
        entries = []
        offset = 0
        for _ in range(3):
            page = self.call("GET", f"/runs/{RUN}/logs?offset={offset}")[1]
            entries.extend(page["entries"])
            offset = page["next_offset"]
        self.assertEqual("".join(entries), long_line)
        self.assertIsNone(offset)

    def test_socket_requires_private_parent_and_preserves_a_bound_socket(self):
        service = ci_api.Service(self.engine)
        open_directory = self.root / "shared"
        open_directory.mkdir(mode=0o755)
        with self.assertRaises(PermissionError):
            with ci_api.http_server(service, open_directory / "ci.sock"):
                self.fail("Server started in a public directory")
        alias = self.root / "alias"
        alias.symlink_to(open_directory, target_is_directory=True)
        with self.assertRaises(OSError):
            with ci_api.http_server(service, alias / "ci.sock"):
                self.fail("Server followed a socket directory symlink")
        path = ci_api.socket_address(self.engine)
        with ci_api.http_server(service, path):
            with self.assertRaises(OSError):
                with ci_api.http_server(service, path):
                    self.fail("Second server started on an existing socket")
            self.assertTrue(path.is_socket())
        self.assertFalse(path.exists())

    def test_run_returns_id_while_running_and_cancel_uses_engine(self):
        self.start(allow_run=True)
        with patch.object(ci_api.ci, "plan", return_value={"commit": COMMIT}):
            status, data, _ = self.call("POST", "/runs", {"ref": "main"})
        self.assertEqual((status, data["id"], data["state"]), (202, NEW, "running"))
        self.assertEqual(self.call("GET", f"/runs/{NEW}/logs")[0], 200)
        self.assertEqual(self.call("POST", f"/runs/{NEW}/retry")[0], 409)
        self.assertEqual(self.call("POST", f"/runs/{NEW}/cancel")[0], 200)
        self.assertTrue(self.engine.stopped.wait(1))
        self.assertEqual(self.call("GET", f"/runs/{NEW}")[1]["state"], "cancelled")


def request(id_, method, **params):
    return {"jsonrpc": "2.0", "id": id_, "method": method, "params": params}


class MCP(Fixture):
    def serve(self, *messages, allow_run=False):
        source = b"".join(json.dumps(message).encode() + b"\n" for message in messages)
        target = io.BytesIO()
        ci_api.serve_mcp(self.engine, allow_run=allow_run, stdin=io.BytesIO(source), stdout=target)
        return [json.loads(line) for line in target.getvalue().splitlines()]

    def test_read_only_and_binary_download(self):
        initialized, listing, artifact, denied, bad_path = self.serve(
            request(1, "initialize", protocolVersion="2025-11-25"),
            request(2, "tools/list"),
            request(3, "tools/call", name="ci_artifact", arguments={"run_id": RUN, "job": "verify", "name": "binary"}),
            request(4, "tools/call", name="ci_cancel", arguments={"run_id": RUN}),
            request(5, "tools/call", name="ci_list", arguments={"path": "/tmp"}),
        )
        self.assertEqual(initialized["result"]["serverInfo"]["name"], "kazeni-ci")
        self.assertEqual({tool["name"] for tool in listing["result"]["tools"]},
                         {"ci_plan", "ci_import", "ci_list", "ci_images", "ci_caches", "ci_containers", "ci_status",
                          "ci_logs", "ci_artifact"})
        self.assertEqual(base64.b64decode(artifact["result"]["structuredContent"]["data"]), BINARY)
        self.assertEqual(denied["error"]["code"], -32602)
        self.assertTrue(bad_path["result"]["isError"])

    def test_retry_uses_the_recorded_manifest_and_never_takes_event_input(self):
        event = {"event": "push", "commit": COMMIT}
        self.engine.records[RUN]["event"] = event
        manifest = {"commit": COMMIT, "workflow_sha256": record()["workflow_sha256"]}
        with patch.object(ci_api.ci, "plan", return_value=manifest) as plan:
            denied, invalid, retry = self.serve(
                request(1, "tools/call", name="ci_retry", arguments={"run_id": RUN, "event": event}),
                request(3, "tools/call", name="ci_retry", arguments={"run_id": RUN, "failed": "yes"}),
                request(2, "tools/call", name="ci_retry", arguments={"run_id": RUN, "failed": True}),
                allow_run=True,
            )
        self.assertTrue(denied["result"]["isError"])
        self.assertEqual(retry["result"]["structuredContent"]["id"], NEW)
        plan.assert_called_once_with(self.engine.owner.repo, COMMIT, "verify.yml", workflow_ref=WORKFLOW_COMMIT)
        self.assertIn("Invalid failed", invalid["result"]["content"][0]["text"])
        self.assertEqual(self.engine.submissions, [(manifest, event, RUN, True)])
        self.assertTrue(self.engine.stopped.is_set())

    def test_large_artifacts_need_the_http_download(self):
        with patch.object(ci_api, "MAX_MCP_ARTIFACT", len(BINARY) - 1):
            reply, = self.serve(request(1, "tools/call", name="ci_artifact",
                                        arguments={"run_id": RUN, "job": "verify", "name": "binary"}))
        self.assertTrue(reply["result"]["isError"])
        self.assertIn("256 bytes. MCP downloads are limited", reply["result"]["content"][0]["text"])

    def test_launch_limit_is_enforced_until_coordinator_exits(self):
        with patch.object(ci_api, "MAX_COORDINATORS", 1), patch.object(ci_api.ci, "plan", return_value={}):
            first, second = self.serve(
                request(1, "tools/call", name="ci_run"),
                request(2, "tools/call", name="ci_run"),
                allow_run=True,
            )
        self.assertEqual(first["result"]["structuredContent"]["state"], "running")
        self.assertTrue(second["result"]["isError"])
        self.assertIn("limit", second["result"]["content"][0]["text"].lower())
        self.assertEqual(len(self.engine.submissions), 1)
