"""Private project overview and explicitly selected, pinned worker sessions."""
import json
import subprocess
import sys
from unittest.mock import patch

from kazeni import command_sources as sources, connect_devices, peers, studio_api
from kazeni.controller import record
from kazeni.mission import Mission
from tests import test_studio_ops
from tests.test_studio_access import running
from tests.test_studio_patch import PatchRepo


class Overview(PatchRepo):
    server = test_studio_ops.Operations.server
    http = test_studio_ops.Operations.http

    def setUp(self):
        super().setUp()
        record(self.task_dir, dict(self.status, created_at=1))
        self.api = studio_api.Service(self.mission, allow_private=True, only=["command_overview"])

    def test_only_private_owner_and_same_board_in_three_transports(self):
        with self.assertRaises(PermissionError):
            studio_api.Service(self.mission).call("command_overview", {})
        scoped = studio_api.Service(self.mission, session=self.task, allow_private=True)
        self.assertNotIn("command_overview", scoped.specs)
        cmd = [sys.executable, "-m", "kazeni", "--repo", self.repo, "studio",
               "--state-dir", self.mission.state_dir, "--allow-private", "--only", "command_overview"]
        via_cli = json.loads(subprocess.check_output([*cmd, "call", "command_overview"], timeout=12))
        with self.server():
            self.assertEqual(self.http("command_overview"), via_cli)
        messages = [dict(method="initialize", params={"protocolVersion": "2025-06-18"}),
                    dict(method="tools/call", params={"name": "studio_command_overview"})]
        payload = "".join(json.dumps(dict(item, id=i+1, jsonrpc="2.0")) + "\n" for i, item in enumerate(messages))
        output = subprocess.check_output([*cmd, "mcp"], input=payload, text=True, timeout=15)
        self.assertEqual(json.loads(output.splitlines()[-1])["result"]["structuredContent"], via_cli)
        self.assertEqual(via_cli["sessions"]["items"][0]["id"], self.task)

    def test_one_snapshot_priorities_paging_and_exact_focus(self):
        tasks = [dict(id="b"*24, state="closed", created_at=99),
                 dict(id="c"*24, state="running", created_at=30),
                 dict(id="a"*24, state="running", created_at=2, agent=dict(conversation=True, state="question",
                      prompt="hidden-prompt", reply_id="e"*32), pending_package="tree", request_id="f"*32)]
        with patch.object(self.mission, "tasks", return_value=tasks) as read:
            board = self.api.call("command_overview", {"limit": 1})[0]
            read.assert_called_once_with()
            self.assertEqual(board["sessions"]["items"][0]["id"], "a"*24)
            self.assertEqual(board["active"], 2)
            self.assertEqual(board["requests"]["total"], 2)
            self.assertNotIn("hidden-prompt", json.dumps(board))
            page = self.api.call("command_overview", dict(limit=1, focus="b"*24, request_offset=1))[0]
            self.assertEqual(page["sessions"]["offset"], 2)
            self.assertEqual(page["requests"]["items"][0]["kind"], "question")
            with self.assertRaises(LookupError):
                self.api.call("command_overview", dict(focus="d"*24))

    def test_no_implicit_contact_and_changed_registration_rejected_before_connection(self):
        other = Mission(self.repo, state_dir=self.root / "other")
        identity = peers.identity(other)
        peers.register(self.mission, "build", *identity, address="100.64.1.1")
        with patch.object(peers, "call") as call:
            board = sources.local_page(self.api, 0)
            [device] = board["workers"]
            peers.revoke(self.mission, "build")
            peers.register(self.mission, "build", *identity, address="100.64.1.1")
            with self.assertRaises(PermissionError):
                sources.open_worker(self.mission, device)
            call.assert_not_called()

    def test_list_and_single_session_grants_are_distinct_and_rechecked(self):
        client = Mission(self.repo, state_dir=self.root / "controller")
        listener = self.enterContext(peers.server(self.mission, port=0, loopback=True))
        self.enterContext(running(listener))
        peers.register(self.mission, "desk", *peers.identity(client))
        peers.register(client, "build", *peers.identity(self.mission), address="127.0.0.1",
                       port=listener.server_address[1], loopback=True)
        [device] = connect_devices.list_devices(client)
        peers.grant_studio(self.mission, "desk", ["sessions", "preview"])
        service, page = sources.open_worker(client, device)
        self.assertEqual(page["items"][0]["id"], self.task)
        self.assertNotIn("command_overview", service.specs)
        peers.grant_studio(self.mission, "desk", ["conversation"], session=self.task)
        with self.assertRaises(PermissionError):
            sources.worker_page(service, 0)
        service, page = sources.open_worker(client, device)
        self.assertEqual(set(service.specs), {"conversation"})
        self.assertEqual(page["items"][0]["id"], self.task)
        peers.revoke_studio(self.mission, "desk")
        with self.assertRaises(PermissionError):
            sources.worker_page(service, 0)
