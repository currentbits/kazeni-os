"""Reviewed project automation across dispatcher restarts and the Studio transports."""
import json
import subprocess
import sys
from unittest.mock import patch

from kazeni import objective_backlog, objective_queue, objectives, remote, studio_api, studio_ops
from tests import test_objectives, test_objective_resume
from tests.test_studio_patch import PatchRepo


class Backlog(PatchRepo):
    pair = test_objectives.Objectives.pair
    call = test_objectives.Objectives.call
    server = test_objectives.Objectives.server
    http = test_objectives.Objectives.http
    make_objective = test_objective_resume.ObjectiveResume.make_objective
    session = test_objective_resume.ObjectiveResume.session
    children = test_objective_resume.ObjectiveResume.children

    def setUp(self):
        super().setUp()
        self.gateway = remote.Gateway(self.mission)
        self.api = studio_api.Service(self.mission, allow_private=True, allow_admin=True, allow_write=True)
        self.root_queue = self.mission._owner.tasks / "objectives"
        self.cmd = [sys.executable, "-m", "kazeni", "--repo", self.repo, "studio",
                    "--state-dir", self.mission.state_dir, "--allow-admin", "--allow-private", "--allow-write"]

    def enqueue(self, name):
        settings = dict(title=name, goal="Check it", assignments=[], strategy="sequence", turns=8,
                        minutes=5, provider="local", model="trial", queue=True)
        reviewed = objectives.plan(self.mission, **settings)["token"]
        with patch.object(objective_queue, "kick"):
            return objectives.start(self.mission, reviewed, **settings)["session"]

    def test_pause_reorder_reopen_and_resume(self):
        self.pair("objectives", "backlog")
        first, second = self.enqueue("One"), self.enqueue("Two")
        view = self.call("backlog")
        self.assertEqual([row["session"] for row in view["items"]], [first, second])
        def change(revision, action, session=""):
            return self.call("update_backlog", revision=revision, action=action, session=session)
        paused = change(view["revision"], "pause")
        self.assertTrue(paused["paused"])
        with self.assertRaises(ValueError):
            change(view["revision"], "resume")
        updated = change(paused["revision"], "first", second)
        self.assertEqual(updated["items"][0]["session"], second)
        cli = subprocess.check_output([*self.cmd, "call", "connect_backlog", "--json", "{}"], timeout=15)
        self.assertEqual(json.loads(cli), updated)
        with patch.object(objective_queue, "_dispatch") as launch:
            self.assertFalse(objective_queue.tick(self.root_queue))
            launch.assert_not_called()
            with patch.object(objective_queue, "kick") as wake:
                self.assertFalse(change(updated["revision"], "resume")["paused"])
                wake.assert_called_once()
            self.assertTrue(objective_queue.tick(self.root_queue))
            self.assertEqual(launch.call_args.args[1]["session"], second)

    def test_backlog_updates_reject_cancelled_items_and_malformed_state(self):
        one = self.enqueue("One")
        view = objective_backlog.status(self.mission)
        objectives.cancel(self.mission, one)
        with self.assertRaises(ValueError):
            objective_backlog.update(self.mission, view["revision"], "first", one)
        self.enqueue("Another")
        (self.root_queue / "backlog.json").write_text('{"paused":"no"}')
        with self.assertRaises(ValueError):
            objective_queue.tick(self.root_queue)

    def test_scopes_and_browser_recovery(self):
        self.make_objective()
        self.pair("objectives")
        for op in ("backlog", "budget", "plan_resume_objective"):
            with self.assertRaises(PermissionError):
                self.call(op)
        self.pair("objectives", "budget", "recover")
        self.assertIsNone(self.call("budget")["limit"])
        with self.assertRaises(PermissionError):
            self.call("set_budget", limit="", agent_limit="")
        self.assertTrue(self.call("objective", session=self.session)["recoverable"])
        plan = self.call("plan_resume_objective", session=self.session)
        self.assertIsInstance(plan["review"], str)
        response = self.call("resume_objective", session=self.session, reviewed=plan["token"])
        self.assertEqual(response["session"], self.session)
        with self.assertRaises(ValueError):
            self.call("resume_objective", session=self.session, reviewed=plan["token"])
        self.assertEqual(self.call("objective", session=self.session)["state"], "ready")

    def test_review_budget_over_http_apply_via_cli_then_read_over_mcp(self):
        args = dict(limit="10", agent_limit="2.50")
        with self.server():
            plan = self.http("connect_plan_budget", **args)
        with self.assertRaises(PermissionError):
            studio_ops.call(self.mission, "connect_set_budget", dict(args, reviewed=plan["token"]),
                            allow_private=True, allow_admin=True)
        payload = json.dumps(dict(args, reviewed=plan["token"]))
        updated = json.loads(subprocess.check_output([*self.cmd, "call", "connect_set_budget", "--json", payload],
                                                     timeout=15))
        self.assertEqual((updated["limit"], updated["agent_limit"]), ("10", "2.5"))
        wire = [dict(method="initialize", params={"protocolVersion": "2025-06-18"}),
                dict(method="tools/call", params=dict(name="studio_connect_budget", arguments={}))]
        lines = "".join(json.dumps(dict(item, id=i+1, jsonrpc="2.0"))+"\n" for i, item in enumerate(wire))
        response = subprocess.check_output([*self.cmd, "mcp"], input=lines, text=True, timeout=15)
        result = json.loads(response.splitlines()[-1])["result"]
        self.assertFalse(result["isError"])
        self.assertEqual(json.loads(result["content"][0]["text"]), updated)

    def test_owner_token_prices_bind_provider_categories_and_existing_prices(self):
        kwargs = dict(provider="openai", model="trial", input="1", output="2")
        with self.assertRaises(ValueError):
            studio_ops.connect_plan_prices(self.mission, **kwargs)
        kwargs["cached"] = "0.5"
        plan = studio_ops.connect_plan_prices(self.mission, **kwargs)
        with self.assertRaises(ValueError):
            studio_ops.connect_set_prices(self.mission, plan["token"], **dict(kwargs, input="0"))
        result = studio_ops.connect_set_prices(self.mission, plan["token"], **kwargs)
        self.assertEqual(result["rates"]["input"], "1")
        with self.assertRaises(ValueError):
            studio_ops.connect_set_prices(self.mission, plan["token"], **kwargs)
