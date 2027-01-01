"""One real controller and loopback TLS worker, without a guest or model."""
import json
import subprocess
import sys
from unittest.mock import patch

from kazeni import agent_dispatch, compute_pool as pool, peers, pool_placement, scheduler
from tests.test_agent_dispatch import DispatchFixture, git


class ComputePool(DispatchFixture):
    def setUp(self):
        super().setUp()
        self.grant()
        self.local = self.enterContext(patch.object(pool_placement, "local_capacity", return_value=dict(
            available=0, reason="All slots in use", blocked=False, queued=0)))

    def approve(self):
        review = pool.review(self.controller, ["builder"])
        return pool.enable(self.controller, review["review"])

    def test_owner_review_local_first_and_disable(self):
        with patch.object(peers, "call", wraps=peers.call) as call:
            self.assertEqual(pool.preview(self.controller)["decision"], "wait")
            call.assert_not_called()
            pending = pool.review(self.controller, ["builder"])
            self.assertEqual(pending["commit"], self.commit)
            self.assertEqual(pending["workers"][0]["fingerprint"], self.worker_pin)
            self.assertFalse(pool.status(self.controller)["enabled"])
            self.assertEqual(pool.preview(self.controller)["workers"], [])
            self.assertEqual(call.call_count, 1)
            with self.assertRaises(ValueError):
                pool.enable(self.controller, "another-review")
            pool.enable(self.controller, pending["review"])
            with self.assertRaises(ValueError):
                pool.enable(self.controller, pending["review"])
            self.assertEqual(pool.preview(self.controller, local_only=True)["workers"], [])
            self.assertEqual(call.call_count, 1)
            self.assertEqual(pool.preview(self.controller)["worker"], "builder")
            self.local.return_value.update(available=1, reason="Local capacity available")
            self.assertEqual(pool.preview(self.controller)["decision"], "local")
            self.assertEqual(call.call_count, 3)
            for args, _ in call.call_args_list:
                self.assertEqual(args[2], dict(op="agent_capacity", project=self.commit, pool_version=agent_dispatch.POOL_VERSION))
            pool.disable(self.controller)
            self.assertFalse(pool.preview(self.controller)["enabled"])
            self.assertEqual(call.call_count, 3)
        self.assertEqual(self.sessions.launched, [])
        self.assertFalse(agent_dispatch.records(self.controller))
        self.assertFalse(list((self.worker._owner.tasks / "agent-dispatch-in").glob("*.json")))
        self.send()
        self.assertEqual(len(self.sessions.launched), 1)

    def test_dirty_and_quota_block_before_contact(self):
        self.approve()
        repo = self.controller_repo
        (repo / "README").write_text("staged")
        git(repo, "add", "README")
        (repo / "README").write_text("unstaged")
        (repo / "untracked").touch()
        index = repo / ".git/index"
        before = index.read_bytes()
        with patch.object(peers, "call") as call:
            result = pool.preview(self.controller)
            self.assertTrue(result["dirty"])
            self.assertEqual(result["decision"], "blocked")
            self.local.return_value.update(blocked=True, reason="Quota reached")
            self.assertEqual(pool.preview(self.controller, committed_only=True)["decision"], "blocked")
            call.assert_not_called()
        self.local.return_value.update(blocked=False)
        self.assertEqual(pool.preview(self.controller, committed_only=True)["decision"], "remote")
        self.assertEqual(index.read_bytes(), before)
        self.assertEqual((repo / "README").read_text(), "unstaged")
        self.assertTrue((repo / "untracked").exists())

    def test_current_commit_and_registration_required(self):
        self.approve()
        pending = pool.review(self.controller, ["builder"])
        with patch.object(peers, "destination", return_value=(self.worker_pin, ("127.0.0.1", 1, True))), \
                patch.object(peers, "call") as call:
            with self.assertRaisesRegex(ValueError, "Registration changed"):
                pool.enable(self.controller, pending["review"])
            self.assertFalse(pool.preview(self.controller)["workers"][0]["eligible"])
            call.assert_not_called()
        git(self.controller_repo, "commit", "-qm", "Advance", "--allow-empty")
        with patch.object(peers, "call") as call:
            self.assertEqual(pool.preview(self.controller)["decision"], "blocked")
            self.assertEqual(pool.preview(self.controller, local_only=True)["decision"], "wait")
            with self.assertRaises(ValueError):
                pool.enable(self.controller, pending["review"])
            call.assert_not_called()

    def test_drift_pause_revocation_and_stale_sample(self):
        self.approve()
        for change in (dict(model="other"), dict(endpoint="http://localhost:9000/v1"),
                       dict(max_agents=2), dict(max_turns=4), dict(lease=1200)):
            self.grant(**change)
            result = pool.preview(self.controller)
            self.assertEqual(result["decision"], "wait")
            self.assertIn("policy changed", result["workers"][0]["reason"])
        self.grant()
        with patch.object(pool, "time") as clock:
            clock.monotonic.side_effect = [0, 15]
            row = pool.preview(self.controller)["workers"][0]
            self.assertTrue(row["stale"])
            self.assertFalse(row["eligible"])
        agent_dispatch.set_accepting(self.worker, False)
        self.assertIn("paused", pool.preview(self.controller)["workers"][0]["reason"])
        agent_dispatch.set_accepting(self.worker, True)
        peers.revoke_agents(self.worker, "controller")
        self.assertEqual(pool.preview(self.controller)["decision"], "wait")
        with self.assertRaises(ValueError):
            pool.review(self.controller, ["builder"])

    def test_disable_during_preview_discards_response(self):
        self.approve()
        probe = agent_dispatch.pool_capacity

        def interrupt(*args, **kwargs):
            rows = probe(*args, **kwargs)
            pool.disable(self.controller)
            return rows

        with patch.object(agent_dispatch, "pool_capacity", side_effect=interrupt):
            with self.assertRaisesRegex(ValueError, "settings changed"):
                pool.preview(self.controller)

    def test_private_state_and_invalid_review(self):
        for names in ([], ["builder", "builder"], list("abcde")):
            with self.assertRaises(ValueError):
                pool.review(self.controller, names)
        self.approve()
        path = self.controller._owner.tasks / pool.POLICY
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        path.chmod(0o644)
        with self.assertRaises(PermissionError):
            pool.preview(self.controller)
        path.chmod(0o600)
        path.write_text("{}")
        with self.assertRaises(ValueError):
            pool.preview(self.controller)
        pool.disable(self.controller)
        self.assertFalse(pool.status(self.controller)["enabled"])

    def test_cli_and_stdio_read_same_project_approval(self):
        def cli(*args, stdin=""):
            command = [sys.executable, "-m", "kazeni", "--repo", self.controller_repo,
                       "pool", "--state-dir", self.controller.state_dir, *args]
            return subprocess.check_output(command, input=stdin, text=True, timeout=30)

        pending = json.loads(cli("review", "--worker", "builder"))
        self.assertTrue(json.loads(cli("enable", pending["review"]))["enabled"])
        self.assertTrue(json.loads(cli("preview"))["workers"][0]["eligible"])
        messages = [
            ("initialize", {"protocolVersion": "2025-06-18"}),
            ("tools/list", {}),
            ("tools/call", {"name": "kazeni_pool_preview", "arguments": {}}),
        ]
        lines = "".join(json.dumps(dict(jsonrpc="2.0", id=i, method=method, params=params)) + "\n"
                        for i, (method, params) in enumerate(messages))
        _, listing, response = map(json.loads, cli("mcp", stdin=lines).splitlines())
        self.assertEqual([tool["name"] for tool in listing["result"]["tools"]], ["kazeni_pool_preview"])
        data = response["result"]["structuredContent"]
        self.assertEqual(data["commit"], self.commit)
        self.assertTrue(data["workers"][0]["eligible"])
        for secret in (self.worker_pin, "qwen-coder", "127.0.0.1", str(self.root), pending["review"]):
            self.assertNotIn(secret, str(response))
        self.assertEqual(self.sessions.launched, [])
        self.assertFalse(json.loads(cli("disable"))["enabled"])


class WorkerQuota(DispatchFixture):
    def setUp(self):
        super().setUp(mock_pool=False)

    def test_local_quota_blocks_even_a_responding_worker(self):
        self.grant()
        pending = pool.review(self.controller, ["builder"])
        pool.enable(self.controller, pending["review"])
        tasks = self.controller._owner.tasks
        scheduler.set_quota(tasks.parent, tasks.name, mib=1024)
        with patch.object(peers, "call") as call:
            result = pool.preview(self.controller)
            self.assertEqual(result["decision"], "blocked")
            self.assertIn("Project quota", result["reason"])
            call.assert_not_called()

    def test_remote_project_quota_prevents_recommendation(self):
        self.grant()
        tasks = self.worker._owner.tasks
        scheduler.set_quota(tasks.parent, tasks.name, mib=1024)
        row = self.pool_capacity()
        self.assertTrue(row["compatible"])
        self.assertIn("Project quota", row["reason"])
        self.assertEqual(row["available"], 0)
        self.assertFalse(row["accepting"])
        self.assertFalse((tasks.parent / "scheduler-pressure.json").exists())
