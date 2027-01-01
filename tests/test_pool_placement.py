"""Placement previews use scheduler admission without changing its state."""
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kazeni import gpu, host_pressure, pool_placement, scheduler


class LocalCapacity(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.base = Path(directory)
        self.project = "a" * 64
        self.mission = SimpleNamespace(_owner=SimpleNamespace(tasks=self.base / self.project))
        self.sample = self.enterContext(patch.object(host_pressure, "sample",
                                                    return_value=host_pressure.Sample()))
        self.enterContext(patch.object(scheduler, "_cgroup_available_mib", return_value=None))
        self.enterContext(patch.object(scheduler, "cgroup", return_value=None))
        self.memory = self.enterContext(patch.object(scheduler, "available_mib", return_value=12000))
        self.cpus = self.enterContext(patch.object(scheduler, "_cpus", return_value=12))
        self.enterContext(patch.object(scheduler, "total_mib", return_value=16000))
        self.enterContext(patch.dict(os.environ, {"KAZENI_MAX_VMS": "2"}))

    def preview(self, **kwargs):
        return pool_placement.local_capacity(self.mission, **kwargs)

    def test_available_without_creating_scheduler_files(self):
        self.assertEqual(self.preview()["available"], 2)
        self.assertEqual(list(self.base.iterdir()), [])

    def test_busy_scheduler_does_not_hold_up_the_preview(self):
        with scheduler._mutex(self.base):
            result = self.preview()
        self.assertTrue(result["blocked"])
        self.assertEqual(result["available"], 0)

    def test_cpu_memory_disk_and_host_pressure(self):
        with patch.object(scheduler, "_cpus", return_value=2):
            self.assertIn("CPU", self.preview(device_model=True)["reason"])
        self.memory.return_value = 2000
        self.assertIn("memory", self.preview()["reason"])
        self.memory.return_value = 12000
        self.sample.return_value = host_pressure.Sample(disk_free_bytes=0)
        self.assertIn("disk", self.preview()["reason"])
        self.sample.return_value = host_pressure.Sample(available_mib=100)
        self.assertEqual(self.preview()["available"], 0)
        self.assertFalse((self.base / "scheduler-pressure.json").exists())

    def test_project_quota_caps_slots_and_blocks_after_reservation(self):
        scheduler.set_quota(self.base, self.project, vms=1)
        self.assertEqual(self.preview()["available"], 1)
        reservation, reason = scheduler.reserve(self.base, project=self.project)
        self.assertIsNone(reason)
        self.addCleanup(reservation.close)
        result = self.preview()
        self.assertEqual(result["available"], 0)
        self.assertTrue(result["blocked"])
        self.assertIn("project quota", result["reason"])

    def test_queue_holds_older_jobs_and_preview_keeps_abandoned_tickets(self):
        with patch.dict(os.environ, {"KAZENI_MAX_VMS": "1"}):
            ticket = scheduler.enqueue(self.base, "older")
            self.addCleanup(ticket.close)
            abandoned = self.base / "ticket-abandoned"
            abandoned.touch()
            before = ticket.path.read_bytes()
            result = self.preview()
            self.assertEqual((result["available"], result["queued"], result["blocked"]), (0, 1, False))
            self.assertIn("older queued job", result["reason"])
            self.assertEqual(ticket.path.read_bytes(), before)
            self.assertTrue(abandoned.exists())

    def test_gpu_minimum_and_reservation_preview(self):
        with patch.object(gpu, "_devices", return_value={Path("/sys/card0"): 8192}):
            self.assertEqual(self.preview(gpu_policy="reserve", min_vram_mib=4096)["available"], 1)
            with gpu.reserve(self.base, 4096):
                result = self.preview(gpu_policy="reserve", min_vram_mib=4096)
                self.assertEqual(result["available"], 0)
                self.assertFalse(result["blocked"])
        self.assertTrue(self.preview(gpu_policy="any", min_vram_mib=4096)["blocked"])


class DestinationRanking(unittest.TestCase):
    local = dict(available=0, blocked=False, reason="Local slots full", queued=0)

    @staticmethod
    def worker(name, **kwargs):
        return dict(dict(worker=name, approved=True, stale=False, compatible=True,
                         accepting=True, available=1, reason="", gpu=None, gpu_free=None), **kwargs)

    def test_local_first_and_quota_blocks_every_destination(self):
        rows = [self.worker("remote")]
        self.assertEqual(pool_placement.choose(dict(self.local, available=1), rows)["decision"], "local")
        result = pool_placement.choose(dict(self.local, blocked=True, reason="Quota reached"), rows)
        self.assertEqual((result["decision"], result["worker"], result["reason"]), ("blocked", None, "Quota reached"))

    def test_order_and_preferred_gpu(self):
        rows = [self.worker("more slots", available=3),
                self.worker("first GPU", gpu={"count": 1}),
                self.worker("second GPU", gpu={"count": 2})]
        self.assertEqual(pool_placement.choose(self.local, rows)["worker"], "more slots")
        self.assertEqual(pool_placement.choose(self.local, rows, gpu_policy="prefer")["worker"], "first GPU")
        self.assertNotIn("eligible", rows[0])

    def test_excludes_invalid_and_unsuitable_nodes(self):
        hardware = {"count": 1, "vram_mib": 8192}
        rows = [self.worker("stale", stale=True), self.worker("unapproved", approved=False),
                self.worker("incompatible", compatible=False), self.worker("full", available=0),
                self.worker("malformed", available=True), self.worker("paused", accepting=False),
                self.worker("unknown GPU"), self.worker("busy GPU", gpu=hardware),
                self.worker("ready", gpu=hardware, gpu_free=hardware)]
        result = pool_placement.choose(self.local, rows, gpu_policy="reserve", min_vram_mib=4096)
        self.assertEqual(result["worker"], "ready")
        self.assertEqual([row["eligible"] for row in result["workers"]], [False] * 8 + [True])
        self.assertTrue(all(row["reason"] for row in result["workers"]))
        self.assertEqual(pool_placement.choose(self.local, rows[:-1], gpu_policy="reserve")["decision"], "wait")
        self.assertEqual(pool_placement.choose(self.local, rows, gpu_policy="invalid")["decision"], "blocked")


if __name__ == "__main__":
    unittest.main()
