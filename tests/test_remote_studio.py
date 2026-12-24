"""Remote Studio on an owner-selected project and the private gateway socket."""
from http.client import HTTPConnection
import json
import socket
import threading
import time
from unittest.mock import patch

from kazeni import coding, remote, studio_api, studio_ops
from tests.test_agent_studio import Project
from tests.test_remote import HOST, LOGIN


class BrowserStudio(Project):
    def setUp(self):
        super().setUp()
        self.gateway = remote.Gateway(self.mission)

    def pair(self, *permissions, **options):
        invite = self.gateway.invite(LOGIN, scopes=("studio", *permissions), **options)
        self.device = invite["id"]
        self.token = self.gateway.exchange(LOGIN, invite["code"])["token"]
        self.projects = self.gateway.call(LOGIN, self.token, dict(op="studio_projects"))["projects"]
        self.project = self.projects[0]["id"]

    def call(self, operation, **args):
        return self.gateway.call(LOGIN, self.token, dict(op="studio_" + operation, project=self.project, **args))

    def test_wrong_page_preserves_the_invitation(self):
        for scopes, expected, other in [(["studio"], "studio", "mission"), ([], "mission", "studio")]:
            code = self.gateway.invite(LOGIN, scopes=scopes)["code"]
            with self.assertRaises(remote.WrongClient):
                self.gateway.call(LOGIN, "", dict(op="pair", code=code, client=other))
            result = self.gateway.call(LOGIN, "", dict(op="pair", code=code, client=expected))
            self.assertIn("token", result)

    def test_project_switch_and_grant_boundaries(self):
        other = self.root / "other"
        self.git("worktree", "add", "-q", "--detach", str(other), "HEAD")
        self.pair(projects=[other])
        self.assertEqual([p["name"] for p in self.projects], ["host", "other"])
        first = self.project
        thread = studio_ops.thread(self.mission, self.task)
        studio_ops.update_thread(self.mission, self.task, thread["stamp"], draft="private draft", title="private title")
        status = self.call("status")
        self.assertEqual(status["tasks"][0]["title"], "Check the installer")
        chat = self.call("chat", task=self.task)
        self.assertEqual(chat["events"][-1]["text"], "Boot menu verified.")
        for secret in ("private draft", "private title", str(self.root), chat["prompt"]):
            self.assertNotIn(secret, json.dumps(status))
        self.assertNotIn("private", json.dumps(chat))
        self.project = self.projects[1]["id"]
        self.assertEqual(self.call("status")["tasks"], [])
        with self.assertRaises(LookupError):
            self.call("chat", task=self.task)
        self.pair()
        self.project = first
        with self.assertRaises(PermissionError):
            self.call("status")

    def test_grants_do_not_cross_interfaces(self):
        for scopes, options in [(("reply",), {}), (("studio", "approve"), {}),
                                (("studio",), dict(worker="lab")), (("studio", "control"), {}),
                                (("studio",), dict(task=self.task, projects=[self.repo]))]:
            with self.assertRaises(ValueError):
                self.gateway.invite(LOGIN, scopes=scopes, **options)
        invite = self.gateway.invite(LOGIN, scopes=["view"])
        token = self.gateway.exchange(LOGIN, invite["code"])["token"]
        with self.assertRaises(PermissionError):
            self.gateway.call(LOGIN, token, dict(op="studio_projects"))
        self.pair(task=self.task)
        self.assertEqual(self.call("status")["runs"], [])
        for op in ("reply", "frame", "take", "launch", "cancel", "approve", "connect_devices"):
            with self.assertRaises(PermissionError):
                self.call(op)
        with self.assertRaises(PermissionError):
            self.gateway.call(LOGIN, self.token, dict(op="status"))
        self.pair("manage", "reply", task=self.task)
        with self.assertRaises(PermissionError):
            self.call("launch", mode="coding", commit=self.commit)
        with self.assertRaises(PermissionError):
            self.call("cancel", task=self.task)
        with self.assertRaises(PermissionError):
            self.call("chat", task="b"*24)
        with self.assertRaises(ValueError):
            self.call("chat", task="a"*32)

    def test_manage_requires_the_reviewed_commit_and_a_running_standalone_task(self):
        self.pair("manage")
        with (patch.object(remote, "Controller") as controller, patch.object(remote, "reserve") as reserve):
            controller.return_value.prepare.return_value = self.commit
            controller.return_value._start.return_value = dict(id=self.task)
            with self.assertRaises(ValueError):
                self.call("launch", mode="coding", commit="0"*40)
            reserve.assert_not_called()
            self.assertEqual(self.call("launch", mode="coding", commit=self.commit), dict(id=self.task))
            self.assertEqual(controller.return_value._start.call_args.args[0], self.commit)
        row = dict(self.status, state="running", parent_id="b"*24)
        with (patch.object(self.mission._owner, "status", return_value=row),
              patch.object(self.mission, "cancel") as cancel):
            with self.assertRaises(PermissionError):
                self.call("cancel", task=self.task)
            cancel.assert_not_called()
            row.pop("parent_id")
            self.call("cancel", task=self.task)
            cancel.assert_called_once_with(self.task)

    def test_late_revocation_discards_result(self):
        self.pair()
        def revoke(*args):
            self.gateway.revoke(self.device)
            return dict(prompt="private")
        with patch.object(studio_ops, "live_conversation", revoke), self.assertRaises(remote.Unauthorized):
            self.call("chat", task=self.task)

    def test_input_needs_recent_frame_for_this_vm_and_device(self):
        self.pair("view", "control")
        row = dict(self.status, state="running", vm_pid=42)
        frame = dict(pending=False, data="example", captured_at=time.time())
        with (patch.object(self.mission._owner, "status", return_value=row),
              patch.object(studio_ops, "preview", return_value=frame),
              patch.object(coding, "operator_action", return_value=dict(ok=True)) as action):
            with self.assertRaises(ValueError):
                self.call("take", task=self.task)
            self.call("frame", task=self.task)
            self.call("take", task=self.task)
            self.assertEqual(action.call_args.args[2], "browser/" + self.device)
            self.assertGreater(action.call_args.kwargs["live_until"], time.monotonic())
            row.update(vm_pid=43)
            with self.assertRaises(ValueError):
                self.call("key", task=self.task, key="esc")
            row.update(vm_pid=42)
            self.pair("view", "control")
            with self.assertRaises(ValueError):
                self.call("take", task=self.task)
            frame.update(captured_at=time.time()-60)
            self.assertTrue(self.call("frame", task=self.task)["pending"])
            self.call("release", task=self.task)
            self.assertEqual(action.call_count, 2)

    def test_http_reply_at_limit_and_exact_turn(self):
        self.pair("reply", task=self.task)
        service = self.enterContext(remote.server(self.gateway, HOST))
        thread = threading.Thread(target=service.serve_forever, args=(.01,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(service.shutdown)
        def post(text, turn):
            with socket.socket(socket.AF_UNIX) as sock:
                sock.connect(service.server_address)
                conn = HTTPConnection(HOST)
                conn.sock = sock
                body = dict(op="studio_reply", project=self.project, task=self.task, turn=turn, text=text)
                conn.request("POST", "/api", json.dumps(body), {"Origin": "https://" + HOST,
                             "Content-Type": "application/json", "Tailscale-User-Login": LOGIN,
                             "Authorization": "Bearer " + self.token})
                reply = conn.getresponse()
                reply.read()
                return reply.status
        turn = "c" * 32
        (self.task_dir / "agent.json").write_text(json.dumps(dict(
            conversation=True, state="question", reply_id=turn, step=1, limit=3)))
        row = dict(self.status, state="running", expires_at=time.time()+60)
        text = "é"*2048
        with patch.object(self.mission._owner, "status", return_value=row):
            self.assertEqual(post(text, "b"*32), 400)
            self.assertEqual(post(text+"a", turn), 400)
            self.assertEqual(post(text, turn), 200)
            self.assertEqual(post("duplicate", turn), 400)
        self.assertEqual(json.loads((self.task_dir / "conversation.reply").read_bytes()), [turn, text])
        audit = (self.gateway.db.parent / "access.jsonl").read_text()
        self.assertIn("studio_reply", audit)
        for value in (turn, text, self.token, LOGIN, "duplicate"):
            self.assertNotIn(value, audit)

    def test_owner_administration(self):
        args = dict(login=LOGIN, session=self.task, view=True)
        with self.assertRaises(studio_api.RequestError):
            self.api.call("connect_browser_invite", args)
        admin = studio_api.Service(self.mission, allow_private=True, allow_admin=True)
        with self.assertRaises(PermissionError):
            admin.call("connect_browser_invite", args)
        writer = studio_api.Service(self.mission, allow_private=True, allow_admin=True, allow_write=True)
        invite = writer.call("connect_browser_invite", args)[0]
        token = self.gateway.exchange(LOGIN, invite["code"])["token"]
        row, = admin.call("connect_browser_grants", {})[0]["items"]
        self.assertEqual(row["scopes"], ["status", "studio", "view"])
        self.assertFalse({"code", "token", "challenge"} & row.keys())
        writer.call("connect_browser_revoke", dict(device=invite["id"]))
        with self.assertRaises(remote.Unauthorized):
            self.gateway.grant(LOGIN, token)
