"""Objective coordination on a temporary checkout with a real detached supervisor."""
import json
import subprocess
import sys
import time
from unittest.mock import patch

from kazeni import ci, objectives, remote, studio_api
from kazeni.controller import acquire, read, record
from tests import test_studio_ops
from tests.test_objective_ci import PATCH, WORKFLOW
from tests.test_remote import LOGIN
from tests.test_studio_patch import PatchRepo


class Objectives(PatchRepo):
    server = test_studio_ops.Operations.server
    http = test_studio_ops.Operations.http

    def setUp(self):
        super().setUp()
        self.gateway = remote.Gateway(self.mission)
        self.api = studio_api.Service(self.mission, allow_private=True, allow_admin=True, allow_write=True)
        self.args = dict(title="Correct the note", goal="Fix the broken note", assignments=[],
                         strategy="sequence", turns=12, minutes=5, workflow="")
        self.settings = dict(self.args, provider="local", model="trial")
        self.base = self.mission._owner.tasks
        self.cmd = [sys.executable, "-m", "kazeni", "--repo", self.repo, "studio", "--state-dir",
                    self.mission.state_dir, "--allow-admin", "--allow-private", "--allow-write"]

    def pair(self, *scopes):
        invite = self.gateway.invite(LOGIN, scopes=["studio", "agent", "review", *scopes], model="trial")
        self.token = self.gateway.exchange(LOGIN, invite["code"])["token"]
        self.project = self.gateway.call(LOGIN, self.token, dict(op="studio_projects"))["projects"][0]["id"]

    def call(self, operation, **args):
        return self.gateway.call(LOGIN, self.token, dict(op="studio_" + operation, project=self.project, **args))

    def launch(self, *args, fleet_id, expected_commit, **kwargs):
        path = self.base / fleet_id
        path.mkdir()
        (path / "agent.lock").touch()
        (path / "agent.json").write_text(json.dumps(dict(state="finished")))
        (path / "report.patch").write_bytes(PATCH)
        lead = dict(id=fleet_id, fleet_id=fleet_id, children=["b"*24, "c"*24],
                    commit=expected_commit, state="closed", outcome="success", mode="coding")
        record(path, lead)
        return lead

    def test_device_permission_exact_review_and_detached_completion(self):
        for scopes in (["studio", "agent", "objectives"], ["studio", "review", "objectives"]):
            with self.assertRaises(ValueError):
                self.gateway.invite(LOGIN, scopes=scopes, model="trial")
        self.pair()
        with self.assertRaises(PermissionError):
            self.call("objectives", offset=0)
        self.pair("objectives")
        with self.assertRaises(ValueError):
            self.call("plan_objective", **self.settings)
        plan = self.call("plan_objective", **self.args)
        self.assertEqual(len(plan["assignments"]), 2)
        with patch.object(self.mission, "launch_fleet", side_effect=self.launch) as launch:
            with self.assertRaises(ValueError):
                self.call("start_objective", **dict(self.args, turns=14), reviewed=plan["token"])
            plan = self.call("plan_objective", **self.args)
            session = self.call("start_objective", **self.args, reviewed=plan["token"])["session"]
            with self.assertRaises(ValueError):
                self.call("start_objective", **self.args, reviewed=plan["token"])
            launch.assert_called_once()
        self.gateway.call(LOGIN, self.token, dict(op="logout"))
        self.pair("objectives")
        until = time.monotonic() + 15
        while time.monotonic() < until:
            row = self.call("objective", session=session)
            if row["state"] not in objectives.ACTIVE:
                break
            time.sleep(.05)
        self.assertEqual(row["state"], "ready", row)
        self.assertEqual(row["ci"]["state"], "disabled")
        self.assertEqual(self.call("objectives", offset=0)["items"][0]["session"], session)
        draft = self.call("objective_review", session=session)
        self.assertEqual(draft["patch"], PATCH.decode())
        self.assertIn("No CI workflow selected", draft["body"])
        self.assertEqual(self.git("status", "--porcelain"), b"")
        (self.base / session / "report.patch").write_bytes(PATCH.replace(b"fixed", b"different"))
        with self.assertRaises(ValueError):
            self.call("objective_review", session=session)
        self.assertNotIn(self.args["goal"], (self.base / "access.jsonl").read_text())

    def test_pinned_workflow_failure_and_review_after_failure(self):
        workflow = self.repo / ".kazeni/workflows/verify.yml"
        workflow.parent.mkdir(parents=True)
        workflow.write_text(WORKFLOW)
        self.git("add", ".")
        self.git("commit", "-qm", "Checks")
        settings = dict(self.settings, workflow="verify.yml")
        plan = objectives.plan(self.mission, **settings)
        self.assertEqual(plan["jobs"], ["setup", "verify"])
        with self.assertRaises(ValueError):
            objectives.start(self.mission, plan["token"], **self.settings)

        def failed_check(*args, started, **kwargs):
            result = dict(id="d"*24, state="running", jobs=dict(verify=dict(state="running")))
            started(result)
            return dict(result, state="failed", jobs=dict(verify=dict(state="failed")))

        def coordinate(mission, directory, lock):
            objectives._coordinate(mission, directory, read(directory))

        with patch.object(self.mission, "launch_fleet", side_effect=self.launch), \
                patch.object(objectives, "_spawn", side_effect=coordinate), \
                patch.object(ci.CI, "_run", side_effect=failed_check) as engine:
            session = objectives.start(self.mission, plan["token"], **settings)["session"]
        engine.assert_called_once()
        self.assertEqual(engine.call_args.kwargs["patch"], PATCH)
        detail = objectives.detail(self.mission, session)
        self.assertEqual(detail["state"], "failed")
        self.assertEqual(detail["ci"]["run_id"], "d"*24)
        body = objectives.review(self.mission, session)["body"]
        self.assertIn("verify · failed", body)
        self.assertIn(objectives.GUEST_REPORTED, body)
        with patch.object(ci.CI, "status", return_value={"origin": {"kind": "objective"}}), \
                self.assertRaisesRegex(ValueError, "original reviewed"):
            ci.CI(self.repo, state_dir=self.mission.state_dir).run({}, retry_of="d"*24)

    def test_a_repair_that_skips_the_failed_job_does_not_pass(self):
        directory = self.base / "objective"
        directory.mkdir()
        for state, expected in (("skipped", "failed"), ("success", "success")):
            row = dict(session="a"*24, commit="c"*40, provider="local", model="trial", internal=dict(endpoint=""),
                       ci=dict(run_id="d"*24, state="failed", jobs=[]), sha256="", repair_id=None, state="verifying")
            failed = dict(jobs=dict(verify=dict(state="failed")))
            result = dict(id="e"*24, state="success", jobs=dict(detect=dict(state="success"), verify=dict(state=state)))
            with patch.object(objectives.objective_repair, "launch", return_value=dict(id="f"*24)), \
                    patch.object(objectives, "_wait", return_value="success"), \
                    patch.object(self.mission._owner, "path"), \
                    patch.object(objectives.repair_verify, "_agent_finished", return_value=True), \
                    patch.object(objectives.objective_ci, "read_result_patch", return_value=PATCH), \
                    patch.object(objectives.objective_ci, "run", return_value=result):
                found = objectives._repair(self.mission, directory, row, dict(workflow=dict(jobs={})), failed)
            self.assertEqual((found, row["ci"]["state"]), (PATCH if state == "success" else None, expected))
            if state == "skipped":
                self.assertEqual(row["state"], "failed")
                self.assertIn("skip the job verify", row["error"])

    def test_stop_and_interruption_never_relaunch(self):
        plan = objectives.plan(self.mission, **self.settings)
        with patch.object(self.mission, "launch_fleet", side_effect=self.launch) as launch, \
                patch.object(objectives, "_spawn"):
            session = objectives.start(self.mission, plan["token"], **self.settings)["session"]
        directory = objectives._directory(self.mission, session)
        with (directory / "owner").open("rb") as lock:
            self.assertTrue(acquire(lock))
            self.assertTrue(objectives.cancel(self.mission, session)["ok"])
            row = read(directory)
            objectives._coordinate(self.mission, directory, row)
            self.assertEqual(row["state"], "cancelled")
            record(directory, row, state="running")
        self.assertEqual(objectives.detail(self.mission, session)["state"], "failed")
        launch.assert_called_once()
        with self.assertRaises(LookupError):
            objectives.cancel(self.mission, self.task)

    def test_owner_cli_http_mcp_contract(self):
        op = "connect_plan_objective"
        args = json.dumps(self.settings)
        cli = json.loads(subprocess.check_output([*self.cmd, "call", op, "--json", args], timeout=15))
        with self.server():
            self.assertEqual(self.http(op, **self.settings), cli)
        calls = [dict(method="initialize", params={"protocolVersion": "2025-06-18"}),
                 dict(method="tools/call", params=dict(name="studio_" + op, arguments=self.settings))]
        payload = "".join(json.dumps(dict(item, id=i+1, jsonrpc="2.0"))+"\n" for i, item in enumerate(calls))
        output = subprocess.check_output([*self.cmd, "mcp"], input=payload, text=True, timeout=15)
        result = json.loads(output.splitlines()[-1])["result"]
        self.assertFalse(result["isError"])
        self.assertIn(cli["token"], json.dumps(result))
        self.assertEqual(objectives.listing(self.mission)["total"], 0)
