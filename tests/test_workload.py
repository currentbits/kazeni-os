"""Check worker limits without applying them to this process or other jobs."""
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from kazeni import workload


class WorkloadLimits(unittest.TestCase):
    def test_guest_and_model_scopes(self):
        parent = Path(f"user@{os.getuid()}.service/app.slice")
        for memory, cpus in ((3072, 2), (4096, 2), (3072, 3)):
            with self.subTest(memory=memory, cpus=cpus), patch.object(workload, "scope_parent", return_value=parent):
                cmd = workload.command(["bwrap", "--", "qemu"], memory, cpus)
                self.assertIn(f"CPUQuota={80 * cpus}%", cmd)
                self.assertIn(f"MemoryHigh={memory + 256}M", cmd)
                self.assertIn(f"MemoryMax={memory + 768}M", cmd)
                self.assertIn("MemorySwapMax=256M", cmd)
                self.assertIn("--scope", cmd)
                self.assertIn("--slice-inherit", cmd)
                self.assertEqual(cmd[-6:], ["/usr/bin/env", "-u", "XDG_RUNTIME_DIR", "bwrap", "--", "qemu"])
                self.assertEqual(workload.command(["qemu"], memory, cpus, window=True)[-2:], ["--", "qemu"])

    def test_keep_existing_limits_and_non_user_services_in_place(self):
        with patch.object(workload, "INSTALLED", Path("/etc/os-release")), patch.object(Path, "is_socket", return_value=True), \
                patch.object(Path, "exists", return_value=True), patch.object(workload, "RUN", Path("/bin/sh")):
            uid = os.getuid()
            for group, limit, value, expected in (
                (f"user@{uid}.service/app.slice/demo.scope", None, "", True),
                (f"user-{uid}.slice/session-3.scope", None, "", True),
                (f"user@{uid}.service/demo.scope", None, "", True),
                (f"user@{uid}.service/app.slice/app-editor.slice/demo.scope", None, "", True),
                ("system.slice/build.service", None, "", False),
                (f"user@{uid}.service/app.slice/demo.scope", "cpu.max", "50000 100000", False),
                (f"user@{uid}.service/app.slice/demo.scope", "memory.max", "16777216", False),
                (f"user@{uid}.service/app.slice/demo.scope", "memory.high", "65536", False),
            ):
                def read(path):
                    if path == Path("/proc/self/cgroup"):
                        return "0::/" + group
                    return value if path.name == limit else "max"
                with self.subTest(group=group, limit=limit), patch.object(Path, "read_text", read):
                    self.assertEqual(workload.scope_parent() is not None, expected)
                    cmd = workload.command(["qemu"], 3072, 2)
                    if expected:
                        self.assertIn("--slice=kazeniwork", cmd)
                        self.assertIn("MemoryMax=3840M", cmd)
                        self.assertEqual("--slice-inherit" in cmd, "/app.slice/" in group)
                    else:
                        self.assertEqual(cmd, ["qemu"])

    def test_affinity_and_oom_preference_change_only_in_child(self):
        before = os.sched_getaffinity(0)
        score = Path("/proc/self/oom_score_adj").read_text()
        child = subprocess.check_output([sys.executable, "-c",
            "import os; print(*sorted(os.sched_getaffinity(0)))"], preexec_fn=workload.background_child)
        expected = before - {min(before)} if len(before) >= 4 else before
        self.assertEqual(set(map(int, child.split())), expected)
        self.assertEqual(os.sched_getaffinity(0), before)
        self.assertEqual(Path("/proc/self/oom_score_adj").read_text(), score)
