"""Scheduling checks without a VM or on-device model."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from kazeni import host_pressure, scheduler


class Scheduler(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.sample = self.enterContext(patch.object(host_pressure, "sample",
                                                   return_value=host_pressure.Sample()))
        available = patch.object(scheduler, "available_mib", return_value=7 * 1024)
        self.available = available.start()
        self.addCleanup(available.stop)
        limits = patch.dict(os.environ, {"KAZENI_MAX_VMS": "4"})
        limits.start()
        self.addCleanup(limits.stop)
        cpus = patch.object(scheduler, "_cpus", return_value=12)
        self.cpus = cpus.start()
        self.addCleanup(cpus.stop)
        # Isolate these checks from the test host's real memory and cgroup budget.
        for name, value in (("total_mib", 64 * 1024), ("cgroup", None)):
            host = patch.object(scheduler, name, return_value=value)
            host.start()
            self.addCleanup(host.stop)

    def test_headless_priority_only_changes_on_desktop_hosts(self):
        with patch.object(os, "getpriority", return_value=0) as priority, patch.object(os, "setpriority") as set_nice:
            scheduler.background_priority(self.base, window=True)
            scheduler.set_profile(self.base, "dedicated")
            scheduler.background_priority(self.base, window=False)
            set_nice.assert_not_called()
            for profile in ("automatic", "desktop-first"):
                scheduler.set_profile(self.base, profile)
                scheduler.background_priority(self.base, window=False)
                set_nice.assert_called_once_with(os.PRIO_PROCESS, 0, 5)
                set_nice.reset_mock()
            for inherited in (5, 10):
                priority.return_value = inherited
                scheduler.background_priority(self.base, window=False)
            set_nice.assert_not_called()

    def test_mixed_guests_share_the_budget_and_keep_pids_private(self):
        self.available.return_value = 12 * 1024
        with patch.object(scheduler, "total_mib", return_value=15872):
            slot, _ = scheduler.reserve(self.base, device_model=True)
            self.addCleanup(slot.close)
            slot.attach(os.getpid())
            second, reason = scheduler.reserve(self.base, windows=True)
            self.assertIsNone(second)
            self.assertIn("reserved memory", reason)
            summary = scheduler.summary(self.base)
            self.assertEqual(summary["reserved_mib"], scheduler.VM_MIB + scheduler.MODEL_MIB)
            self.assertNotIn("jobs", summary)
            self.assertNotIn("pid", str(summary))

    def test_simultaneous_boots_share_host_headroom(self):
        with ThreadPoolExecutor(max_workers=4) as threads:
            results = list(threads.map(lambda _: scheduler.reserve(self.base), range(4)))
        slots = [slot for slot, _ in results if slot is not None]
        for slot in slots:
            self.addCleanup(slot.close)
        self.assertEqual(len(slots), 2)
        self.assertEqual(scheduler.summary(self.base)["active"], 2)
        self.assertEqual([reason for _, reason in results if reason],
                         ["Waiting for 4 GiB available memory"] * 2)

    def test_running_vm_memory_is_not_charged_twice(self):
        slot, _ = scheduler.reserve(self.base)
        self.addCleanup(slot.close)
        slot.attach(12345)
        self.available.return_value = 4 * 1024
        with patch.object(scheduler, "_memory_mib", return_value=3 * 1024) as read:
            second, _ = scheduler.reserve(self.base)
        self.assertIsNotNone(second)
        self.addCleanup(second.close)
        read.assert_called_once_with(Path("/proc/12345/status"), "RssAnon")

    def test_guest_overage_holds_queue_until_memory_is_available_again(self):
        self.available.return_value = 10 * 1024
        with patch.object(scheduler, "total_mib", return_value=15872), \
                patch.object(scheduler, "_memory_mib", return_value=6 * 1024) as resident:
            first, _ = scheduler.reserve(self.base)
            self.addCleanup(first.close)
            first.attach(12345)
            project = "a" * 64
            queued = scheduler.enqueue(self.base, "next", project=project)
            self.addCleanup(queued.close)
            reason = "Waiting for existing guests to release reserved memory"

            forecast = scheduler.summary(self.base)
            self.assertEqual((forecast["guest_resident_mib"], forecast["pending_mib"]), (6144, 0))
            self.assertEqual(forecast["reason"], reason)
            self.assertEqual(scheduler.project_status(self.base, project)["waiting"][0]["reason"], reason)
            self.assertEqual(scheduler.forecast_fleet(self.base, [False])["reason"], reason)
            self.assertEqual(scheduler.reserve(self.base, project=project, ticket=queued), (None, reason))
            self.assertFalse(first.lock.closed)
            resident.return_value = scheduler.VM_MIB
            second, reason = scheduler.reserve(self.base, project=project, ticket=queued)
            self.assertIsNone(reason)
            self.addCleanup(second.close)
            self.assertEqual(scheduler.summary(self.base)["queued"], 0)

    def test_guest_overage_does_not_pay_another_guests_pending_memory(self):
        self.available.return_value = 20 * 1024
        first, _ = scheduler.reserve(self.base, device_model=True)
        self.addCleanup(first.close)
        second, _ = scheduler.reserve(self.base)
        self.addCleanup(second.close)
        first.attach(12345)
        with patch.object(scheduler, "_memory_mib", return_value=10 * 1024):
            self.available.return_value = 7 * 1024 + 1023
            report = scheduler.summary(self.base)
            self.assertEqual(report["pending_mib"], scheduler.MODEL_MIB + scheduler.VM_MIB)
            self.assertEqual(report["available"], 0)
            self.assertIsNone(scheduler.reserve(self.base)[0])

    def test_restore_ticket_explains_the_same_disk_floor_as_admission(self):
        self.sample.return_value = host_pressure.Sample(disk_free_bytes=1024 * host_pressure.MIB)
        project = "a" * 64
        ticket = scheduler.enqueue(self.base, "resume", project=project, restoring=True)
        self.addCleanup(ticket.close)
        self.assertIsNone(scheduler.project_status(self.base, project)["waiting"][0]["reason"])
        slot, reason = scheduler.reserve(self.base, project=project, ticket=ticket, restoring=True)
        self.assertIsNone(reason)
        self.addCleanup(slot.close)

    def test_windows_reserves_four_gib_and_shares_headroom(self):
        self.available.return_value = 5 * 1024 - 1
        self.assertEqual(scheduler.reserve(self.base, windows=True),
                         (None, "Waiting for 5 GiB available memory"))
        self.available.return_value += 1
        slot, _ = scheduler.reserve(self.base, windows=True)
        self.addCleanup(slot.close)
        self.assertEqual(slot.data["cpus"], 2)
        slot.attach(12345)
        self.available.return_value = 4 * 1024
        with patch.object(scheduler, "_memory_mib", return_value=4 * 1024):
            linux, _ = scheduler.reserve(self.base)
        self.assertIsNotNone(linux)
        self.addCleanup(linux.close)

    def test_device_reserves_memory_and_cpu(self):
        self.cpus.return_value = 4
        _, reason = scheduler.reserve(self.base, device_model=True)
        self.assertEqual(reason, "Waiting for 5 available CPU threads")
        self.cpus.return_value = 12
        self.available.return_value -= 1
        _, reason = scheduler.reserve(self.base, device_model=True)
        self.assertEqual(reason, "Waiting for 7 GiB available memory")
        self.available.return_value += 1
        slot, _ = scheduler.reserve(self.base, device_model=True)
        self.assertIsNotNone(slot)
        self.addCleanup(slot.close)
        _, reason = scheduler.reserve(self.base)
        self.assertEqual(reason, "Waiting for 4 GiB available memory")

    def test_cap_and_release(self):
        with patch.dict(os.environ, {"KAZENI_MAX_VMS": "1"}):
            slot, _ = scheduler.reserve(self.base)
            self.addCleanup(slot.close)
            _, reason = scheduler.reserve(self.base)
            self.assertEqual(reason, "Waiting for a VM slot (1 active)")
            slot.close()
            self.assertEqual(scheduler.summary(self.base)["active"], 0)

    def test_other_client_cannot_ignore_existing_lower_limit(self):
        with patch.dict(os.environ, {"KAZENI_MAX_VMS": "1"}):
            first, _ = scheduler.reserve(self.base)
        self.addCleanup(first.close)
        self.assertEqual(scheduler.summary(self.base)["limit"], 1)
        second, _ = scheduler.reserve(self.base)
        self.assertIsNone(second)
        first.close()
        self.assertEqual(scheduler.summary(self.base)["limit"], 4)

    def test_mixed_model_forecast_uses_each_child_cost_without_reserving(self):
        self.assertEqual(scheduler.forecast_fleet(self.base, [False, False])["available"], 2)
        self.assertEqual(scheduler.forecast_fleet(self.base, [False, True])["available"], 1)
        self.available.return_value = 10 * 1024
        self.assertEqual(scheduler.forecast_fleet(self.base, [True, False])["available"], 2)
        self.cpus.return_value = 6
        self.assertEqual(scheduler.forecast_fleet(self.base, [True, False])["available"], 1)
        self.assertEqual(scheduler.summary(self.base)["active"], 0)

    def test_sixteen_gb_profiles_forecast_and_admit_concurrent_guests(self):
        self.available.return_value = 13 * 1024
        self.cpus.return_value = 8
        with patch.object(scheduler, "total_mib", return_value=15872):
            self.assertEqual(scheduler.summary(self.base)["profile"], "automatic")
            for profile, slots in (("automatic", 2), ("desktop-first", 1), ("dedicated", 4)):
                with self.subTest(profile=profile), ExitStack() as reservations:
                    scheduler.set_profile(self.base, profile)
                    forecast = scheduler.summary(self.base)
                    self.assertEqual((forecast["profile"], forecast["available"]), (profile, slots))
                    with ThreadPoolExecutor(max_workers=5) as threads:
                        results = list(threads.map(lambda _: scheduler.reserve(self.base), range(5)))
                    for reservation, _ in results:
                        if reservation:
                            reservations.callback(reservation.close)
                    self.assertEqual(sum(slot is not None for slot, _ in results), slots)
                    self.assertEqual({reason for slot, reason in results if slot is None},
                                     {forecast["reason"]})

    def test_profile_changes_apply_to_new_admissions_with_guests_running(self):
        scheduler.set_profile(self.base, "dedicated")
        leases = self.enterContext(ExitStack())
        first, _ = scheduler.reserve(self.base)
        leases.callback(first.close)
        second, _ = scheduler.reserve(self.base)
        leases.callback(second.close)
        scheduler.set_profile(self.base, "desktop-first")
        report = scheduler.summary(self.base)
        self.assertEqual((report["active"], report["limit"], report["available"]), (2, 1, 0))
        self.assertIsNone(scheduler.reserve(self.base)[0])
        first.close()
        second.close()
        desktop, _ = scheduler.reserve(self.base)
        leases.callback(desktop.close)
        scheduler.set_profile(self.base, "automatic")
        vm, _ = scheduler.reserve(self.base)
        self.assertIsNotNone(vm)
        leases.callback(vm.close)

    def test_forecast_matches_workload_and_pending_memory_checks(self):
        slot, _ = scheduler.reserve(self.base)
        self.addCleanup(slot.close)
        self.assertEqual(scheduler.summary(self.base)["available"], 1)
        for workload in ({"windows": True}, {"device_model": True}):
            estimate = scheduler.summary(self.base, **workload)
            self.assertEqual(estimate["available"], 0)
            self.assertEqual(scheduler.reserve(self.base, **workload), (None, estimate["reason"]))
        slot.attach(12345)
        self.available.return_value = 5 * 1024
        with patch.object(scheduler, "_memory_mib", return_value=3 * 1024):
            self.assertEqual(scheduler.summary(self.base, windows=True)["available"], 1)
        self.cpus.return_value = 4
        estimate = scheduler.summary(self.base, device_model=True)
        self.assertEqual((estimate["available"], estimate["reason"]),
                         (0, "Waiting for 5 available CPU threads"))

    def test_running_guest_survives_pressure_and_forecasts_match_reserve(self):
        self.available.return_value = 32 * 1024
        slot, _ = scheduler.reserve(self.base)
        self.addCleanup(slot.close)
        io = {"full": {"avg10": 6, "avg60": 5}}
        self.sample.return_value = host_pressure.Sample(io=io, swap_mib=1024)
        reason = "Waiting for host I/O pressure to ease"
        self.assertEqual(scheduler.reserve(self.base), (None, reason))
        forecast = scheduler.summary(self.base)
        self.assertEqual((forecast["active"], forecast["available"], forecast["reason"]),
                         (1, 0, reason))
        self.assertEqual(forecast["pressure"], {"memory": None, "io": io, "cpu": None, "disk_free_mib": None,
                                                "cgroup_cpu": (), "cgroup_memory": (),
                                                "swap_mib": 1024, "reason": reason})
        self.assertEqual(scheduler.forecast_fleet(self.base, [False]),
                         {"available": 0, "reason": reason})
        self.assertFalse(slot.lock.closed)

        project = "a" * 64
        ticket = scheduler.enqueue(self.base, "pressure", project=project)
        self.addCleanup(ticket.close)
        self.assertEqual(scheduler.project_status(self.base, project)["waiting"][0]["reason"], reason)
        self.assertEqual(scheduler.reserve(self.base, project=project, ticket=ticket), (None, reason))
        self.sample.return_value = host_pressure.Sample(io={"full": {"avg10": 2, "avg60": 2}})
        self.assertIsNone(scheduler.project_status(self.base, project)["waiting"][0]["reason"])
        admitted, reason = scheduler.reserve(self.base, project=project, ticket=ticket)
        self.assertIsNone(reason)
        self.addCleanup(admitted.close)
        self.assertFalse(slot.lock.closed)
        self.assertEqual(scheduler.summary(self.base)["queued"], 0)

    def test_disk_floor_depends_on_the_job_and_never_strands_a_restore(self):
        def free(mib):
            return patch.object(scheduler.host_pressure, "sample", return_value=scheduler.host_pressure.Sample(
                available_mib=65536, disk_free_bytes=mib * scheduler.host_pressure.MIB))

        with free(6 * 1024):
            slot, reason = scheduler.reserve(self.base, windows=True)
            self.assertEqual((slot, reason), (None, "Waiting for 8 GiB free disk space for VM working files"))
            # An older Windows job waiting for disk does not hold back a Linux job.
            older = scheduler.enqueue(self.base, "w" * 24, windows=True)
            self.addCleanup(older.close)
            slot, reason = scheduler.reserve(self.base)
            self.assertIsNone(reason)
            slot.close()
        with free(1024):
            self.assertIn("4 GiB free disk", scheduler.reserve(self.base)[1])
            slot, reason = scheduler.reserve(self.base, restoring=True)
            self.assertIsNone(reason)
            slot.close()
        with free(100):
            self.assertIn("512 MiB free disk", scheduler.reserve(self.base, restoring=True)[1])

    def test_space_promised_to_running_ci_jobs_is_not_free(self):
        gib = 1024 ** 3
        self.available.return_value = 32 * 1024

        def free(size):
            return patch.object(scheduler.host_pressure, "sample", return_value=scheduler.host_pressure.Sample(
                available_mib=65536, disk_free_bytes=size))

        disks = self.base / "vm/disks"
        with free(17 * gib - 1):
            self.assertIn("17 GiB free disk", scheduler.reserve(self.base, disks=disks)[1])
            other, reason = scheduler.reserve(self.base)  # A coding desktop keeps the usual floor.
            self.assertIsNone(reason)
            other.close()
        with free(33 * gib - 1):
            slot, reason = scheduler.reserve(self.base, disks=disks)
            self.assertIsNone(reason)
            self.addCleanup(slot.close)
            self.assertIn("17 GiB free disk", scheduler.reserve(self.base, disks=self.base / "other")[1])
            self.assertNotIn("disks", str(scheduler.summary(self.base)))
            disks.mkdir(parents=True)
            with (disks / "scratch.raw").open("wb") as disk:  # What the job has written is no longer promised.
                disk.write(b"x" * 4 * 1024 ** 2)
                disk.flush()
                os.fsync(disk.fileno())
                disk.truncate(16 * gib)
            again, reason = scheduler.reserve(self.base, disks=self.base / "other")
            self.assertIsNone(reason)
            again.close()
        with free(20 * gib - 8 * 1024 ** 2):
            self.assertIn("4 GiB free disk", scheduler.reserve(self.base)[1])

    def test_container_images_are_part_of_what_a_ci_job_reserves(self):
        gib = 1024 ** 3
        self.available.return_value = 32 * 1024
        disks = self.base / "vm/disks"
        with patch.object(scheduler.host_pressure, "sample", return_value=scheduler.host_pressure.Sample(
                available_mib=65536, disk_free_bytes=20 * gib)):
            self.assertIn("21 GiB free disk", scheduler.reserve(self.base, disks=disks, staged=4 * gib)[1])
            slot, _ = scheduler.reserve(self.base, disks=disks, staged=3 * gib)
            self.addCleanup(slot.close)
        self.assertEqual(scheduler.promised(self.base, self.base / "other"), 19 * gib)
        self.assertEqual(scheduler.promised(self.base, disks), 0)
        self.assertEqual(scheduler.promised(self.base / "missing", disks), 0)

    def test_a_ci_job_with_large_images_is_not_passed_forever(self):
        gib = 1024 ** 3
        self.available.return_value = 64 * 1024
        older = scheduler.enqueue(self.base, "a" * 24, disks=self.base / "a", staged=4 * gib)
        self.addCleanup(older.close)

        def attempt(free, jobs=()):
            own = dict(task="b" * 24, project=None, memory=3328, cpus=2, since=time.time() + 1, floor=17 * 1024,
                       disk=16 * gib)
            observation = scheduler.host_pressure.Sample(available_mib=65536, disk_free_bytes=free * gib)
            resources = scheduler._resources(self.base, jobs, observation)
            return scheduler._queue_reason([older.data], {}, list(jobs), resources, lambda target: True,
                                           scheduler._Pressure(None, None, None), observation, own)

        running = dict(disks=str(self.base / "c"), memory=3328, cpus=2, pid=None, vm_mib=3072)
        self.assertEqual(attempt(20), (None, []))  # Waiting would not help the older job.
        reason, passed = attempt(20, [running])
        self.assertEqual((reason, [ticket["task"] for ticket in passed]), (None, ["a" * 24]))
        (self.base / "c").mkdir()
        self.assertEqual(scheduler._promised(running), 16 * gib)  # A new start has removed the disks for a moment.

    def test_a_newer_ci_job_cannot_take_the_disk_space_of_an_older_one(self):
        gib = 1024 ** 3
        self.available.return_value = 64 * 1024
        disks = [self.base / name / "vm/disks" for name in "ab"]
        older, newer = (scheduler.enqueue(self.base, letter * 24, disks=path) for letter, path in zip("ab", disks))
        self.addCleanup(older.close)
        self.addCleanup(newer.close)
        self.assertEqual((older.data["floor"], older.data["disk"]), (17 * 1024, 16 * gib))
        with patch.object(scheduler.host_pressure, "sample", return_value=scheduler.host_pressure.Sample(
                available_mib=65536, disk_free_bytes=20 * gib)):
            self.assertIn("older queued", scheduler.reserve(self.base, disks=disks[1], ticket=newer)[1])
            slot, reason = scheduler.reserve(self.base, disks=disks[0], ticket=older)
            self.assertIsNone(reason)
            slot.close()

    def test_remote_worker_health_reports_a_hold_as_zero_available(self):
        from kazeni import worker_health, workers

        self.sample.return_value = host_pressure.Sample(disk_free_bytes=0)
        report = scheduler.summary(self.base)
        reason = "Waiting for 4 GiB free disk space for VM working files"
        self.assertEqual(scheduler.reserve(self.base), (None, reason))
        with patch.object(workers, "_call", return_value={"resources": report, "tasks": []}):
            check = worker_health.check_worker(None, {})
        self.assertEqual((check.state, check.resources["available"], check.resources["reason"]),
                         ("Online", 0, reason))
        self.assertNotIn(str(self.base), str(check.resources))

    def test_no_free_swap_requires_more_live_headroom_and_preserves_capacity_injection(self):
        self.sample.return_value = host_pressure.Sample(swap_mib=1024, swap_free_mib=0)
        self.available.return_value = 4 * 1024
        reason = "Waiting for 5 GiB available memory"
        self.assertEqual(scheduler.summary(self.base)["reason"], reason)
        self.assertEqual(scheduler.reserve(self.base), (None, reason))
        targets = []

        def capacity(target):
            targets.append(target)
            return True

        slot, _ = scheduler.reserve(self.base, capacity=capacity)
        self.assertIsNotNone(slot)
        self.addCleanup(slot.close)
        self.assertEqual(targets, [5 * 1024])

    def test_idle_psi_grace_allows_one_guest_until_the_next_idle_period(self):
        self.available.return_value = 32 * 1024
        memory = {"some": {"avg10": 12, "avg60": 10}}
        self.sample.return_value = host_pressure.Sample(memory=memory)
        clock = self.enterContext(patch.object(scheduler.time, "monotonic", return_value=100))
        reason = "Waiting for host memory pressure to ease"
        self.assertEqual(scheduler.reserve(self.base), (None, reason))
        clock.return_value += host_pressure.IDLE_GRACE - 1
        self.assertEqual(scheduler.summary(self.base)["available"], 0)
        clock.return_value += 1
        self.assertEqual(scheduler.summary(self.base)["available"], 1)
        self.assertEqual(scheduler.forecast_fleet(self.base, [False, False]),
                         {"available": 1, "reason": reason})
        self.sample.return_value = host_pressure.Sample(memory=memory, disk_free_bytes=0)
        self.assertIn("free disk space", scheduler.reserve(self.base)[1])
        self.sample.return_value = host_pressure.Sample(memory=memory)
        self.assertEqual(scheduler.reserve(self.base, capacity=lambda _: False),
                         (None, "Waiting for 4 GiB available memory"))
        slot, _ = scheduler.reserve(self.base)
        self.addCleanup(slot.close)
        self.assertEqual(scheduler.reserve(self.base), (None, reason))
        slot.close()
        self.assertEqual(scheduler.reserve(self.base), (None, reason))
        clock.return_value += host_pressure.IDLE_GRACE
        slot, _ = scheduler.reserve(self.base)
        self.assertIsNotNone(slot)
        self.addCleanup(slot.close)

    def test_pressure_latch_is_shared_and_releases_below_half_thresholds(self):
        reason = "Waiting for host memory pressure to ease"
        for short, long, expected in ((4, 2, reason), (1, 1, reason), (0.9, 0.9, None)):
            self.sample.return_value = host_pressure.Sample(
                memory={"full": {"avg10": short, "avg60": long}})
            self.assertEqual(scheduler.summary(self.base)["pressure"]["reason"], expected)

    def test_cpu_pressure_blocks_all_admission_views_until_recovered(self):
        self.available.return_value = 32 * 1024
        clock = self.enterContext(patch.object(scheduler.time, "monotonic", return_value=100))
        project = "a" * 64
        ticket = scheduler.enqueue(self.base, "a" * 24, project=project)
        self.addCleanup(ticket.close)

        def reading(short, long):
            self.sample.return_value = host_pressure.Sample(cpu={"some": {"avg10": short, "avg60": long}})

        reading(30, 5)
        self.assertGreater(scheduler.summary(self.base)["available"], 0)
        reading(30, 20)
        reason = "Waiting for CPU pressure to ease"
        self.assertEqual(scheduler.reserve(self.base, project=project, ticket=ticket), (None, reason))
        clock.return_value += 2 * host_pressure.IDLE_GRACE
        self.assertEqual(scheduler.summary(self.base)["reason"], reason)
        self.assertEqual(scheduler.forecast_fleet(self.base, [False]), {"available": 0, "reason": reason})
        waiting, = scheduler.project_status(self.base, project)["waiting"]
        self.assertEqual(waiting["reason"], reason)
        self.assertFalse(waiting["protected"])
        reading(5, 10)
        self.assertEqual(scheduler.reserve(self.base, project=project, ticket=ticket), (None, reason))
        reading(5, 9)
        slot, reason = scheduler.reserve(self.base, project=project, ticket=ticket)
        self.assertIsNone(reason)
        self.addCleanup(slot.close)

    def test_emergency_headroom_cannot_be_waived_by_capacity_or_idle(self):
        clock = self.enterContext(patch.object(scheduler.time, "monotonic", return_value=100))
        group = {"memory_mib": 8192, "current_mib": 7800, "cpus": None}
        self.sample.return_value = host_pressure.Sample(available_mib=8192)
        reason = "Waiting for host or cgroup memory headroom to recover"
        with patch.object(scheduler, "cgroup", return_value=group):
            self.assertEqual(scheduler.reserve(self.base, capacity=lambda _: True), (None, reason))
            clock.return_value += 2 * host_pressure.IDLE_GRACE
            group["current_mib"] = 7500
            self.assertEqual(scheduler.reserve(self.base, capacity=lambda _: True), (None, reason))
            group["current_mib"] = 8192 - 768
            slot, wait = scheduler.reserve(self.base, capacity=lambda _: True)
            self.assertIsNone(wait)
            self.addCleanup(slot.close)

    def test_desktop_profiles_leave_cpu_capacity_and_keep_single_jobs_eligible(self):
        self.available.return_value = 32 * 1024
        self.cpus.return_value = 4
        self.assertEqual(scheduler.summary(self.base)["available"], 1)
        self.cpus.return_value = 2
        self.assertEqual(scheduler.summary(self.base)["available"], 1)
        self.cpus.return_value = 5
        self.assertEqual(scheduler.summary(self.base, device_model=True)["available"], 1)
        self.cpus.return_value = 4
        scheduler.set_profile(self.base, "dedicated")
        self.assertEqual(scheduler.summary(self.base)["available"], 2)

    def test_dedicated_preserves_cgroup_and_environment_caps(self):
        scheduler.set_profile(self.base, "dedicated")
        self.available.return_value = 13 * 1024
        memory_group = {"memory_mib": 8 * 1024, "current_mib": 512, "cpus": 4}
        with patch.object(scheduler, "cgroup", return_value=memory_group):
            forecast = scheduler.summary(self.base)
            self.assertEqual((forecast["available"], forecast["budget_source"]), (2, "cgroup"))
            first, _ = scheduler.reserve(self.base)
            self.addCleanup(first.close)
        self.assertEqual(scheduler.summary(self.base)["limit"], 2)
        with patch.dict(os.environ, {"KAZENI_MAX_VMS": "1"}):
            self.assertEqual(scheduler.summary(self.base)["available"], 0)

    def test_worker_exit_releases_reservation(self):
        # Exit while holding the lock without forking a multithreaded Qt process.
        program = """
