"""Remote Studio device lifetime, project boundaries and owner transports."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import json
import socket
import subprocess
import sys
import threading
import time
from unittest.mock import patch

from kazeni import remote, studio_api
from tests import test_studio_ops
from tests.test_remote import HOST, LOGIN
from tests.test_agent_studio import Project
from tests.test_studio_patch import PatchRepo

RESUME = dict(op="resume", client="studio")


class Device(PatchRepo):
    def setUp(self):
        super().setUp()
        self.gateway = remote.Gateway(self.mission)
        self.listener = self.enterContext(remote.server(self.gateway, HOST))
        thread = threading.Thread(target=self.listener.serve_forever, args=(.01,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.listener.shutdown)

    def post(self, body, cookie="", login=LOGIN, token="", origin="https://" + HOST):
        headers = {"Content-Type": "application/json", "Origin": origin, "Tailscale-User-Login": login}
        if cookie:
            headers["Cookie"] = cookie
        if token:
            headers["Authorization"] = "Bearer " + token
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(5)
            sock.connect(self.listener.server_address)
            conn = HTTPConnection(HOST)
            conn.sock = sock
            try:
                conn.request("POST", "/api", json.dumps(body), headers)
            except BrokenPipeError:
                # The gateway can finish rejecting the Origin before the body is sent.
                if origin == "https://" + HOST:
                    raise
            reply = conn.getresponse()
            return reply.status, json.load(reply), reply.getheader("Set-Cookie")

    def pair(self, days=2, remember=True):
        self.invite = self.gateway.invite(LOGIN, scopes=["studio"], remember_days=days)
        status, reply, cookie = self.post(dict(op="pair", client="studio", remember=remember,
                                              code=self.invite["code"]))
        self.assertEqual(status, 200)
        return reply, cookie

    def test_both_sides_must_opt_in(self):
        for days in (0, 31, True, 2.5):
            with self.assertRaises(ValueError):
                self.gateway.invite(LOGIN, scopes=["studio"], remember_days=days)
        with self.assertRaises(ValueError):
            self.gateway.invite(LOGIN, remember_days=2)
        for days, remember in ((None, True), (2, False)):
            result, cookie = self.pair(days, remember)
            self.assertIsNone(cookie)
            self.assertFalse(result["remembered"])
            self.assertLessEqual(result["expires"], time.time() + 1800)
        code = self.gateway.invite(LOGIN, scopes=["studio"], remember_days=1)["code"]
        body = dict(op="pair", client="studio", code=code)
        self.assertEqual(self.post(dict(body, remember=1))[0], 400)
        self.assertEqual(self.post(body)[0], 200)

    def test_restart_rotation_origin_and_logout(self):
        result, header = self.pair()
        self.assertTrue(result["remembered"])
        self.assertEqual(result["expires"], result["remember_until"])
        self.assertGreater(result["expires"], time.time() + 86400)
        self.assertTrue(header.startswith("__Host-kazeni-"))
        for flag in ("Secure", "HttpOnly", "SameSite=Strict", "Path=/"):
            self.assertIn(flag, header.split("; "))
        cookie = header.split(";")[0]
        secret = cookie.split("=")[1]
        self.assertNotIn(secret, json.dumps(result))
        for value in (secret, result["token"], self.invite["code"]):
            self.assertNotIn(value.encode(), self.gateway.db.read_bytes())
            self.assertNotIn(value, (self.gateway.db.parent / "access.jsonl").read_text())
        self.listener.gateway = remote.Gateway(self.mission)
        status, denied, issued = self.post(RESUME, cookie, origin="https://other.invalid")
        self.assertEqual(status, 403)
        self.assertEqual(denied, {"error": "Origin or Tailscale identity rejected"})
        self.assertIsNone(issued)
        self.assertEqual(self.post(RESUME, cookie, login="other")[0], 401)
        self.assertEqual(self.post(RESUME, cookie + "; " + cookie)[0], 401)
        self.assertEqual(self.post(dict(op="studio_dashboard"), cookie)[0], 401)
        with self.assertRaises(remote.Unauthorized):
            self.gateway.resume(LOGIN, HOST + "1", secret)
        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(lambda _: self.post(RESUME, cookie), range(2)))
        self.assertEqual(sorted(row[0] for row in replies), [200, 401])
        _, new, fresh = min(replies, key=lambda row: row[0])
        self.assertEqual(new["expires"], result["expires"])
        self.assertNotEqual(new["token"], result["token"])
        self.assertNotEqual(fresh.split(";")[0], cookie)
        self.assertEqual(self.post(RESUME, cookie)[0], 401)
        self.assertEqual(self.post(dict(op="studio_projects"), token=result["token"])[0], 401)
        self.assertEqual(self.post(dict(op="studio_projects"), token=new["token"])[0], 200)
        status, _, clear = self.post(dict(op="logout"), fresh.split(";")[0], token=new["token"])
        self.assertEqual(status, 200)
        self.assertIn("Max-Age=0", clear)
        self.assertEqual(self.post(RESUME, fresh.split(";")[0])[0], 401)
        self.assertEqual(self.gateway.grants(), [])

    def test_existing_model_grants_remain_local_and_temporary(self):
        grant = self.gateway.invite(LOGIN, scopes=["studio", "agent"], model="legacy")
        with self.gateway.connect() as db:
            db.execute("ALTER TABLE browser_models DROP COLUMN provider")
            db.execute("DROP TABLE browser_remember")
        self.listener.gateway = remote.Gateway(self.mission)
        status, reply, header = self.post(dict(op="pair", client="studio", code=grant["code"], remember=True))
        self.assertEqual(status, 200)
        self.assertEqual(reply["provider"], "local")
        self.assertEqual(reply["model"], "legacy")
        self.assertIsNone(header)
        self.assertFalse(reply["remembered"])

    def test_owner_revoke_and_expiry(self):
        result, header = self.pair()
        cookie = header.split(";")[0]
        with patch("kazeni.remote.time.time", return_value=result["expires"]):
            self.assertEqual(self.post(RESUME, cookie)[0], 401)
            self.assertEqual(self.post(dict(op="studio_projects"), token=result["token"])[0], 401)
        self.gateway.revoke(self.invite["id"])
        self.assertEqual(self.post(RESUME, cookie)[0], 401)


class Hub(Project):
    server = test_studio_ops.Operations.server
    http = test_studio_ops.Operations.http

    def setUp(self):
        super().setUp()
        self.gateway = remote.Gateway(self.mission)
        self.api = studio_api.Service(self.mission, allow_private=True, allow_admin=True, allow_write=True)

    def pair(self, *permissions, **options):
        invite = self.gateway.invite(LOGIN, scopes=["studio", *permissions], **options)
        self.device = invite["id"]
        result = self.gateway.exchange(LOGIN, invite["code"])
        self.token = result["token"]
        self.project = self.call("projects")["projects"][0]["id"]
        return result

    def call(self, operation, **args):
        return self.gateway.call(LOGIN, self.token, dict(op="studio_" + operation, **args))

    def test_dashboard_uses_only_granted_sessions_and_pinned_roots(self):
        other = self.root / "other"
        self.git("worktree", "add", "-q", "--detach", str(other), "HEAD")
        self.pair(projects=[other])
        a, b = self.call("dashboard")["projects"]
        self.assertTrue(a["available"] and b["available"])
        self.assertEqual(a["tasks"][0]["id"], self.task)
        self.assertEqual(b["tasks"], [])
        other.rename(self.root / "moved")
        rows = self.api.call("connect_browser_dashboard", dict(device=self.device))[0]["projects"]
        self.assertEqual(rows[1], dict(id=b["id"], name="other", available=False))
        self.assertNotIn(str(self.root), json.dumps(rows))
        self.pair(task=self.task)
        with patch.object(self.mission, "ci_runs", side_effect=AssertionError), \
                patch.object(self.mission._owner, "list_tasks", side_effect=AssertionError):
            row, = self.call("dashboard")["projects"]
        self.assertEqual(row["runs"], [])
        self.assertEqual([task["id"] for task in row["tasks"]], [self.task])
        with self.assertRaises(ValueError):
            self.call("dashboard", project=b["id"])

    def test_host_pressure_stays_out_of_existing_browser_summaries(self):
        report = dict(active=0, limit=2, pressure=dict(reason="Host is busy"))
        for scopes in ((), ("resources",)):
            self.pair(*scopes)
            with patch.object(self.mission, "resources", side_effect=lambda *args, **kwargs: dict(report)), \
                    patch("kazeni.scheduler.summary", side_effect=lambda *args, **kwargs: dict(report)):
                rows = [self.call("status", project=self.project), *self.call("dashboard")["projects"]]
                # Mission Control invitations read the plain status operation.
                plain = self.gateway.exchange(LOGIN, self.gateway.invite(LOGIN)["code"])["token"]
                rows.append(self.gateway.call(LOGIN, plain, dict(op="status")))
            self.assertTrue(all("limit" in row["resources"] for row in rows if "resources" in row))
            self.assertNotIn("Host is busy", json.dumps(rows))
        with self.server():
            grant = self.http("connect_browser_invite", login=LOGIN, resources=True)
            rows = self.http("connect_browser_grants")["items"]
            self.assertIn("resources", next(row for row in rows if row["id"] == grant["id"])["scopes"])

    def test_git_review_permissions_and_replay(self):
        for scopes, options in [(("index",), {}), (("commit",), {}), (("git",), {"task": self.task})]:
            with self.assertRaises(ValueError):
                self.pair(*scopes, **options)
        self.pair("files", "edit")
        with self.assertRaises(PermissionError):
            self.call("git_status", project=self.project, offset=0)
        (self.repo / "old.txt").write_text("Edited\n")
        self.pair("git")
        args = dict(path="old.txt", staged=False, project=self.project)
        token = self.call("git_diff", **args)["token"]
        with self.assertRaises(PermissionError):
            self.call("git_update_index", **args, reviewed=token)
        self.pair("git", "index")
        args["project"] = self.project
        with self.assertRaises(ValueError):
            self.call("git_update_index", **args, reviewed=token)
        token = self.call("git_diff", **args)["token"]
        self.assertTrue(self.call("git_update_index", **args, reviewed=token)["staged"])
        with self.assertRaises(ValueError):
            self.call("git_update_index", **args, reviewed=token)
        with self.assertRaises(PermissionError):
            self.call("git_review_commit", project=self.project, message="test")

    def test_hosted_launch_uses_owner_selection(self):
        self.assertEqual(self.pair("agent", provider="anthropic", model="selected")["provider"], "anthropic")
        args = dict(project=self.project, title="", prompt="test", turns=1, minutes=2)
        with patch("kazeni.vault.lookup", return_value="trial-secret") as key, \
                patch.object(self.mission, "launch_agent", return_value={"id": self.task}) as launch:
            with self.assertRaises(ValueError):
                self.call("plan_agent", provider="openai", **args)
            plan = self.call("plan_agent", **args)
            key.assert_not_called()
            self.assertEqual(plan["provider"], "anthropic")
            self.call("create_agent", reviewed=plan["token"], **args)
            self.assertEqual(launch.call_args.kwargs["key"], "trial-secret")
            self.assertNotIn("trial-secret", json.dumps(self.gateway.grants()))

    def test_admin_can_fix_provider_without_reading_credentials(self):
        request = dict(login=LOGIN, git=True, index=True, commit=True, remember_days=7,
                       provider="openai", model="selected", agent=True)
        with patch("kazeni.vault.lookup") as key, self.server():
            invite = self.http("connect_browser_invite", **request)
            grant, = self.http("connect_browser_grants")["items"]
            self.assertEqual(grant["id"], invite["id"])
            self.assertEqual(grant["provider"], "openai")
            self.assertTrue({"git", "index", "commit"} <= set(grant["scopes"]))
            self.assertTrue(grant["remember_until"] > time.time() + 6 * 86400)
            self.assertFalse(grant["remembered"])
            review = self.http("connect_plan_agent", provider="openai", model="selected",
                               prompt="Verify the installer", turns=2, minutes=5)
            self.assertEqual(review["commit"], self.commit)
            key.assert_not_called()

    def test_cli_http_mcp_share_reviewed_git(self):
        (self.repo / "old.txt").write_text("Reviewed\n")
        cmd = [sys.executable, "-m", "kazeni", "--repo", self.repo, "studio", "--state-dir",
               self.mission.state_dir, "--allow-admin", "--allow-private", "--allow-write"]
        status = json.loads(subprocess.check_output([*cmd, "call", "connect_git_status"], timeout=15))
        self.assertEqual(status["items"][0]["path"], "old.txt")
        args = dict(path="old.txt", staged=False)
        with self.server():
            args["reviewed"] = self.http("connect_git_diff", **args)["token"]
        calls = [dict(method="initialize", params={"protocolVersion": "2025-06-18"}),
                 dict(method="tools/call", params=dict(name="studio_connect_git_update_index", arguments=args))]
        data = "".join(json.dumps(dict(item, id=i+1, jsonrpc="2.0"))+"\n" for i, item in enumerate(calls))
        output = subprocess.check_output([*cmd, "mcp"], input=data, text=True, timeout=15)
        self.assertFalse(json.loads(output.splitlines()[-1])["result"]["isError"])
        self.assertEqual(self.git("show", ":old.txt"), b"Reviewed\n")
