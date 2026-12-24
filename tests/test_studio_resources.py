"""Local Fleet telemetry and process attribution."""
import os
from pathlib import Path
import tempfile
import unittest

from kazeni.studio_resources import CpuTicks, VmCounters, read_resources, running_vms


class ResourceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name)
        self.proc = self.project / "proc"
        self.proc.mkdir()
        self.tasks = self.project / "tasks"
        self.key = "b" * 24
        self.work = self.tasks / self.key / "vm"
        self.work.mkdir(parents=True)

    def write_process(self, pid, *, executable="qemu-system-x86_64", cwd=None, state=b"S"):
        process = self.proc / str(pid)
        process.mkdir()
        (process / "exe").symlink_to(Path("/usr/bin") / executable)
        (process / "cwd").symlink_to(cwd or self.work)
        fields = [b"0"] * 22
        fields[0], fields[11], fields[12], fields[19], fields[21] = state, b"40", b"60", b"100", b"25"
        (process / "stat").write_bytes(f"{pid} (qemu) thread) ".encode() + b" ".join(fields))

    def test_reads_host_metrics_independently(self):
        (self.proc / "stat").write_text("cpu  10 5 20 100 8 2 3 2 1 4\ncpu0 0 0 0 0\n")
        (self.proc / "meminfo").write_text("MemTotal: 1048576 kB\nMemFree: 1 kB\nMemAvailable: 524288 kB\n")
        sample = read_resources(self.project, self.tasks, {}, self.proc)
        self.assertEqual(sample.cpu, CpuTicks(42, 150))
        self.assertAlmostEqual(sample.cpu.percent_since(CpuTicks(22, 100)), 40)
        self.assertEqual(sample.memory.total, 1024**3)
        self.assertEqual(sample.memory.used_percent, 50)
        self.assertGreater(sample.disk.total, 0)
        self.assertGreaterEqual(sample.disk.available, 0)

        (self.proc / "stat").unlink()
        (self.proc / "meminfo").write_text("MemTotal: 1048576 kB\nMemAvailable: invalid kB\n")
        sample = read_resources(self.project / "gone", self.tasks, {}, self.proc)
        self.assertIsNone(sample.cpu)
        self.assertIsNone(sample.memory)
        self.assertIsNone(sample.disk)
        self.assertIsNone(CpuTicks(21, 100).percent_since(CpuTicks(22, 99)))

    def test_requires_running_task_and_matching_local_qemu(self):
        self.write_process(234)
        self.write_process(235, cwd=self.tasks / ("c" * 24) / "vm")
        self.write_process(236, executable="arbitrary")
        self.write_process(237, state=b"Z")
        for pid in (235, 236, 237, 238):
            with self.subTest(pid=pid):
                self.assertEqual(read_resources(None, self.tasks, {self.key: pid}, self.proc).vms, {})
        vm = read_resources(None, self.tasks, {self.key: 234}, self.proc).vms[self.key]
        self.assertEqual(vm.pid, 234)
        self.assertEqual(vm.started, 100)
        self.assertEqual(vm.cpu_seconds, 100 / os.sysconf("SC_CLK_TCK"))
        self.assertEqual(vm.rss, 25 * os.sysconf("SC_PAGE_SIZE"))
        self.assertEqual(running_vms([{"id": self.key, "state": "running", "vm_pid": 234},
                                      {"id": "../other", "state": "running", "vm_pid": 2},
                                      {"id": "c" * 24, "state": "suspended", "vm_pid": 235},
                                      {"id": "d" * 24, "state": "running", "vm_pid": True}]),
                         {self.key: 234})

    def test_vm_cpu_is_per_core_and_resets_on_pid_reuse(self):
        before = VmCounters(234, 100, 1, 200, 30)
        current = VmCounters(234, 100, 4, 300, 32)
        recycled = VmCounters(234, 101, 5, 400, 34)
        self.assertIsNone(before.cpu_percent_since(None))
        self.assertEqual(current.cpu_percent_since(before), 150)
        self.assertIsNone(recycled.cpu_percent_since(current))
