"""Linux pressure sampling and hold boundaries without host-dependent values."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kazeni import host_pressure


class HostPressure(unittest.TestCase):
    def setUp(self):
        self.proc = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.pressure = self.proc / "pressure"
        self.pressure.mkdir()

    def test_reads_psi_memory_swap_and_the_state_filesystem(self):
        (self.pressure / "memory").write_text(
            "some avg10=9.80 avg60=2.10 avg300=0.25 total=919191\n"
            "full avg10=3.10 avg60=1.00 avg300=0.15 total=123456\n")
        (self.pressure / "cpu").write_text("some avg10=35.00 avg60=25.00 avg300=7.00 total=900\n")
        (self.proc / "meminfo").write_text(
            "MemAvailable: 6553601 kB\nShmem: 9961472 kB\nSwapTotal: 1048576 kB\n"
            "SwapFree: 524288 kB\n")
        disk = SimpleNamespace(f_bavail=4132, f_frsize=4096)
        with patch.object(host_pressure.os, "statvfs",
                          side_effect=[FileNotFoundError, FileNotFoundError, disk]) as stat:
            reading = host_pressure.sample(self.proc / "not-yet-created" / "state", proc=self.proc)
        stat.assert_called_with(self.proc)
        self.assertEqual(reading.memory, {"some": {"avg10": 9.8, "avg60": 2.1},
                                          "full": {"avg10": 3.1, "avg60": 1.0}})
        self.assertEqual(reading.cpu, {"some": {"avg10": 35, "avg60": 25}})
        self.assertIsNone(reading.io)
        self.assertEqual((reading.available_mib, reading.shmem_mib), (6400, 9728))
        self.assertEqual((reading.swap_mib, reading.swap_free_mib), (1024, 512))
        self.assertEqual(reading.disk_free_bytes, disk.f_bavail * disk.f_frsize)

    def test_malformed_and_absent_readings_are_unknown(self):
        (self.pressure / "memory").write_text("full avg10=9 avg60=oops\nsome avg10=nan avg60=9\n")
        (self.pressure / "io").write_text("full avg10=101 avg60=9\nsome avg10=20 avg60=20\n")
        (self.proc / "meminfo").write_text("MemAvailable: invalid kB\nSwapTotal: -2 kB\nSwapFree: 0\n")
        reading = host_pressure.sample(proc=self.proc)
        self.assertIsNone(reading.memory)
        self.assertIsNone(reading.cpu)
        self.assertIsNone(reading.available_mib)
        self.assertIsNone(reading.swap_mib)
        self.assertIsNone(reading.swap_free_mib)
        self.assertIsNone(reading.disk_free_bytes)
        self.assertEqual(reading.io, {"some": {"avg10": 20, "avg60": 20}})
        self.assertEqual(host_pressure.hold_reason(reading), "Waiting for host I/O pressure to ease")
        missing = host_pressure.sample(proc=self.proc / "missing")
        self.assertEqual(missing, host_pressure.Sample())
        self.assertIsNone(host_pressure.hold_reason(missing, host_pressure.stalled(missing, ["io"])))

    def test_cgroup_psi_windows_stay_within_the_same_scope(self):
        group = self.proc / "group"
        group.mkdir()
        (self.pressure / "cpu").write_text("some avg10=40 avg60=4\n")
        (group / "cpu.pressure").write_text("some avg10=4 avg60=40\n")
        self.assertEqual(host_pressure.stalled(host_pressure.sample(proc=self.proc, groups=[group])), [])
        (group / "cpu.pressure").write_text("some avg10=20 avg60=40\n")
        reading = host_pressure.sample(proc=self.proc, groups=[group])
        self.assertEqual(host_pressure.stalled(reading), ["cpu"])
        self.assertEqual(host_pressure.hold_reason(reading, allow_psi=True),
                         "Waiting for CPU pressure to ease")

    def test_severe_cgroup_memory_uses_short_window_and_cannot_be_waived(self):
        for short, held, expected in ((5, (), True), (2.5, ["severe_memory"], True),
                                      (2.49, ["severe_memory"], False)):
            with self.subTest(short=short, held=held):
                reading = host_pressure.Sample(cgroup_memory=({"full": {"avg10": short, "avg60": 0}},))
                holds = host_pressure.stalled(reading, held)
                self.assertEqual(bool(host_pressure.hold_reason(reading, holds, allow_psi=True)), expected)

    def test_host_emergency_headroom_does_not_depend_on_psi_or_swap(self):
        reading = host_pressure.Sample(available_mib=511, swap_free_mib=8192)
        self.assertEqual(host_pressure.stalled(reading, cgroup_available=8192), ["headroom"])
        self.assertIsNotNone(host_pressure.hold_reason(reading, allow_psi=True))
        self.assertEqual(host_pressure.stalled(host_pressure.Sample(available_mib=512)), [])

    def test_disk_floor_is_independent_of_psi_and_cannot_be_waived(self):
        floor = host_pressure.DISK_FLOOR_MIB * host_pressure.MIB
        below = host_pressure.Sample(disk_free_bytes=floor - 1)
        self.assertEqual(host_pressure.disk_reason(below),
                         "Waiting for 4 GiB free disk space for VM working files")
        self.assertIsNone(host_pressure.disk_reason(host_pressure.Sample(disk_free_bytes=floor)))

    def test_stalls_need_both_windows_and_use_half_threshold_to_release(self):
        for kind, row, threshold in (("memory", "full", 2), ("memory", "some", 10),
                                     ("io", "full", 5), ("io", "some", 20)):
            with self.subTest(kind=kind, row=row):
                def reading(short, long):
                    return host_pressure.Sample(**{kind: {row: {"avg10": short, "avg60": long}}})

                self.assertEqual(host_pressure.stalled(reading(threshold, threshold / 2)), [])
                self.assertEqual(host_pressure.stalled(reading(threshold, threshold)), [kind])
                self.assertEqual(host_pressure.stalled(reading(threshold / 2, 0), [kind]), [kind])
                self.assertEqual(host_pressure.stalled(reading(0, threshold / 2), [kind]), [kind])
                self.assertEqual(host_pressure.stalled(reading(threshold / 3, threshold / 3),
                                                       [kind]), [])
