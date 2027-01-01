"""Pool claims, admission and result reconciliation over pinned peer TLS."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import time
import unittest
from unittest.mock import patch

from kazeni import agent, agent_dispatch, gpu, peers, pool_worker
from kazeni.controller import Controller, read
from tests.test_agent_dispatch import DispatchFixture, PATCH, git


REQUEST_ID = "c" * 32


class PoolWorker(DispatchFixture):
    def setUp(self):
        super().setUp()
        self.grant(max_agents=2)
        self.terms = self.pool_capacity()
        self.launches = []
        self.enterContext(patch.object(Controller, "prepare", return_value=self.commit))
        self.enterContext(patch.object(Controller, "_spawn", side_effect=self.spawn))
        self.start_agent = self.enterContext(patch.object(agent, "start", side_effect=self.start))
        self.worker.cancel = self.cancel_session
        self.worker.patch = self.patch_session
        self.patch_bytes = PATCH

    def spawn(self, task, *_args, **_kwargs):
        self.launches.append(task.name)
        self.sessions.states[task.name] = read(task)

    def start(self, _controller, task, **_settings):
        self.sessions.agent[task] = "waiting"

    def cancel_session(self, task):
        self.sessions.cancelled.append(task)
        self.sessions.states[task].update(state="closed", outcome="cancelled")

    def patch_session(self, task):
        if self.sessions.states[task]["outcome"] != "success" or self.patch_bytes is None:
            raise ValueError("No completed patch for this task")
        return self.patch_bytes

    def request(self, request_id=REQUEST_ID, **kwargs):
        fields = dict(request_id=request_id, project=self.commit, commit=self.commit, prompt="Fix the README",
                      title="Readme", gpu_policy="any", min_vram_mib=0)
        fields.update(kwargs)
        return agent_dispatch.pool_request(self.terms, **fields)

    def call(self, request):
        return peers.call(self.controller, "builder", request, expected_fingerprint=self.worker_pin,
                          expected_address=tuple(self.terms["endpoint"]))

    def lookup(self, op, request_id=REQUEST_ID):
        return self.call(agent_dispatch.pool_lookup(op, request_id))

    def finish(self, task):
        self.sessions.states[task].update(state="closed", outcome="success")
        self.sessions.agent[task] = "finished"

    def test_submit_retry_and_patch_receipt(self):
        self.assertEqual(self.lookup("status")["state"], "absent")
        request = self.request()
        result = self.call(request)
        task = result["task"]
        prompt_sha = hashlib.sha256(request["prompt"].encode()).hexdigest()
        self.assertEqual((result["ok"], result["dispatch"], result["commit"], result["state"],
                          result["prompt_sha256"]), (True, REQUEST_ID, self.commit, "queued", prompt_sha))
        self.assertEqual(self.call(request), result)
        self.assertEqual(self.lookup("abandon"), result)
        self.assertFalse(self.call(dict(request, title="Changed"))["ok"])
        self.assertFalse(self.call(dict(request, terms=dict(request["terms"], max_turns=3)))["ok"])
        self.assertEqual(self.launches, [task])
        self.assertFalse(self.start_agent.call_args.kwargs["can_delegate"])
        self.assertEqual(self.sessions.states[task]["commit"], self.commit)
        self.finish(task)
        finished = self.lookup("cancel")
        digest = hashlib.sha256(PATCH).hexdigest()
        self.assertEqual((finished["state"], finished["patch_sha256"], finished["patch_size"]),
                         ("finished", digest, len(PATCH)))
        self.assertEqual(self.sessions.cancelled, [])
        self.assertEqual(self.lookup("patch"),
                         dict(ok=True, dispatch=REQUEST_ID, prompt_sha256=prompt_sha, commit=self.commit,
                              size=len(PATCH), sha256=digest, data=base64.b64encode(PATCH).decode()))
        self.patch_bytes = b"substitution"
        self.assertEqual(self.lookup("status")["patch_sha256"], digest)
        self.assertFalse(self.lookup("patch")["ok"])

    def test_absent_cancel_and_abandon_close_delayed_submissions(self):
        for op, request_id in (("cancel", REQUEST_ID), ("abandon", "d" * 32)):
            with self.subTest(op=op):
                request = self.request(request_id)
                self.assertEqual(self.lookup("status", request_id)["state"], "absent")
                tombstone = self.lookup(op, request_id)
                self.assertEqual((tombstone["state"], tombstone["task"]), ("abandoned", None))
                with patch("kazeni.ci_dispatch.time.time", return_value=time.time() + 10**8):
                    self.call(dict(op="agent_abandon", dispatch="a" * 32))
                self.assertEqual(self.call(request), tombstone)
                self.assertFalse(self.call(dict(op="agent_submit", dispatch=request_id, project=self.commit,
                                                commit=self.commit, prompt="Delayed", title=""))["ok"])
        self.assertEqual(self.launches, [])

    def test_stale_grant_after_authentication_is_refused_and_fenced(self):
        directory = peers._directory(self.worker)
        stale_entry = peers._incoming(directory)[self.client_pin]
        request = self.request()
        # A grant change that does not alter any of the public destination fields.
        self.grant(chat=True, max_agents=2)
        result = agent_dispatch.handle(self.worker, request, stale_entry, self.client_pin)
        self.assertEqual(result["state"], "refused")
        self.assertIn("grant", result["error"])
        self.grant(max_agents=2)
        self.assertEqual(self.call(request), result)
        self.assertEqual(self.launches, [])

    def test_revoked_entry_cannot_submit_after_authentication(self):
        stale = peers._incoming(peers._directory(self.worker))[self.client_pin]
        peers.revoke_agents(self.worker, "controller")
        response = agent_dispatch.handle(self.worker, self.request(), stale, self.client_pin)
        self.assertFalse(response["ok"])
        self.assertEqual(self.launches, [])

    def test_commit_gpu_and_scheduler_are_rechecked(self):
        git(self.worker_repo, "commit", "-qm", "Advance", "--allow-empty")
        self.assertIn("commit", self.call(self.request())["error"])
        git(self.worker_repo, "reset", "--hard", self.commit)
        with patch.object(gpu, "inventory", return_value=dict(count=0, vram_mib=None)):
            response = self.call(self.request("b" * 32, gpu_policy="require", min_vram_mib=8192))
        self.assertIn("GPU", response["error"])
        for request_id, reason in zip(("a" * 32, "d" * 32, "e" * 32),
                                      ("Project quota", "Worker pressure", "Older queued job")):
            self.pool_slots.return_value = dict(available=0, reason=reason)
            response = self.call(self.request(request_id))
            self.assertEqual((response["state"], response["error"]), ("refused", reason))
        self.assertEqual(self.launches, [])

    def test_pending_launch_counts_for_racing_submissions(self):
        self.pool_slots.return_value = dict(available=1, reason="")
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(self.call, (self.request(), self.request("d" * 32))))
        self.assertCountEqual([row["state"] for row in results], ["queued", "refused"])
        self.assertEqual(len(self.launches), 1)

    def test_pool_and_manual_dispatch_share_the_current_grant_limit(self):
        self.grant(max_agents=1)
        self.terms = self.pool_capacity()
        queued = self.call(self.request())
        self.assertEqual(queued["state"], "queued")
        self.assertIn("Grant concurrency limit", self.call(self.request("d" * 32))["error"])
        with self.assertRaises(agent_dispatch.NoWorker):
            self.send()
        self.assertEqual(self.lookup("cancel")["state"], "cancelled")
        self.assertEqual(self.call(self.request("e" * 32))["state"], "queued")

    def test_gpu_reservation_and_reviewed_lease_reach_the_worker(self):
        self.grant(lease=7200)
        self.terms = self.pool_capacity()
        card = self.enterContext(patch.object(gpu, "reserve"))
        card.return_value.__enter__.return_value = (4, 16384)
        result = self.call(self.request(gpu_policy="reserve", min_vram_mib=8192))
        card.assert_called_once_with(self.worker._owner.tasks.parent, 8192)
        task = self.sessions.states[result["task"]]
        self.assertEqual(task["gpu_reservation"], dict(min_vram_mib=8192, vram_mib=16384))
        self.assertAlmostEqual(task["expires_at"] - task["created_at"], 7200, delta=0.1)

    def test_interrupted_reply_reconciles_named_task_and_cancels(self):
        write = pool_worker._save

        def drop_reply(path, claim):
            if claim["state"] == "launched":
                raise OSError("Interrupted after starting the task")
            return write(path, claim)

        with patch.object(pool_worker, "_save", side_effect=drop_reply):
            self.assertFalse(self.call(self.request())["ok"])
        task, = self.launches
        result = self.lookup("cancel")
        self.assertEqual((result["state"], result["task"]), ("cancelled", task))
        self.assertEqual(self.call(self.request()), result)
        self.assertEqual(self.launches, [task])
        self.assertEqual(self.sessions.cancelled, [task])

    def test_failed_agent_start_cancels_created_vm(self):
        self.start_agent.side_effect = OSError("Agent launch failed")
        self.assertFalse(self.call(self.request())["ok"])
        task, = self.launches
        self.assertEqual(self.sessions.cancelled, [task])
        self.assertEqual(self.lookup("status")["state"], "cancelled")
        self.assertEqual(self.call(self.request())["task"], task)

    def test_finished_with_no_export_stays_finished(self):
        task = self.call(self.request())["task"]
        self.finish(task)
        self.patch_bytes = None
        result = self.lookup("cancel")
        self.assertEqual((result["state"], result["task"]), ("finished", task))
        self.assertIn("patch_error", result)
        self.assertNotIn("patch_sha256", result)
        self.assertFalse(self.lookup("patch")["ok"])
        self.assertEqual(self.sessions.cancelled, [])


if __name__ == "__main__":
    unittest.main()
