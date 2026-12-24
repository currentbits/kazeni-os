from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kazeni import agent_workflows, providers, schedules


NOW = 1_800_000_000


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        repo = base / "repo"
        repo.mkdir()
        state = base / "state"
        state.mkdir(mode=0o700)
        tasks = state / "project"
        tasks.mkdir(mode=0o700)
        self.calls = []
        self.statuses = {}
        self.mission = SimpleNamespace(repo=repo, _owner=SimpleNamespace(tasks=tasks, status=self.status),
                                       launch_fleet=self.launch)
        self.store = schedules.Schedules(self.mission)
        self.templates = agent_workflows.Templates(self.mission)
        self.workflow = dict(title="Review", prompt="Review changes", children=["Review docs", "Run tests"],
                             needs=[[], [0]], limit=12, minutes=10)
        self.template_id, self.stamp = self.templates.create(self.workflow)

    def launch(self, title, lease, children, *, fleet_id, **settings):
        self.calls.append((title, lease, children, settings))
        self.statuses[fleet_id] = dict(state="queued", children=[])
        return {"id": fleet_id}

    def status(self, task_id):
        if task_id not in self.statuses:
            raise LookupError("Unknown task")
        return self.statuses[task_id]

    def create(self, **overrides):
        config = dict(first_at=NOW + 60, provider="local", endpoint=providers.DEFAULT_ENDPOINT,
                      model="review-model", authorized=True)
        config.update(overrides)
        with patch.object(schedules.time, "time", return_value=NOW):
            return self.store.create("Project review", self.template_id, self.stamp, **config)

    def test_pins_workflow_and_uses_local_fleet_path_once(self):
        record = self.create(endpoint="http://localhost:11434/v1/")
        self.templates.save(self.template_id, dict(self.workflow, prompt="New prompt"), self.stamp)
        self.assertEqual(schedules.tick(self.mission, now=NOW), [])
        result, = schedules.tick(self.mission, now=record["first_at"])
        self.assertEqual(result["name"], "Project review")
        self.assertEqual(result["outcome"], "started")
        self.assertIn(result["task_id"], self.statuses)
        self.assertEqual(self.calls, [
            ("Project review", 600, ["Review docs", "Run tests"],
             dict(prompt="Review changes", limit=12, strategy="workflow", needs=[[], [0]],
                  provider="local", endpoint=providers.DEFAULT_ENDPOINT, model="review-model")),
        ])
        self.assertEqual(schedules.tick(self.mission, now=record["first_at"]), [])
        saved, = self.store.list()
        self.assertIsNone(saved["next_at"])

    def test_requires_fresh_review_authorization_and_local_connection(self):
        for config in (dict(authorized=False), dict(provider="anthropic"), dict(model=""),
                       dict(endpoint="http://127.0.0.1@outside.example"),
                       dict(endpoint="http://192.0.2.1/v1"), dict(first_at=NOW),
                       dict(interval_seconds=3599), dict(interval_seconds=31 * 86400)):
            with self.subTest(config=config), self.assertRaises(ValueError):
                self.create(**config)
        self.templates.save(self.template_id, dict(self.workflow, prompt="New prompt"), self.stamp)
        with self.assertRaises(schedules.Conflict):
            self.create()
        self.assertEqual(self.store.list(), [])

    def test_private_modes_and_symlink_rejection(self):
        entry = self.create()
        folder = self.mission._owner.tasks / schedules.DIRECTORY
        path = folder / (entry["id"] + ".json")
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        path.rename(folder / "original")
        path.symlink_to(folder / "original")
        with self.assertRaises(OSError):
            schedules.tick(self.mission, now=entry["first_at"])
        self.assertEqual(self.calls, [])

    def test_pause_resume_delete_check_revision(self):
        entry = self.create()
        paused = self.store.set_paused(entry["id"], entry["revision"], True)
        with self.assertRaises(schedules.Conflict):
            self.store.delete(entry["id"], entry["revision"])
        self.assertEqual(schedules.tick(self.mission, now=entry["first_at"]), [])
        resumed = self.store.set_paused(paused["id"], paused["revision"], False)
        self.assertEqual(schedules.tick(self.mission, now=entry["first_at"], active=lambda: False), [])
        self.store.delete(resumed["id"], resumed["revision"])
        self.assertEqual(self.store.list(), [])

    def test_late_occurrences_coalesce_and_previous_children_prevent_overlap(self):
        entry = self.create(interval_seconds=3600)
        first = entry["first_at"]
        result, = schedules.tick(self.mission, now=first + 12 * 3600 + 1)
        self.assertEqual(result["outcome"], "started")
        lead = result["task_id"]
        child = "b" * 24
        self.statuses[lead] = dict(state="closed", children=[child])
        self.statuses[child] = dict(state="cleaning")
        saved, = self.store.list()
        self.assertEqual(saved["next_at"], first + 13 * 3600)
        result, = schedules.tick(self.mission, now=saved["next_at"])
        self.assertEqual(result["outcome"], "skipped")
        self.assertEqual(result["detail"], schedules.DETAILS["active"])
        self.assertEqual(len(self.calls), 1)
        self.statuses[child]["state"] = "closed"
        result, = schedules.tick(self.mission, now=first + 14 * 3600 + schedules.GRACE_SECONDS + 1)
        self.assertEqual(result["detail"], schedules.DETAILS["missed"])
        result, = schedules.tick(self.mission, now=first + 15 * 3600)
        self.assertEqual(result["outcome"], "started")
        self.assertEqual(len(self.calls), 2)

    def test_parallel_windows_cannot_start_same_attempt_and_lock_is_released(self):
        scheduled = self.create(interval_seconds=3600)
        entered, release = threading.Event(), threading.Event()

        def slow_launch(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("Test did not release its launch")
            return self.launch(*args, **kwargs)

        self.mission.launch_fleet = slow_launch
        results = []
        worker = threading.Thread(target=lambda: results.extend(
            schedules.tick(self.mission, now=scheduled["first_at"])))
        worker.start()
        try:
            self.assertTrue(entered.wait(5))
            self.assertEqual(schedules.tick(self.mission, now=scheduled["first_at"]), [])
            claimed, = self.store.list()
            self.assertEqual(claimed["outcome"], "launching")
            self.store.set_paused(claimed["id"], claimed["revision"], True)
        finally:
            release.set()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(results[0]["outcome"], "started")
        self.assertTrue(self.store.list()[0]["paused"])

    def test_dead_scheduler_claim_is_recovered_without_restarting_occurrence(self):
        scheduled = self.create(interval_seconds=3600)
        attempt = self.store._record_attempt(scheduled, scheduled["first_at"], None)
        self.statuses[attempt["task_id"]] = dict(state="running", children=[])
        with patch.object(schedules, "_owner_alive", return_value=False):
            interrupted, = schedules.tick(self.mission, now=scheduled["first_at"] + 1)
        self.assertEqual(interrupted["detail"], schedules.DETAILS["interrupted"])
        result, = schedules.tick(self.mission, now=scheduled["first_at"] + 3600)
        self.assertEqual(result["detail"], schedules.DETAILS["active"])
        self.assertEqual(self.calls, [])

    def test_partial_launch_failure_is_consumed_and_remains_subject_to_overlap(self):
        scheduled = self.create(interval_seconds=3600)

        def fail(*args, fleet_id, **kwargs):
            self.statuses[fleet_id] = dict(state="queued")
            raise OSError("A launch stage failed")

        self.mission.launch_fleet = fail
        result, = schedules.tick(self.mission, now=scheduled["first_at"])
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(schedules.tick(self.mission, now=scheduled["first_at"]), [])
        result, = schedules.tick(self.mission, now=scheduled["first_at"] + 3600)
        self.assertEqual(result["detail"], schedules.DETAILS["active"])


if __name__ == "__main__":
    unittest.main()
