"""Fair queue order, bounded backfill and per-project quotas without a VM."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from kazeni import host_pressure, quotas, scheduler, scheduling

A, B = "a" * 64, "b" * 64


class Base(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        os.chmod(self.base, 0o700)
        self.sample = self.enterContext(patch.object(host_pressure, "sample",
                                                   return_value=host_pressure.Sample()))
        for name, value in (("available_mib", 64 * 1024), ("_cpus", 12),
                            ("total_mib", 64 * 1024), ("cgroup", None)):
            mock = patch.object(scheduler, name, return_value=value)
            setattr(self, name.strip("_").removesuffix("_mib"), mock.start())
            self.addCleanup(mock.stop)
        limits = patch.dict(os.environ, {"KAZENI_MAX_VMS": "4"})
        limits.start()
        self.addCleanup(limits.stop)

    def reserve(self, **kwargs):
        slot, reason = scheduler.reserve(self.base, **kwargs)
        if slot:
            self.addCleanup(slot.close)
        return slot, reason

    def ticket(self, task, project=A, since=None, **workload):
        ticket = scheduler.enqueue(self.base, task, project=project, **workload)
        self.addCleanup(ticket.close)
        if since is not None:
            ticket.data["since"] = since
            ticket.lock.seek(0)
            ticket.lock.truncate()
            ticket.lock.write(json.dumps(ticket.data).encode())
            ticket.lock.flush()
        return ticket


class Quotas(Base):
    def test_no_quota_keeps_previous_behaviour(self):
        for _ in range(4):
            self.assertIsNotNone(self.reserve(project=A)[0])
        self.assertEqual(self.reserve(project=A)[1], "Waiting for a VM slot (4 active)")
        self.assertEqual(scheduler.get_quota(self.base, A), {})

    def test_vm_quota_limits_only_its_project(self):
        scheduler.set_quota(self.base, A, vms=1)
        self.assertIsNotNone(self.reserve(project=A)[0])
        self.assertEqual(self.reserve(project=A),
                         (None, "Waiting for project quota: 1 of 1 VMs active"))
        self.assertIsNotNone(self.reserve(project=B)[0])
        self.assertIsNotNone(self.reserve()[0])
        status = scheduler.project_status(self.base, A)
        self.assertEqual((status["quota"], status["usage"]["vms"]), ({"vms": 1}, 1))

    def test_cpu_and_memory_quotas_use_job_sizes(self):
        scheduler.set_quota(self.base, A, cpus=4, mib=8192)
        self.assertIsNotNone(self.reserve(project=A, windows=True)[0])
        self.assertIsNotNone(self.reserve(project=A)[0])
        self.assertEqual(self.reserve(project=A)[1],
                         "Waiting for project quota: 4 of 4 CPU threads reserved")
        self.assertEqual(self.reserve(project=A, device_model=True)[1],
                         "Project quota of 4 CPU threads is below this job's 5; raise the quota")
        scheduler.set_quota(self.base, B, mib=4000)
        self.assertIn("below this job's 4096 MiB", self.reserve(project=B, windows=True)[1])

    def test_release_frees_quota_and_clearing_removes_entry(self):
        scheduler.set_quota(self.base, A, vms=1)
        slot, _ = self.reserve(project=A)
        slot.close()
        self.assertIsNotNone(self.reserve(project=A)[0])
        scheduler.set_quota(self.base, A, vms=0)
        self.assertEqual(quotas.load(self.base), {})

    def test_file_is_private_and_invalid_entries_mean_no_limit(self):
        scheduler.set_quota(self.base, A, vms=2, mib=6144)
        mode = (self.base / quotas.FILE).stat().st_mode
        self.assertEqual(stat.S_IMODE(mode), 0o600)
        self.assertEqual(scheduler.get_quota(self.base, A), {"vms": 2, "mib": 6144})
        (self.base / quotas.FILE).write_text(json.dumps(
            {"projects": {A: {"vms": "2", "cpus": True, "mib": 512}, "../x": {"vms": 1}}}))
        self.assertEqual(quotas.load(self.base), {})
        (self.base / quotas.FILE).write_text("{")
        self.assertEqual(quotas.load(self.base), {})
        os.chmod(self.base / quotas.FILE, 0o644)
        self.assertEqual(quotas.load(self.base), {})

    def test_unreadable_or_malformed_policy_blocks_admission_and_preserves_settings(self):
        scheduler.set_quota(self.base, A, vms=1)
        file = self.base / quotas.FILE
        original = file.read_bytes()
        file.chmod(0o644)
        slot, reason = self.reserve(project=A)
        self.assertIsNone(slot)
        self.assertIn("quotas.json", reason)
        with self.assertRaises(ValueError):
            scheduler.set_quota(self.base, B, cpus=4)
        self.assertEqual(file.read_bytes(), original)
        file.chmod(0o600)
        file.write_text('{"version": 1, "projects": {"unrelated": {}}}')
        self.assertIsNone(self.reserve(project=A)[0])
        file.write_bytes(original)
        self.assertIsNotNone(self.reserve(project=A)[0])

    def test_invalid_quota_values_are_rejected(self):
        for values in ({"vms": 5}, {"cpus": -1}, {"mib": 100}, {"vms": True}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                scheduler.set_quota(self.base, A, **values)
        with self.assertRaises(ValueError):
            scheduler.set_quota(self.base, "../x", vms=1)


class Queue(Base):
    def test_older_job_that_fits_goes_first(self):
        old = self.ticket("1" * 24)
        young = self.ticket("2" * 24, project=B)
        self.available.return_value = 4 * 1024
        self.assertEqual(self.reserve(project=B, ticket=young),
                         (None, "Waiting for 1 older queued job to start first"))
        slot, _ = self.reserve(project=A, ticket=old)
        self.assertIsNotNone(slot)
        self.assertFalse(old.path.exists())
        self.assertEqual(scheduling.waiting(self.base)[0]["task"], young.task)

    def test_equal_arrival_timestamps_have_a_stable_order(self):
        now = time.time()
        first = self.ticket("1" * 24, since=now)
        second = self.ticket("2" * 24, since=now)
        self.available.return_value = 4 * 1024
        self.assertIsNone(self.reserve(project=A, ticket=second)[0])
        self.assertIsNotNone(self.reserve(project=A, ticket=first)[0])

    def test_both_start_when_capacity_allows(self):
        old, young = self.ticket("1" * 24), self.ticket("2" * 24)
        self.assertIsNotNone(self.reserve(project=A, ticket=young)[0])
        self.assertIsNotNone(self.reserve(project=A, ticket=old)[0])

    def test_bounded_backfill_then_capacity_is_held(self):
        self.available.return_value = 4 * 1024 + 512  # Fits Linux (4 GiB), not Windows (5 GiB).
        # Running guests are already resident, so each small job sees the same free memory.
        self.enterContext(patch.object(scheduler, "_memory_mib", return_value=scheduler.VM_MIB))
        old = self.ticket("1" * 24, windows=True, mode="ci")
        for index in range(scheduling.MAX_BYPASS):
            small = self.ticket(f"{index + 2}" * 24)
            slot, _ = self.reserve(project=A, ticket=small)
            self.assertIsNotNone(slot, index)
            slot.attach(12345 + index)
        self.assertEqual(scheduling.waiting(self.base)[0]["bypassed"], scheduling.MAX_BYPASS)
        late = self.ticket("9" * 24)
        _, reason = self.reserve(project=A, ticket=late)
        self.assertRegex(reason, r"Holding capacity for an older Windows CI job \(waiting under a minute\)")
        status = scheduler.project_status(self.base, A)
        self.assertEqual([job["protected"] for job in status["waiting"]], [True, False])

    def test_aged_job_is_protected_from_starvation(self):
        self.available.return_value = 4 * 1024 + 512
        self.ticket("1" * 24, windows=True, since=time.time() - scheduling.AGE_LIMIT - 60)
        _, reason = self.reserve(project=B)
        self.assertEqual(reason, "Holding capacity for an older Windows job (waiting 6 min)")
        self.available.return_value = 10 * 1024
        self.assertIsNotNone(self.reserve(project=B)[0])

    def test_quota_blocked_job_never_holds_capacity(self):
        scheduler.set_quota(self.base, A, vms=1)
        self.reserve(project=A)
        self.ticket("1" * 24, since=time.time() - scheduling.AGE_LIMIT - 60)
        self.assertIsNotNone(self.reserve(project=B)[0])

    def test_pressure_waits_preserve_queue_order_and_bypass_counts(self):
        now = time.time() - scheduling.AGE_LIMIT - 60
        oldest = self.ticket("first", since=now)
        older = self.ticket("second", since=now + 1)
        younger = self.ticket("third", project=B, since=now + 2)
        self.sample.return_value = host_pressure.Sample(io={"full": {"avg10": 7, "avg60": 7}})
        clock = self.enterContext(patch.object(scheduler.time, "monotonic", return_value=100))
        reason = "Waiting for host I/O pressure to ease"
        self.assertEqual(self.reserve(project=B, ticket=younger), (None, reason))
        report = scheduler.project_status(self.base, B)
        self.assertEqual([(item["task"], item["reason"]) for item in report["waiting"]],
                         [(younger.task, reason)])
        clock.return_value += host_pressure.IDLE_GRACE
        # The probe goes to the first job. Other pressure-blocked tickets cannot
        # invoke age protection in the queue simulation.
        self.assertEqual(self.reserve(project=B, ticket=younger),
                         (None, "Waiting for 1 older queued job to start first"))
        slot, _ = self.reserve(project=A, ticket=oldest)
        self.assertIsNotNone(slot)
        self.assertEqual(self.reserve(project=B, ticket=younger), (None, reason))
        self.assertEqual([(item["task"], item["bypassed"]) for item in scheduling.waiting(self.base)],
                         [(older.task, 0), (younger.task, 0)])
        self.sample.return_value = host_pressure.Sample()
        self.assertIsNotNone(self.reserve(project=B, ticket=younger)[0])

    def test_dead_worker_ticket_is_ignored(self):
        program = ("import os, sys\nfrom pathlib import Path\nfrom kazeni import scheduler\n"
                   "scheduler.enqueue(Path(sys.argv[1]), '1' * 24, windows=True)\nos._exit(0)\n")
        subprocess.run([sys.executable, "-c", program, self.base], check=True, timeout=10)
        self.assertEqual(scheduling.waiting(self.base), [])
        self.assertFalse((self.base / ("ticket-" + "1" * 24)).exists())
        self.assertEqual(scheduler.summary(self.base)["queued"], 0)

    def test_duplicate_ticket_is_refused(self):
        self.ticket("1" * 24)
        with self.assertRaises(RuntimeError):
            scheduler.enqueue(self.base, "1" * 24)
        with self.assertRaises(ValueError):
            scheduler.enqueue(self.base, "../x")


class Worker(Base):
    def test_quota_wait_is_recorded_and_ticket_released_on_cancel(self):
        from kazeni import worker
        from kazeni.controller import read, record
        tasks = self.base / A
        tasks.mkdir(mode=0o700)
        task = tasks / ("c" * 24)
        task.mkdir()
        now = time.time()
        record(task, {}, mode="report", state="queued", commit="a" * 40,
               created_at=now, expires_at=now + 60)
        scheduler.set_quota(self.base, A, vms=1)
        self.reserve(project=A)
        seen = []

        def sleep(_):
            seen.append((read(task)["waiting"], scheduler.project_status(self.base, A)["waiting"]))
            (task / "cancel").touch()

        with patch.object(worker.time, "sleep", side_effect=sleep), \
                patch.object(worker.signal, "signal"):
            worker.run(task, self.base, "iso", False, 0)
        data = read(task)
        self.assertEqual(data["outcome"], "cancelled")
        wait_reason, waiting = seen[0]
        self.assertEqual(wait_reason, "Waiting for project quota: 1 of 1 VMs active")
        self.assertEqual([(job["task"], job["reason"]) for job in waiting],
                         [(task.name, wait_reason)])
        self.assertEqual(scheduling.waiting(self.base), [])


class Dialog(Base):
    def test_dialog_saves_project_quota_and_describes_queue(self):
        try:
            from PySide6 import QtWidgets as W
        except ModuleNotFoundError as exc:
            if exc.name != "PySide6":
                raise
            self.skipTest("PySide6 unavailable in the non-GUI suite")
        from kazeni import quota_dialog
        self.app = W.QApplication.instance() or W.QApplication([])
        tasks = self.base / A
        tasks.mkdir(mode=0o700)
        mission = type("Mission", (), {})()
        mission.repo = Path("/project")
        mission._owner = type("Owner", (), {"tasks": tasks})()
        self.ticket("1" * 24, mode="ci")
        dialog = quota_dialog.QuotaDialog(None, mission)
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.values(), {"vms": 0, "cpus": 0, "mib": 0})
        self.assertIn("Queued Linux CI job #1 of 1", dialog.usage.text())
        dialog.cpus.setValue(1)
        self.assertIn("below one Linux guest", dialog.notice.text())
        dialog.cpus.setValue(0)
        dialog.mib.setValue(512)
        self.assertFalse(dialog.save_button.isEnabled())
        dialog.vms.setValue(2)
        dialog.mib.setValue(8192)
        dialog._save()
        self.assertTrue(dialog.saved)
        self.assertEqual(scheduler.get_quota(self.base, A), {"vms": 2, "mib": 8192})
        lines = quota_dialog.describe(quota_dialog.status(mission))
        self.assertEqual(lines[0], "Project quota: 0 of 2 VMs · 0 CPU threads (no limit) · 0 of 8192 MiB")


if __name__ == "__main__":
    unittest.main()
