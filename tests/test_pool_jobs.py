"""Placement journal integration tests with real Git and mutually authenticated TLS."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import replace
import io
import json
import os
from unittest.mock import patch

from kazeni import agent, agent_dispatch as dispatch, compute_pool as pool, peers, pool_jobs as jobs
from kazeni import host_pressure, pool_mcp, pool_placement, scheduler
from kazeni.controller import Controller, read
from kazeni.mission import Mission
from tests.test_agent_dispatch import DispatchFixture, git

ID = "7" * 32
EDIT = b"diff --git a/README b/README\n--- a/README\n+++ b/README\n@@ -1 +1 @@\n-project\n+ready\n"


class PlacementFixture(DispatchFixture):
    def setUp(self, *, mock_pool=True):
        super().setUp(mock_pool=mock_pool)
        self.grant()
        if mock_pool:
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


class Placement(PlacementFixture):
    def setUp(self):
        super().setUp()
        self.enable()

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
        self.assertNotIn("last_worker_reply_at", job)
        self.local.return_value.update(available=1)
        self.controller = Mission(self.controller.repo, state_dir=self.controller.state_dir)
        with ThreadPoolExecutor(max_workers=2) as threads:
            results = list(threads.map(lambda _: self.submit(), range(2)))
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(results[0]["task"], results[1]["task"])
        self.assertEqual(results[0]["worker"], "builder")
        self.assertEqual(results[0]["state"], "running")
        self.assertGreaterEqual(results[0]["last_worker_reply_at"], job["created_at"])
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
            pending = jobs.cancel(self.controller, ID)
            self.assertEqual(pending["state"], "cancelling")
            self.assertEqual(pending["last_worker_reply_at"], job["last_worker_reply_at"])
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


class SustainedPlacement(PlacementFixture):
    """Run real scheduler and peer admission against scripted observations."""

    def setUp(self):
        super().setUp(mock_pool=False)
        self.controller_state = self.controller._owner.tasks.parent
        self.worker_state = self.worker._owner.tasks.parent
        self.healthy = host_pressure.Sample(available_mib=12 * 1024, swap_mib=1024, swap_free_mib=1024,
                                            disk_free_bytes=12 * 1024 * host_pressure.MIB)
        self.samples = dict.fromkeys((self.controller_state, self.worker_state), self.healthy)
        self.enterContext(patch.object(host_pressure, "sample", side_effect=lambda base, _groups: self.samples[base]))
        self.enterContext(patch.object(scheduler, "_cgroup_paths", return_value=()))
        self.group = self.enterContext(patch.object(scheduler, "cgroup", return_value=None))
        self.enterContext(patch.object(scheduler, "_cpus", return_value=12))
        self.enterContext(patch.object(scheduler, "total_mib", return_value=16 * 1024))
        self.enterContext(patch.dict(os.environ, {"KAZENI_MAX_VMS": "2"}))
        self.enable()

    @staticmethod
    def cpu(short, long):
        return {"some": {"avg10": short, "avg60": long}}

    def test_cpu_ram_disk_and_combined_holds_can_offload(self):
        cases = (
            (dict(cpu=self.cpu(35, 25)), "Waiting for CPU pressure to ease"),
            (dict(available_mib=2048), "Waiting for 4 GiB available memory"),
            (dict(disk_free_bytes=1024 * host_pressure.MIB), "Waiting for 4 GiB free disk space"),
            (dict(cpu=self.cpu(35, 25), available_mib=2048, disk_free_bytes=1024 * host_pressure.MIB),
             "Waiting for CPU pressure to ease"),
        )
        for i, (pressure, reason) in enumerate(cases, 1):
            with self.subTest(pressure=pressure):
                self.samples[self.controller_state] = replace(self.healthy, **pressure)
                preview = pool.preview(self.controller)
                self.assertEqual(preview["decision"], "remote")
                self.assertIn(reason, preview["local"]["reason"])
                request = f"{i:032x}"
                row = self.submit(request)
                self.assertEqual((row["state"], row["worker"]), ("running", "builder"))
                self.assertIn(reason, row["local_reason"])
                self.assertEqual(jobs.cancel(self.controller, request)["state"], "cancelled")
        self.assertEqual(len(self.launches), len(cases))
        self.assertTrue(all(path.parent.parent == self.worker_state for path in self.launches))

    def test_controller_holds_new_offloads_below_supervision_minimum(self):
        cpu = self.cpu(35, 25)
        self.samples[self.controller_state] = replace(self.healthy, cpu=cpu)
        with patch.object(peers, "call", wraps=peers.call) as call:
            for overrides, reason in (
                (dict(available_mib=1023), host_pressure.REASONS["headroom"]),
                (dict(disk_free_bytes=511 * host_pressure.MIB), "512 MiB free disk space"),
                (dict(memory={"full": {"avg10": 5, "avg60": 1}}), host_pressure.REASONS["severe_memory"]),
            ):
                with self.subTest(overrides=overrides):
                    self.samples[self.controller_state] = replace(self.healthy, cpu=cpu, **overrides)
                    result = pool.preview(self.controller)
                    self.assertEqual(result["decision"], "wait")
                    self.assertIn(reason, result["reason"])
                    job = self.submit()
                    self.assertEqual((job["state"], job["worker"]), ("queued", None))
                    self.assertIn(reason, job["reason"])
            self.samples[self.controller_state] = replace(self.healthy, cpu=cpu)
            self.group.return_value = dict(memory_mib=8192, current_mib=8192 - 1023, cpus=None)
            self.assertEqual(self.submit()["reason"], host_pressure.REASONS["headroom"])
            call.assert_not_called()
        self.assertFalse(self.launches)
        self.group.return_value = None
        self.samples[self.controller_state] = replace(self.healthy, cpu=cpu, available_mib=1024,
                                                     disk_free_bytes=512 * host_pressure.MIB)
        row = self.submit()
        self.assertEqual((row["state"], row["worker"]), ("running", "builder"))
        self.samples[self.controller_state] = replace(self.healthy, available_mib=512)
        self.assertEqual(jobs.cancel(self.controller, ID)["state"], "cancelled")
        self.assertEqual(self.sessions.cancelled, [row["task"]])

    def test_both_busy_then_queue_runner_recovers_through_each_limit(self):
        combined = replace(self.healthy, cpu=self.cpu(35, 25), available_mib=2048,
                           disk_free_bytes=1024 * host_pressure.MIB)
        self.samples[self.controller_state] = combined
        self.samples[self.worker_state] = replace(self.healthy, disk_free_bytes=0)
        self.assertEqual(scheduler.summary(self.controller_state)["reason"], host_pressure.REASONS["cpu"])
        row = self.submit()
        self.assertEqual((row["state"], row["worker"], row["position"]), ("queued", None, 1))
        self.wake.assert_called_once_with(self.controller)

        readings = iter((
            (combined, "Waiting for CPU pressure to ease"),
            (replace(combined, cpu=self.cpu(5, 10)), "Waiting for CPU pressure to ease"),
            (replace(combined, cpu=self.cpu(5, 9)), "Waiting for 4 GiB available memory"),
            (replace(combined, cpu=self.cpu(5, 9), available_mib=self.healthy.available_mib),
             "Waiting for 4 GiB free disk space"),
        ))
        self.samples[self.controller_state], expected = next(readings)

        with jobs._directory(self.controller) as fd, jobs._lock(fd, "runner.lock") as lock:
            def tick(seconds):
                nonlocal expected
                self.assertEqual(seconds, 5)
                row = jobs._read(fd, ID)
                if expected is None:
                    self.assertEqual((row["state"], row["worker"]), ("running", "local"))
                    return
                self.assertEqual((row["state"], row["worker"]), ("queued", None))
                self.assertIn(expected, row["reason"])
                self.assertFalse(self.launches)
                self.samples[self.controller_state], expected = next(readings, (self.healthy, None))

            argv = ["runner", self.controller.repo, self.controller.image, self.controller_state, str(os.dup(lock))]
            with patch.object(jobs.sys, "argv", argv), patch("kazeni.mission.Mission", return_value=self.controller), \
                    patch.object(jobs, "time", wraps=jobs.time) as clock:
                clock.sleep.side_effect = tick
                jobs._run()
                self.assertEqual(clock.sleep.call_count, 5)
            row = jobs._read(fd, ID)
        self.assertEqual((row["state"], row["worker"]), ("running", "local"))
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(self.launches[0].parent.parent, self.controller_state)

    def test_project_quota_blocks_remote_before_and_after_probe(self):
        base = self.controller_state
        project = self.controller._owner.tasks.name
        scheduler.set_quota(base, project, cpus=1)
        with patch.object(peers, "call", wraps=peers.call) as call:
            row = self.submit()
            self.assertEqual(row["state"], "blocked")
            self.assertIn("Project quota", row["local_reason"])
            call.assert_not_called()
        scheduler.set_quota(base, project)
        self.samples[base] = replace(self.healthy, cpu=self.cpu(35, 25))
        call = peers.call

        def lock_quota(*args, **kwargs):
            reply = call(*args, **kwargs)
            self.assertEqual(args[2]["op"], "agent_capacity")
            scheduler.set_quota(base, project, cpus=1)
            return reply

        with patch.object(peers, "call", side_effect=lock_quota):
            self.assertEqual(self.submit("8" * 32)["state"], "blocked")
        self.assertFalse(self.launches)

    def test_controller_rechecks_headroom_and_transient_lock_after_probe(self):
        busy = replace(self.healthy, cpu=self.cpu(35, 25))
        self.samples[self.controller_state] = busy
        call = peers.call

        with ExitStack() as stack:
            def take_lock(*args, **kwargs):
                reply = call(*args, **kwargs)
                self.assertEqual(args[2]["op"], "agent_capacity")
                stack.enter_context(scheduler._mutex(self.controller_state))
                return reply

            with patch.object(peers, "call", side_effect=take_lock):
                row = self.submit()
                self.assertEqual((row["state"], row["reason"]), ("queued", "Scheduler busy. Preview again."))

        def lose_headroom(*args, **kwargs):
            reply = call(*args, **kwargs)
            self.assertEqual(args[2]["op"], "agent_capacity")
            self.samples[self.controller_state] = replace(busy, available_mib=1023)
            return reply

        with patch.object(peers, "call", side_effect=lose_headroom):
            row = self.submit()
            self.assertEqual((row["state"], row["reason"]), ("queued", host_pressure.REASONS["headroom"]))
        self.assertFalse(self.launches)
        self.samples[self.controller_state] = busy
        self.assertEqual(self.submit()["worker"], "builder")
        self.assertEqual(len(self.launches), 1)

    def test_declined_worker_can_recover_without_reusing_its_closed_claim(self):
        self.samples[self.controller_state] = replace(self.healthy, cpu=self.cpu(35, 25))
        call = peers.call
        sent = []

        def change_capacity(*args, **kwargs):
            request = args[2]
            if request["op"] == dispatch.POOL_SUBMIT:
                sent.append((args, kwargs))
                if len(sent) == 1:
                    self.samples[self.worker_state] = replace(self.healthy, available_mib=2048)
                else:
                    call(*args, **kwargs)
                    raise TimeoutError("Lost worker acknowledgement")
            return call(*args, **kwargs)

        with patch.object(peers, "call", side_effect=change_capacity), patch.object(jobs, "time", wraps=jobs.time) as clock:
            clock.time.return_value = 100
            self.assertEqual(self.submit()["state"], "queued")
            self.assertFalse(self.launches)
            self.samples[self.worker_state] = self.healthy
            clock.time.return_value += jobs.WORKER_RETRY_SECONDS - 1
            self.assertEqual(self.submit()["state"], "queued")
            self.assertEqual(len(sent), 1)
            clock.time.return_value += 1
            pending = self.submit()
            self.assertEqual((pending["id"], pending["state"], pending["worker"]), (ID, "checking", "builder"))
        (first, pins), (retry, _) = sent
        self.assertNotEqual(first[2]["dispatch"], retry[2]["dispatch"])
        self.assertEqual(call(*first, **pins)["state"], "refused")
        self.controller = Mission(self.controller.repo, state_dir=self.controller.state_dir)
        row = self.submit()
        self.assertEqual((row["id"], row["state"], row["worker"]), (ID, "running", "builder"))
        self.finish(row["task"])
        self.assertEqual(jobs.patch(self.controller, ID)["patch"], EDIT.decode())
        self.assertEqual(len(self.launches), 1)