import os, sys
from pathlib import Path
from kazeni import host_pressure, scheduler
host_pressure.sample = lambda *_: host_pressure.Sample(available_mib=7168)
scheduler._cpus = lambda: 12
scheduler.cgroup = lambda: None
slot, _ = scheduler.reserve(Path(sys.argv[1]))
os._exit(0 if slot else 1)
"""
        subprocess.run([sys.executable, "-c", program, self.base], check=True, timeout=10)
        self.assertEqual(scheduler.summary(self.base)["active"], 0)
        slot, _ = scheduler.reserve(self.base)
        self.assertIsNotNone(slot)
        self.addCleanup(slot.close)


class Budget(unittest.TestCase):
    """Conservative VM budgets from host memory and cgroup v2 limits."""

    def setUp(self):
        self.sample = self.enterContext(patch.object(host_pressure, "sample",
                                                   return_value=host_pressure.Sample()))

    def budget(self, total, group=None):
        with patch.object(scheduler, "total_mib", return_value=total), \
                patch.object(scheduler, "cgroup", return_value=group):
            return scheduler.budget()

    def test_sixteen_gb_host_runs_two_linux_guests(self):
        # A 16 GB machine reports about 15.5 GiB MemTotal.
        self.assertEqual(self.budget(15872)["vms"], 2)
        self.assertEqual(self.budget(16384)["vms"], 3)
        self.assertEqual(self.budget(8 * 1024)["vms"], 1)
        self.assertEqual(self.budget(64 * 1024)["vms"], scheduler.MAX_VMS)

    def test_cgroup_limit_wins_when_tighter(self):
        plan = self.budget(64 * 1024, {"memory_mib": 8 * 1024, "current_mib": 512, "cpus": 4})
        self.assertEqual((plan["vms"], plan["source"]), (2, "cgroup"))
        plan = self.budget(15872, {"memory_mib": 32 * 1024, "current_mib": 0, "cpus": None})
        self.assertEqual((plan["vms"], plan["source"]), (2, "host"))

    def test_shmem_and_no_swap_reduce_memory_budget(self):
        self.sample.return_value = host_pressure.Sample(shmem_mib=9728, swap_mib=4096,
                                                      swap_free_mib=4096)
        self.assertEqual(self.budget(24 * 1024)["ceiling_mib"], 7680)
        self.sample.return_value = host_pressure.Sample(shmem_mib=9728, swap_mib=0)
        plan = self.budget(24 * 1024)
        self.assertEqual((plan["vms"], plan["ceiling_mib"]), (2, 6656))

    def test_budget_never_raises_explicit_cap(self):
        with patch.dict(os.environ, {"KAZENI_MAX_VMS": "1"}), \
                patch.object(scheduler, "total_mib", return_value=64 * 1024), \
                patch.object(scheduler, "cgroup", return_value=None):
            self.assertEqual(scheduler._limit(), 1)
        with patch.dict(os.environ, {"KAZENI_MAX_VMS": "4"}), \
                patch.object(scheduler, "total_mib", return_value=15872), \
                patch.object(scheduler, "cgroup", return_value=None):
            self.assertEqual(scheduler._limit(), 2)

    def test_sixteen_gb_reservation_waits_for_budget_slot(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        with patch.dict(os.environ, {"KAZENI_MAX_VMS": "4"}), \
                patch.object(scheduler, "total_mib", return_value=15872), \
                patch.object(scheduler, "cgroup", return_value=None), \
                patch.object(scheduler, "available_mib", return_value=12 * 1024), \
                patch.object(scheduler, "_cpus", return_value=8):
            slots = [scheduler.reserve(base) for _ in range(3)]
            for slot, _ in slots:
                if slot:
                    self.addCleanup(slot.close)
            self.assertEqual([slot is not None for slot, _ in slots], [True, True, False])
            self.assertEqual(slots[2][1], "Waiting for a VM slot (2 active)")
            summary = scheduler.summary(base)
        self.assertEqual((summary["active"], summary["budget_vms"], summary["reserved_mib"]),
                         (2, 2, 2 * scheduler.VM_MIB))
        self.assertEqual(summary["reserved_cpus"], 2 * scheduler.VM_CPUS)

    def test_cgroup_files_constrain_memory_and_cpu(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        group = root / "user.slice" / "kazeni"
        group.mkdir(parents=True)
        (root / "user.slice" / "memory.max").write_text(str(6 * 1024 ** 3) + "\n")
        (root / "user.slice" / "memory.current").write_text(str(1024 ** 3) + "\n")
        (group / "memory.max").write_text("max\n")
        (group / "cpu.max").write_text("250000 100000\n")
        with patch.object(scheduler, "CGROUP_ROOT", root), \
                patch.object(scheduler, "_cgroup_dir", return_value=group.resolve()):
            self.assertEqual(scheduler.cgroup(), {"memory_mib": 6144, "current_mib": 1024, "cpus": 2})
            with patch.object(scheduler, "_memory_mib", return_value=20 * 1024):
                self.assertEqual(scheduler.available_mib(), 5 * 1024)
                # A snapshot that was just written fills the page cache. The kernel can drop it,
                # so it must not keep the suspended desktop from coming back.
                (root / "user.slice" / "memory.current").write_text(str(4 * 1024 ** 3) + "\n")
                self.assertEqual(scheduler.available_mib(), 2 * 1024)
                (root / "user.slice" / "memory.stat").write_text(
                    f"anon 4096\ninactive_file {3 * 1024 ** 3}\nactive_file {1024 ** 3}\n")
                self.assertEqual(scheduler.available_mib(), 5 * 1024)
            with patch.object(scheduler.os, "sched_getaffinity", return_value=set(range(16))):
                self.assertEqual(scheduler._cpus(), 2)

    def test_busy_parent_can_have_less_free_memory_than_child(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            group = root / "parent" / "child"
            group.mkdir(parents=True)
            for path, limit, used in ((group.parent, 16, 15), (group, 6, 2)):
                (path / "memory.max").write_text(str(limit * 1024 ** 3))
                (path / "memory.current").write_text(str(used * 1024 ** 3))
            with patch.object(scheduler, "CGROUP_ROOT", root), \
                    patch.object(scheduler, "_cgroup_dir", return_value=group), \
                    patch.object(scheduler, "_memory_mib", return_value=20 * 1024):
                self.assertEqual(scheduler.cgroup()["memory_mib"], 6 * 1024)
                self.assertEqual(scheduler.available_mib(), 1024)

    def test_unconstrained_cgroup_reports_none(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        (root / "a").mkdir()
        (root / "a" / "memory.max").write_text("max\n")
        (root / "a" / "cpu.max").write_text("max 100000\n")
        with patch.object(scheduler, "CGROUP_ROOT", root), \
                patch.object(scheduler, "_cgroup_dir", return_value=(root / "a").resolve()):
            self.assertIsNone(scheduler.cgroup())
