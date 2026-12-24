"""One Studio client policy across CLI, HTTP, event streaming, stdio and TLS."""
from contextlib import contextmanager
import http.client
import json
import socket
import subprocess
import sys
import threading
from unittest.mock import patch

from kazeni import peers, studio_api
from kazeni.controller import record
from kazeni.mission import Mission
from tests.test_studio_patch import PatchRepo


@contextmanager
def running(listener):
    thread = threading.Thread(target=listener.serve_forever, kwargs=dict(poll_interval=.02))
    thread.start()
    try:
        yield
    finally:
        listener.shutdown()
        thread.join()


class StudioAccess(PatchRepo):
    def setUp(self):
        super().setUp()
        record(self.task_dir, dict(self.status, created_at=1, expires_at=2))
        self.command = [sys.executable, "-m", "kazeni", "--repo", self.repo, "studio",
                        "--state-dir", self.mission.state_dir, "--allow-private"]

    def http(self, service):
        self.enterContext(running(self.enterContext(studio_api.http_server(service))))
        return studio_api.socket_address(service.mission, service.worker)

    def get(self, address, path="/v1/studio/events", **headers):
        conn = http.client.HTTPConnection("localhost")
        self.addCleanup(conn.close)
        conn.sock = socket.socket(socket.AF_UNIX)
        conn.sock.settimeout(4)
        conn.sock.connect(str(address))
        conn.request("GET", path, headers=headers)
        return self.enterContext(conn.getresponse())

    def page(self, response):
        self.assertEqual(response.status, 200)
        for _ in range(50):
            line = response.readline()
            if line.startswith(b"id: "):
                cursor = line[4:].strip().decode()
                self.assertEqual(response.readline(), b"event: studio\n")
                data = json.loads(response.readline().removeprefix(b"data: "))
                self.assertEqual(data["cursor"], cursor)
                self.assertEqual(response.readline(), b"\n")
                return data
            self.assertTrue(line, "Stream ended early")
        self.fail("No event page")

    def test_scoped_discovery_calls_and_mcp(self):
        args = ["--allow-write", "--session", self.task, "--only", "patch", "--only", "reply"]
        listing = json.loads(subprocess.check_output([*self.command, *args, "tools"]))
        service = studio_api.Service(self.mission, allow_private=True, allow_write=True,
                                     only=["patch", "reply"], session=self.task)
        self.assertEqual(listing["operations"], service.operations())
        self.assertEqual(set(service.specs), {"patch", "reply"})
        for tool in listing["operations"]:
            self.assertEqual(tool["input_schema"]["properties"]["session"]["const"], self.task)
        server = studio_api.MCPServer(service)
        self.assertEqual(set(server.tools), {"studio_patch", "studio_reply"})
        other = "b" * 24
        with self.assertRaises(PermissionError):
            service.call("patch", dict(session=other))
        failed = server._tools_call(dict(name="studio_patch", arguments=dict(session=other)))
        self.assertTrue(failed["isError"])
        patch_text = self.export().decode()
        self.assertEqual(service.call("patch", dict(session=self.task))[0]["patch"], patch_text)
        address = self.http(service)
        self.assertEqual(json.load(self.get(address, "/v1/studio/operations")), listing)
        self.assertEqual(self.get(address).status, 404)
        with self.assertRaises(ValueError):
            studio_api.Service(self.mission, only=["unknown"])
        with self.assertRaises(ValueError):
            studio_api.Service(self.mission, session=other + "a" * 8)
        scoped = studio_api.Service(self.mission, allow_private=True, allow_write=True, session=self.task)
        self.assertTrue({"cancel", "broadcast", "team", "apply_patch", "events"}.isdisjoint(scoped.specs))
        self.assertNotIn("const", studio_api.Service(self.mission).specs["patch"]["required"]["session"])

    def test_sse_resume_and_parallel_requests(self):
        self.enterContext(patch.object(studio_api, "EVENT_INTERVAL", .04))
        address = self.http(studio_api.Service(self.mission, allow_private=True, only=["events"]))
        stream = self.get(address)
        self.assertTrue(stream.getheader("Content-Type").startswith("text/event-stream"))
        start = self.page(stream)
        self.assertTrue(start["reset"])
        self.assertEqual(start["items"][0]["id"], self.task)
        self.assertEqual(json.load(self.get(address, "/v1/studio/operations"))["operations"][0]["name"], "events")
        record(self.task_dir, dict(self.status, state="running", pending_package="tree"))
        change = self.page(stream)
        self.assertTrue(change["items"][0]["approval"])
        self.assertFalse(change["reset"])
        replay = self.page(self.get(address, **{"Last-Event-ID": start["cursor"]}))
        self.assertEqual(change, replay)
        cli = json.loads(subprocess.check_output([*self.command, "watch", "--once", "--cursor", start["cursor"]]))
        self.assertEqual(change, cli)
        self.assertEqual(self.get(address, Origin="http://example.invalid").status, 403)

    def test_stream_requires_private_and_rejects_bad_frames(self):
        self.assertEqual(self.get(self.http(studio_api.Service(self.mission))).status, 403)
        page = dict(cursor="bad\nline", items=[], more=False, reset=True)
        with self.assertRaises(ValueError):
            next(studio_api._event_pages(lambda *a: (page, "{}"), None, threading.Event()))

    def test_remote_watch_and_revocation_during_http_stream(self):
        worker = Mission(self.repo, state_dir=self.root / "other")
        listener = self.enterContext(peers.server(worker, port=0, loopback=True))
        self.enterContext(running(listener))
        peers.register(worker, "controller", *peers.identity(self.mission))
        peers.register(self.mission, "lab", *peers.identity(worker), address="127.0.0.1",
                       port=listener.server_address[1], loopback=True)
        peers.grant_studio(worker, "controller", ["events", "capacity"])
        remote = studio_api.Service(self.mission, worker="lab", allow_private=True, only=["events"])
        self.assertEqual(set(studio_api.MCPServer(remote).tools), {"studio_events"})
        address = self.http(remote)
        self.assertNotEqual(address, studio_api.socket_address(self.mission))
        stream = self.get(address)
        page = self.page(stream)
        self.assertEqual(page["items"], [])
        command = [*self.command, "--worker", "lab"]
        watch = json.loads(subprocess.check_output([*command, "watch", "--once"], timeout=10))
        self.assertEqual(watch, page)
        peers.revoke_studio(worker, "controller")
        self.assertNotIn(b"data:", stream.read())
        with self.assertRaises(PermissionError):
            remote.call("events", {})
