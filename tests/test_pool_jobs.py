"""Placement journal integration tests with real Git and mutually authenticated TLS."""
from concurrent.futures import ThreadPoolExecutor
import io
import json
from unittest.mock import patch

from kazeni import agent, agent_dispatch as dispatch, compute_pool as pool, peers, pool_jobs as jobs
from kazeni import pool_mcp, pool_placement
from kazeni.controller import Controller, read
from kazeni.mission import Mission
from tests.test_agent_dispatch import DispatchFixture, git

ID = "7" * 32
EDIT = b"diff --git a/README b/README\n--- a/README\n+++ b/README\n@@ -1 +1 @@\n-project\n+ready\n"


class Placement(DispatchFixture):
    def setUp(self):
        super().setUp()
        self.grant()
        self.local = self.enterContext(patch.object(pool_placement, "local_capacity", return_value=dict(
            blocked=False, available=0, reason="Waiting for CPU pressure to ease", queued=0)))
        self.wake = self.enterContext(patch.object(jobs, "_wake"))
        self.launches = []
        self.enterContext(patch.object(Controller, "prepare", return_value=self.commit))
        self.enterContext(patch.object(Controller, "_spawn", side_effect=self.spawn))
        self.enterContext(patch.object(agent, "start", side_effect=self.start))
        self.bind(self.controller)
        self.worker.cancel = self.cancel_session
        self.worker.patch = lambda _: EDIT
        self.enable()

    def bind(self, mission):
        mission.cancel = self.cancel_session
        mission.patch = lambda _: EDIT
        mission._owner.status = self.sessions.status

    def enable(self, workers=("builder",)):
        pending = pool.review(self.controller, workers, local_model="test")
        pool.enable(self.controller, pending["review"])

    def spawn(self, path, *_args, **_kwargs):
        self.launches.append(path)
        self.sessions.states[path.name] = read(path)

    def start(self, _controller, task, **options):
        self.assertFalse(options.get("can_delegate"))
        self.sessions.agent[task] = "waiting"

    def cancel_session(self, task):
        self.sessions.cancelled.append(task)
        self.sessions.states[task].update(state="closed", outcome="cancelled")

    def submit(self, request=ID, **options):
        return jobs.submit(self.controller, request, "Update project", commit=self.commit, **options)

    def finish(self, task):
        self.sessions.states[task].update(state="closed", outcome="success")
        self.sessions.agent[task] = "finished"

    def test_disconnect_restart_duplicate_race_and_stale_patch(self):
        call = peers.call

        def drop(*args, **pins):
            reply = call(*args, **pins)
            if args[2]["op"] == dispatch.POOL_SUBMIT:
                raise TimeoutError
            return reply

        with patch.object(peers, "call", side_effect=drop):
            job = self.submit()
        self.assertEqual((job["state"], job["worker"]), ("checking", "builder"))
        self.local.return_value.update(available=1)
        self.controller = Mission(self.controller.repo, state_dir=self.controller.state_dir)
        with ThreadPoolExecutor(max_workers=2) as threads:
            results = list(threads.map(lambda _: self.submit(), range(2)))
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(results[0]["task"], results[1]["task"])
        self.assertEqual(results[0]["worker"], "builder")
        self.assertEqual(results[0]["state"], "running")
        with self.assertRaisesRegex(ValueError, "different assignment"):
            self.submit(local_only=True)
        self.finish(results[0]["task"])
        pool.disable(self.controller)
        self.assertEqual(jobs.cancel(self.controller, ID)["state"], "finished")
        index = self.controller.repo / ".git/index"
        before = index.read_bytes()
        result = jobs.patch(self.controller, ID)
        self.assertEqual(result["patch"], EDIT.decode())
        self.assertFalse(result["stale"])
        self.assertEqual(before, index.read_bytes())
        git(self.controller.repo, "commit", "-qm", "Advance", "--allow-empty")
        self.assertTrue(jobs.patch(self.controller, ID)["stale"])
        self.worker.patch = lambda _: b"substitution"
        with self.assertRaises(ValueError):
            jobs.patch(self.controller, ID)

    def test_delayed_packet_requires_tombstone_before_local_fallback(self):
        call = peers.call
        delayed = []

        def intercept(*args, **pins):
            if args[2]["op"] == dispatch.POOL_SUBMIT:
                delayed.append((args, pins))
                raise TimeoutError
            if args[2]["op"] == dispatch.POOL_LOOKUPS["abandon"]:
                raise TimeoutError
            return call(*args, **pins)

        with patch.object(peers, "call", side_effect=intercept):
            self.assertEqual(self.submit()["state"], "checking")
            self.local.return_value.update(available=1)
            self.assertEqual(self.submit()["state"], "checking")
        self.assertFalse(self.launches)
        self.assertEqual(self.submit()["state"], "queued")
        job = self.submit()
        self.assertEqual(job["worker"], "local")
        args, pins = delayed[0]
        self.assertEqual(call(*args, **pins)["state"], "abandoned")
        self.assertEqual(len(self.launches), 1)
        self.finish(job["task"])
        self.assertEqual(jobs.patch(self.controller, ID)["patch"], EDIT.decode())

    def test_cancel_survives_disconnect(self):
        job = self.submit()
        with patch.object(peers, "call", side_effect=TimeoutError):
            self.assertEqual(jobs.cancel(self.controller, ID)["state"], "cancelling")
        self.assertEqual(jobs.status(self.controller, ID)["state"], "cancelled")
        self.assertEqual(self.sessions.cancelled, [job["task"]])
        self.assertEqual(self.submit()["state"], "cancelled")

    def test_fifo_deadline_disable_and_no_peer_requests(self):
        with patch.object(peers, "call") as call:
            self.assertEqual(self.submit(local_only=True)["position"], 1)
            second = "a" * 32
            self.assertEqual(self.submit(second, local_only=True)["position"], 2)
            self.local.return_value.update(available=1)
            self.assertEqual(jobs.status(self.controller, second)["state"], "queued")
            self.assertEqual(jobs.cancel(self.controller, ID)["state"], "cancelled")
            with patch.object(jobs, "time") as clock:
                clock.time.return_value = 10 ** 11
                self.assertEqual(jobs.status(self.controller, second)["state"], "expired")
            self.local.return_value.update(available=0)
            third = "b" * 32
            self.submit(third, local_only=True)
            pool.disable(self.controller)
            self.assertEqual(jobs.status(self.controller, third)["state"], "blocked")
            self.assertFalse(self.launches)
            call.assert_not_called()

    def test_local_crash_after_launch_intent_does_not_repeat(self):
        self.local.return_value.update(available=1)
        with patch.object(jobs, "_local_start", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.submit()
        self.assertEqual(self.submit()["state"], "failed")
        self.assertFalse(self.launches)

    def test_single_local_slot_prevents_double_admission(self):
        self.enable([])
        self.local.return_value.update(available=1)
        with ThreadPoolExecutor(max_workers=2) as threads:
            rows = list(threads.map(self.submit, [ID, "9" * 32]))
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(sorted(row["state"] for row in rows), ["queued", "running"])
        self.assertEqual(len(jobs.records(self.controller)), 2)

    def test_mcp_restart_reuses_request_and_hides_credentials(self):
        def tool(action, **fields):
            message = dict(jsonrpc="2.0", id=1, method="tools/call",
                           params=dict(name="kazeni_pool_" + action, arguments=dict(request_id=ID, **fields)))
            data = io.BytesIO((json.dumps(message) + "\n").encode())
            output = io.BytesIO()
            pool_mcp.serve_stdio(self.controller, data, output, tasks=True)
            return json.loads(output.getvalue())["result"]
        args = dict(commit=self.commit, prompt="Update project")
        started = tool("submit", **args)["structuredContent"]
        self.assertEqual(started["worker"], "builder")
        self.assertEqual(tool("submit", **args)["structuredContent"]["task"], started["task"])
        self.finish(started["task"])
        self.assertEqual(tool("status")["structuredContent"]["state"], "finished")
        self.assertEqual(tool("patch")["structuredContent"]["patch"], EDIT.decode())
        self.assertEqual(len(self.launches), 1)
        for private in (self.worker_pin, args["prompt"], "127.0.0.1", "qwen-coder"):
            self.assertNotIn(private, str(started))

    def test_review_changed_between_gui_check_and_enqueue(self):
        previous = pool.status(self.controller)["review"]
        self.enable()
        with self.assertRaisesRegex(ValueError, "settings changed"):
            self.submit(expected_review=previous)
        self.assertEqual(jobs.records(self.controller), [])

    def test_preview_approval_does_not_authorize_submission(self):
        pending = pool.review(self.controller, ["builder"])
        pool.enable(self.controller, pending["review"])
        with self.assertRaises(ValueError):
            self.submit()
        self.assertFalse(self.launches)
