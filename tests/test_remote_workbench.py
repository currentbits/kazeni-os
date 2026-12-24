"""Remote development grants, exact reviews, owner transports and guest isolation."""
import json
import subprocess
import sys
import time
from unittest.mock import patch

from kazeni import remote, remote_workbench, studio_api
from tests import test_studio_ops
from tests.test_remote import LOGIN
from tests.test_studio_patch import PatchRepo


class Workbench(PatchRepo):
    server = test_studio_ops.Operations.server
    http = test_studio_ops.Operations.http

    def setUp(self):
        super().setUp()
        self.gateway = remote.Gateway(self.mission)
        self.plan = dict(prompt="Fix this file", title="", turns=4, minutes=12)

    def pair(self, *permissions, **options):
        invite = self.gateway.invite(LOGIN, scopes=("studio", *permissions), **options)
        result = self.gateway.exchange(LOGIN, invite["code"])
        self.device = invite["id"]
        self.token = result["token"]
        projects = self.gateway.call(LOGIN, self.token, dict(op="studio_projects"))["projects"]
        self.project = projects[0]["id"]
        return result

    def call(self, operation, **args):
        return self.gateway.call(LOGIN, self.token, dict(op="studio_" + operation, project=self.project, **args))

    def test_scopes_are_opt_in(self):
        self.pair("view", "control", "manage", "reply")
        for op in ("plan_agent", "create_agent", "files", "read_file", "save_file",
                   "patch", "review_patch", "apply_patch", "terminal"):
            with self.assertRaises(PermissionError):
                self.call(op)
        for scopes, args in [
                (["edit"], {}), (["review", "apply"], {"task": self.task}), (["apply"], {}),
                (["files"], {"task": self.task}), (["agent"], {}), ([], {"model": "trial"}),
                (["agent"], {"model": "trial", "task": self.task}),
                (["agent"], {"model": "trial", "endpoint": "https://example.invalid"})]:
            with self.assertRaises(ValueError):
                self.pair(*scopes, **args)
        with self.assertRaises(ValueError):
            self.gateway.invite(LOGIN, scopes=["terminal"])

    def summary(self, **pressure):
        report = dict(total_mib=24000, available_mib=9000, active=1, limit=2, queued=3, reason="busy", quotas={"secret": 1})
        if pressure:
            report["pressure"] = pressure
        return patch("kazeni.scheduler.summary", return_value=report)

    def test_host_resources_have_their_own_read_only_scope(self):
        others = [scope for scope in remote.STUDIO_SCOPES if scope not in ("studio", "resources")]
        self.pair("view", "control", "manage", *others, model="trial")
        with self.assertRaises(PermissionError):
            self.call("resources")
        with self.assertRaises(ValueError):
            self.pair("resources", task=self.task)
        self.assertEqual(remote_workbench.FIELDS["resources"], ())
        self.assertFalse([op for op in remote_workbench.FIELDS if "reclaim" in op or "storage" in op])
        self.pair("resources")
        for op in ("storage", "plan_reclaim", "reclaim", "storage_policy", "connect_reclaim"):
            with self.assertRaises(PermissionError):
                self.call(op)
        with self.assertRaises(ValueError):
            self.call("resources", days=0)
        with self.assertRaises(PermissionError):
            self.call("git_status", offset=0)

    def test_host_resources_reveal_totals_without_identities(self):
        (self.task_dir / "desktop.png").write_bytes(b"p" * 5000)
        self.pair("resources")
        stall = {"some": {"avg10": 40.0, "avg60": 12.34}, "full": {"avg10": 1.0, "avg60": 1.0}}
        with self.summary(memory=stall, io=None, disk_free_mib=5, swap_mib=7, reason="Waiting for disk space"):
            result = self.call("resources")
        self.assertEqual(result["memory"], dict(available_mib=9000, total_mib=24000))
        self.assertEqual(result["vms"], dict(active=1, limit=2, queued=3))
        self.assertEqual(result["pressure"], dict(reported=True, reason="Waiting for disk space", memory=12.3, io=None))
        self.assertGreater(result["storage"]["screenshots"], 0)
        self.assertEqual(set(result), {"memory", "disk", "pressure", "vms", "storage"})
        text = json.dumps(result)
        for private in (str(self.root), self.repo.name, self.task, self.mission._owner.tasks.name, "secret"):
            self.assertNotIn(private, text)
        for reason in (f"No space in {self.root / 'state'}", ["unexpected"]):
            with self.summary(memory="bad", reason=reason):
                pressure = self.call("resources")["pressure"]
            self.assertEqual(pressure, dict(reported=True, reason="Waiting for host resources", memory=None, io=None))
        with self.summary():
            self.assertEqual(self.call("resources")["pressure"],
                             dict(reported=False, reason=None, memory=None, io=None))

    def test_host_storage_is_not_measured_on_every_refresh(self):
        self.pair("resources")
        with patch("kazeni.storage.totals", return_value={"vm": 1}) as totals:
            self.call("resources")
            self.call("resources")
            totals.assert_called_once()

    def test_owner_fixed_model_and_single_use_launch(self):
        endpoint = "http://127.0.0.1:8082/v1"
        result = self.pair("agent", model="studio", endpoint=endpoint)
        self.assertEqual(result["model"], "studio")
        self.assertNotIn(endpoint, json.dumps(result))
        with self.assertRaises(ValueError):
            self.call("plan_agent", **self.plan, model="other")
        preview = self.call("plan_agent", **self.plan)
        self.assertEqual(preview["commit"], self.commit)
        self.assertNotIn(endpoint, json.dumps(preview))
        with patch.object(self.mission, "launch_agent", return_value={"id": self.task}) as launch:
            with self.assertRaises(ValueError):
                self.call("create_agent", **dict(self.plan, minutes=60), reviewed=preview["token"])
            preview = self.call("plan_agent", **self.plan)
            args = dict(self.plan, reviewed=preview["token"])
            self.assertEqual(self.call("create_agent", **args), {"id": self.task})
            self.assertEqual(launch.call_args.kwargs["endpoint"], endpoint)
            self.assertEqual(launch.call_args.kwargs["expected_commit"], self.commit)
            self.assertTrue(launch.call_args.kwargs["chat"])
            with self.assertRaises(ValueError):
                self.call("create_agent", **args)
            launch.assert_called_once()
        self.assertNotIn(self.plan["prompt"], (self.gateway.db.parent / "access.jsonl").read_text())

    def test_launch_rechecks_head_and_grant(self):
        self.pair("agent", model="trial")
        plan = self.call("plan_agent", **self.plan)
        self.git("commit", "--allow-empty", "-qm", "changed")
        with patch.object(self.mission, "launch_agent") as launch:
            with self.assertRaises(ValueError):
                self.call("create_agent", **self.plan, reviewed=plan["token"])
            plan = self.call("plan_agent", **self.plan)
            self.pair("agent", model="trial")
            with self.assertRaises(ValueError):
                self.call("create_agent", **self.plan, reviewed=plan["token"])
            launch.assert_not_called()

    def test_read_only_and_edit(self):
        self.pair("files")
        self.assertEqual(self.call("files", query="old", offset=0)["items"], ["old.txt"])
        doc = self.call("read_file", path="old.txt")
        args = dict(doc, text="Working tree only\n")
        with self.assertRaises(PermissionError):
            self.call("save_file", **args)
        self.pair("files", "edit")
        self.assertNotEqual(self.call("save_file", **args)["stamp"], doc["stamp"])
        with self.assertRaises(ValueError):
            self.call("save_file", **args)
        self.assertEqual(self.git("diff", "--cached"), b"")
        self.assertNotIn("Working tree only", (self.gateway.db.parent / "access.jsonl").read_text())

    def test_patch_review_and_application_are_separate(self):
        patch_text = self.export().decode()
        self.pair("review", task=self.task)
        self.assertEqual(self.call("patch", task=self.task)["patch"], patch_text)
        with self.assertRaises(PermissionError):
            self.call("review_patch", task=self.task)
        self.pair("review", "apply")
        review = self.call("review_patch", task=self.task)
        self.assertEqual(review["patch"], patch_text)
        target = self.repo / "old.txt"
        before = target.read_bytes()
        target.write_text("owner edits")
        with self.assertRaises(ValueError):
            self.call("apply_patch", task=self.task, reviewed=review["token"])
        self.assertEqual(target.read_text(), "owner edits")
        target.write_bytes(before)
        review = self.call("review_patch", task=self.task)
        self.assertTrue(self.call("apply_patch", task=self.task, reviewed=review["token"])["applied"])
        self.assertIn("Revised", target.read_text())
        self.assertEqual(self.git("diff", "--cached"), b"")

    def test_guest_terminal_is_bound_and_revoked(self):
        self.pair("terminal", task=self.task)
        args = dict(task=self.task, action="open", handle="", data="")
        row = dict(self.status, state="running", expires_at=time.time()+180, vm_pid=18)
        with (patch.object(self.mission._owner, "status", return_value=row),
              patch.object(self.mission, "terminal", return_value=dict(ok=True, output=b"guest", running=True)) as term):
            with self.assertRaises(PermissionError):
                self.call("terminal", **dict(args, task="b"*24))
            live = self.call("terminal", **args)
            self.assertIn("guest", live["screen"])
            self.call("terminal", **dict(args, action="write", handle=live["handle"], data="example-input"))
            self.gateway.revoke(self.device)
            self.assertEqual(term.call_args.args[1], "close")
            self.assertEqual(term.call_args.kwargs["session"], live["handle"])
        audit = (self.gateway.db.parent / "access.jsonl").read_text()
        self.assertNotIn("example-input", audit)
        self.assertNotIn(live["handle"], audit)

    def test_owner_cli_http_mcp_share_file_stamps(self):
        self.api = studio_api.Service(self.mission, allow_private=True, allow_admin=True, allow_write=True)
        cmd = [sys.executable, "-m", "kazeni", "--repo", self.repo, "studio", "--state-dir",
               self.mission.state_dir, "--allow-admin", "--allow-private", "--allow-write"]
        doc = json.loads(subprocess.check_output([*cmd, "call", "connect_read_file", "--json",
                                                  '{"path":"old.txt"}'], timeout=15))
        with self.server():
            changed = self.http("connect_save_file", **dict(doc, text="x"*131072))
        params = dict(name="studio_connect_save_file", arguments=dict(changed, text="y"*131072))
        calls = [dict(method="initialize", params={"protocolVersion":"2025-06-18"}),
                 dict(method="tools/call", params=params)]
        data = "".join(json.dumps(dict(item, id=i+1, jsonrpc="2.0"))+"\n" for i, item in enumerate(calls))
        output = subprocess.check_output([*cmd, "mcp"], input=data, text=True, timeout=15)
        self.assertFalse(json.loads(output.splitlines()[-1])["result"]["isError"])
        self.assertEqual((self.repo / "old.txt").read_text(), "y"*131072)

    def test_owner_terminal_uses_one_handle_and_restores_tty(self):
        import os
        import pty
        import termios
        from kazeni import terminal_cli

        self.api = studio_api.Service(self.mission, allow_private=True, allow_admin=True, allow_write=True)
        row = dict(self.status, state="running", expires_at=time.time()+180, vm_pid=18)
        calls = []

        def exchange(task, action, **kwargs):
            calls.append((action, kwargs))
            return dict(ok=True, output=b"prompt$ ", running=action != "close")

        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        source = self.enterContext(os.fdopen(os.dup(slave), "r"))
        target = self.enterContext(os.fdopen(os.dup(slave), "w"))
        before = termios.tcgetattr(slave)
        with (patch.object(self.mission._owner, "status", return_value=row),
              patch.object(self.mission, "terminal", side_effect=exchange),
              patch.object(sys, "stdin", source), patch.object(sys, "stdout", target),
              patch.object(terminal_cli.select, "select", return_value=([slave], [], [])),
              patch.object(terminal_cli.os, "read", side_effect=[b"hello", b"\x1d"])):
            terminal_cli.run(self.api, self.task)
        self.assertEqual(termios.tcgetattr(slave), before)
        self.assertEqual([action for action, _ in calls], ["open", "write", "close"])
        self.assertEqual(len({kwargs["session"] for _, kwargs in calls}), 1)
        self.assertEqual(calls[1][1]["data"], b"hello")

    def test_owner_invitation_model_permissions_and_task_filter(self):
        admin = studio_api.Service(self.mission, allow_admin=True, allow_private=True, allow_write=True)
        grant = admin.call("connect_browser_invite", dict(login=LOGIN, model="trial", agent=True, files=True,
                                                         review=True, edit=True, terminal=True, apply=True))[0]
        paired = self.gateway.exchange(LOGIN, grant["code"])
        self.assertEqual(paired["model"], "trial")
        self.assertIn("terminal", paired["scopes"])
        self.assertEqual(self.gateway.grants()[0]["model"], "trial")
        scoped = studio_api.Service(self.mission, allow_private=True, allow_write=True, session=self.task)
        self.assertNotIn("connect_guest_terminal", scoped.specs)
        self.assertNotIn("connect_save_file", scoped.specs)
