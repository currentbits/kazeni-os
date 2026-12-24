"""Contract checks with a real project, its templates, Git index and owner state."""
import base64
from contextlib import contextmanager
import http.client
import json
import os
import socket
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

from kazeni import agent_workflows, studio_api, studio_ops
from kazeni.controller import Controller, record
from tests.test_studio_patch import PatchRepo


class Operations(PatchRepo):
    def setUp(self):
        super().setUp()
        self.api = studio_api.Service(self.mission, allow_private=True, allow_write=True)
        self.command = [sys.executable, "-m", "kazeni", "--repo", self.repo, "studio",
                        "--state-dir", self.mission.state_dir]
        self.graph = dict(agent_workflows.blank("hybrid", "QA"), prompt="Integrate.",
                          children=["Build", "Test", "Document"])

    def invoke(self, operation, **args):
        return json.loads(self.api.call(operation, args)[1])

    def test_owner_only_and_denied_operations(self):
        for private, write in ((False, False), (False, True), (True, False)):
            access = dict(allow_private=private, allow_write=write)
            api = studio_api.Service(self.mission, **access)
            if not private:
                self.assertEqual({op["name"] for op in api.operations()}, {"sessions", "capacity"})
            with self.assertRaises(PermissionError):
                studio_ops.call(self.mission, "save_workflow", {"workflow": self.graph}, **access)
            with self.assertRaises(PermissionError):
                api.call("save_workflow", {"workflow": self.graph})
        self.assertEqual(self.invoke("workflows")["items"], [])
        with patch.object(self.mission._owner, "task_id", self.task), self.assertRaises(PermissionError):
            self.invoke("sessions")
        with self.assertRaises(ValueError):
            self.invoke("sessions", limit=True)
        self.assertEqual(self.invoke("capacity")["running"], 0)

    def test_preview_requires_active_local_session_and_a_recent_frame(self):
        image = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        with self.assertRaises(ValueError):
            self.invoke("preview", session=self.task)
        with self.assertRaises(ValueError):
            self.invoke("preview", session="a" * 32)
        frame = self.task_dir / "desktop.png"
        with patch.object(self.mission._owner, "status", return_value=dict(mode="coding", state="running")):
            self.assertTrue(self.invoke("preview", session=self.task)["pending"])
            self.assertTrue((self.task_dir / "preview-capture").exists())
            frame.write_bytes(b"corrupt")
            with self.assertRaises(ValueError):
                self.invoke("preview", session=self.task)
            frame.write_bytes(base64.b64decode(image))
            result = self.invoke("preview", session=self.task)
            self.assertFalse(result["pending"])
            self.assertEqual(result["data"], image)
            server = studio_api.MCPServer(self.api)
            reply = server._tools_call(dict(name="studio_preview", arguments=dict(session=self.task)))
            metadata, block = reply["content"]
            self.assertEqual(block, dict(type="image", mimeType="image/png", data=image))
            self.assertNotIn(image, metadata["text"])
            os.utime(frame, (1, 1))
            self.assertEqual(self.invoke("preview", session=self.task), dict(pending=True))

    def test_workspace_revision_checks_and_explicit_notes(self):
        workspace = self.invoke("workspace_create", name="Release")
        key = workspace["id"]
        changed = self.invoke("workspace_notes", workspace=key, revision=workspace["revision"], notes="Private note")
        with self.assertRaises(ValueError):
            self.invoke("workspace_rename", workspace=key, revision=workspace["revision"], name="Old")
        options = dict(prompt="Write a changelog", model="studio", workspace_id=key)
        self.assertIsNone(self.invoke("plan_launch", **options)["settings"]["memory"])
        options["include_notes"] = True
        plan = self.invoke("plan_launch", **options)
        self.assertEqual(plan["settings"]["memory"], "Private note")
        renamed = self.invoke("workspace_rename", workspace=key, revision=changed["revision"], name="New")
        self.assertEqual(self.invoke("workspace_list")["items"], [renamed])
        cleared = self.invoke("workspace_notes", workspace=key, revision=renamed["revision"], notes="")
        with patch.object(self.mission, "launch_agent") as launch, self.assertRaises(ValueError):
            self.invoke("launch", reviewed=plan["token"], **options)
        launch.assert_not_called()
        with self.assertRaises(ValueError):
            self.invoke("workspace_delete", workspace=key, revision=renamed["revision"])
        self.invoke("workspace_delete", workspace=key, revision=cleared["revision"])
        self.assertEqual(self.invoke("workspace_list")["total"], 0)

    def test_redacted_sessions_recovery_and_remote_routing(self):
        record(self.task_dir, dict(self.status, created_at=100, expires_at=200))
        (self.task_dir / "title").write_text("Sensitive title")
        limited = studio_api.Service(self.mission, allow_private="false", allow_write=1)
        result = limited.call("sessions", {})[0]
        self.assertEqual(result["items"][0]["id"], self.task)
        self.assertNotIn("Sensitive title", str(result))
        with self.assertRaises(PermissionError):
            limited.call("set_recovery", {"enabled": True})
        self.assertFalse(self.invoke("remote_runs")["recovery"]["enabled"])
        self.assertTrue(self.invoke("set_recovery", enabled=True)["enabled"])
        self.assertEqual(self.invoke("recover")["results"], [])
        self.assertTrue(self.invoke("remote_runs")["recovery"]["enabled"])
        dispatch = dict(id="c" * 32, state="finished", title="Secret", chat=True)
        with patch.object(studio_ops.agent_dispatch, "cancel", return_value=dispatch) as cancel:
            self.assertNotIn("Secret", str(self.invoke("cancel", session=dispatch["id"])))
            cancel.assert_called_once_with(self.mission, dispatch["id"])
        with patch.object(self.mission, "cancel", return_value=self.status) as cancel:
            self.assertEqual(self.invoke("cancel", session=self.task)["kind"], "local")
            cancel.assert_called_once_with(self.task)

    def test_workflow_and_launch_review_stamps(self):
        result = self.invoke("validate_workflow", workflow=self.graph)
        self.assertEqual(result["lead_inputs"], [2])
        self.assertEqual(result["levels"], [0, 0, 1])
        for bad in (dict(self.graph, key="unexpected"), dict(self.graph, needs=[[1], [], []]),
                    dict(self.graph, needs=[[], [0], [0]])):
            with self.assertRaises(ValueError):
                self.invoke("save_workflow", workflow=bad)
        saved = self.invoke("save_workflow", workflow=self.graph)
        args = dict(template_id=saved["template_id"], model="test-model", team_chat=True)
        plan = self.invoke("plan_launch", **args)
        self.assertEqual(plan["settings"]["expected_commit"], self.commit)
        new = self.invoke("save_workflow", workflow=dict(self.graph, title="New name"), **saved)
        with patch.object(self.mission, "launch_fleet") as launch:
            with self.assertRaises(ValueError):
                self.invoke("launch", reviewed=plan["token"], **args)
            launch.assert_not_called()
        with self.assertRaises(ValueError):
            self.invoke("delete_workflow", **saved)
        plan = self.invoke("plan_launch", **args)
        with patch.object(Controller, "prepare", return_value="b" * 40), \
                patch.object(Controller, "_start") as start, self.assertRaisesRegex(ValueError, "project changed"):
            self.invoke("launch", reviewed=plan["token"], **args)
        start.assert_not_called()
        self.invoke("delete_workflow", **new)
        self.assertEqual(self.invoke("workflows")["total"], 0)

    def test_launch_requires_explicit_memory_and_rechecks_project(self):
        saved = self.invoke("save_memory", title="Conventions", text="Preferred command", pinned=True)
        options = dict(prompt="Propose tests", model="studio")
        plan = self.invoke("plan_launch", **options)
        self.assertNotIn("Preferred command", str(plan))
        options.update(memory_ids=[saved["id"]])
        old = self.invoke("plan_launch", **options)
        self.assertIn("Preferred command", old["settings"]["prompt"])
        self.invoke("save_memory", title="Conventions", text="New command", memory_id=saved["id"], stamp=saved["stamp"])
        with self.assertRaises(ValueError):
            self.invoke("delete_memory", memory_id=saved["id"], stamp=saved["stamp"])
        with patch.object(self.mission, "launch_agent") as launch:
            with self.assertRaises(ValueError):
                self.invoke("launch", reviewed=old["token"], **options)
            new = self.invoke("plan_launch", **options)
            self.git("commit", "--allow-empty", "-qm", "advance")
            with self.assertRaises(ValueError):
                self.invoke("launch", reviewed=new["token"], **options)
            launch.assert_not_called()
        with self.assertRaises(ValueError):
            self.invoke("plan_launch", **options, key="do not accept credentials")

    def test_review_apply_diff_and_index_update(self):
        data = self.export()
        self.assertEqual(self.invoke("patch", session=self.task)["patch"], data.decode())
        review = self.invoke("review_patch", session=self.task)
        self.assertEqual(review["files"][0]["path"], "old.txt")
        with self.assertRaises(ValueError):
            self.invoke("apply_patch", session=self.task, reviewed="0" * 64)
        self.assertFalse(self.git("status", "--porcelain"))
        self.invoke("apply_patch", session=self.task, reviewed=review["token"])
        self.assertFalse(self.git("diff", "--cached"))
        self.assertEqual(self.invoke("git_status")["items"][0]["path"], "old.txt")
        args = dict(path="old.txt", staged=False)
        diff = self.invoke("git_diff", **args)
        (self.repo / "old.txt").write_text("Newer edits")
        with self.assertRaises(ValueError):
            self.invoke("git_update_index", reviewed=diff["token"], **args)
        self.assertFalse(self.git("diff", "--cached"))
        for staged in (False, True):
            args["staged"] = staged
            diff = self.invoke("git_diff", **args)
            self.invoke("git_update_index", reviewed=diff["token"], **args)
            self.assertEqual(bool(self.git("diff", "--cached")), not staged)
        self.assertEqual(self.git("rev-parse", "HEAD").strip().decode(), self.commit)

    @contextmanager
    def server(self):
        with studio_api.http_server(self.api) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .025})
            thread.start()
            try:
                yield
            finally:
                server.shutdown()
                thread.join()

    def http(self, name=None, **args):
        path = "/v1/studio/operations"
        sock = socket.socket(socket.AF_UNIX)
        sock.settimeout(10)
        sock.connect(str(studio_api.socket_address(self.mission)))
        conn = http.client.HTTPConnection("localhost")
        conn.sock = sock
        try:
            if name:
                conn.request("POST", path + "/" + name, json.dumps(args), {"Content-Type": "application/json"})
            else:
                conn.request("GET", path)
            response = conn.getresponse()
            result = json.load(response)
            self.assertEqual(response.status, 200, result)
            return result
        finally:
            conn.close()

    def test_cli_http_and_mcp_share_operations_and_saved_state(self):
        cmd = self.command + ["--allow-private", "--allow-write"]
        cli = json.loads(subprocess.check_output([*cmd, "tools"]))
        with self.server():
            self.assertEqual(cli, self.http())
            saved = self.http("save_workflow", workflow=self.graph)
        args = [dict(method="initialize", params={"protocolVersion": "2025-06-18"}),
                dict(method="tools/list"), dict(method="tools/call", params={"name": "studio_workflows"})]
        payload = "".join(json.dumps(dict(item, id=i+1, jsonrpc="2.0")) + "\n" for i, item in enumerate(args))
        output = subprocess.check_output([*cmd, "mcp"], input=payload, text=True, timeout=15)
        _, tools, workflows = [json.loads(line)["result"] for line in output.splitlines()]
        self.assertEqual({tool["name"]: tool["inputSchema"] for tool in tools["tools"]},
                         {"studio_" + op["name"]: op["input_schema"] for op in cli["operations"]})
        result = json.loads(subprocess.check_output([*cmd, "call", "workflows"]))
        self.assertEqual(workflows["structuredContent"], result)
        self.assertEqual(result["items"][0]["stamp"], saved["stamp"])
