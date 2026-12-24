"""Placement policies over real dispatch and fleet paths."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from kazeni import agent_dispatch, gpu, remote_fleet
if __package__:
    from . import test_agent_dispatch as agents, test_remote_fleet as fleets
else:
    import test_agent_dispatch as agents, test_remote_fleet as fleets


class Hardware(unittest.TestCase):
    def test_device_deduplication_unknown_memory_and_virtual_devices(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        drm, devices = root / "drm", root / "devices"
        devices.mkdir()
        for index, (card, driver, mib) in enumerate((
                ("card0", "amdgpu", 8192), ("card0", "amdgpu", 8192), ("card1", "i915", None),
                ("card2", "virtio_gpu", 16384), ("card3", "nouveau", 4096))):
            folder = root / card
            folder.mkdir(exist_ok=True)
            (root / driver).mkdir(exist_ok=True)
            if not (folder / "driver").exists():
                (folder / "driver").symlink_to(root / driver)
            if mib:
                (folder / "mem_info_vram_total").write_text(str(mib * 1024**2))
            node = drm / f"renderD{index}"
            node.mkdir(parents=True)
            (node / "device").symlink_to(folder)
            (devices / node.name).touch()
        self.assertEqual(gpu.inventory(drm, devices), dict(count=3, vram_mib=8192))
        (devices / "renderD0").unlink()
        (devices / "renderD1").unlink()
        (devices / "renderD4").unlink()
        self.assertEqual(gpu.inventory(drm, devices), dict(count=1, vram_mib=None))

    def test_untrusted_or_missing_gpu_is_ineligible(self):
        for info in (None, {}, "GPU", {"count": True}, {"count": 0, "vram_mib": 1024},
                     {"count": 1, "vram_mib": -1}, {"count": 1, "vram_mib": "1024"}):
            self.assertIsNone(gpu.parse(info))
            self.assertFalse(gpu.eligible(gpu.parse(info), "require", 0))
        for args in (("x", 0), ("require", True), ("require", -1), ("prefer", 1024), ("any", 2)):
            with self.assertRaises(ValueError):
                gpu.validate(*args)


class Placement(unittest.TestCase):
    setUp = fleets.RemoteFleet.setUp
    plan = fleets.RemoteFleet.plan
    assignments = fleets.RemoteFleet.assignments

    def transport(self, mission, name, request, **expected):
        result = self.workers.call(mission, name, request, **expected)
        if request["op"] == "agent_capacity" and name == "beta":
            result["gpu"] = dict(count=1, vram_mib=8192)
        return result

    def test_preference_falls_back_to_available_cpu_host(self):
        fleet = self.plan(count=3, gpu_policy="prefer")
        result = remote_fleet.step(self.mission, fleet["id"], call=self.transport)
        self.assertEqual(self.workers.submits(), ["beta", "alpha", "alpha"])
        self.assertEqual(result["gpu_policy"], "prefer")

    def test_requirement_persists_and_never_uses_unqualified_hosts(self):
        fleet = self.plan(count=2, gpu_policy="require", min_vram_mib=8192)
        result = remote_fleet.step(self.mission, fleet["id"], call=self.transport)
        self.assertEqual(self.workers.submits(), ["beta"])
        self.assertEqual(result["workers"][0]["reason"], "GPU requirement not met")
        self.assertEqual(result["assignments"][1]["state"], "waiting")
        self.workers.finish(result["assignments"][0]["dispatch"])
        remote_fleet.step(self.mission, fleet["id"], call=self.transport)
        self.assertEqual(self.workers.submits(), ["beta", "beta"])

    def test_single_agent_and_no_match(self):
        options = dict(commit=self.commit, prompt="Review", call=self.transport)
        with self.assertRaises(agent_dispatch.NoWorker):
            agent_dispatch.dispatch(self.mission, ["alpha", "beta"], gpu_policy="require",
                                    min_vram_mib=8193, **options)
        self.assertEqual(self.workers.submits(), [])
        record = agent_dispatch.dispatch(self.mission, ["alpha", "beta"], gpu_policy="prefer", **options)
        self.assertEqual(record["worker"], "beta")


class Recheck(unittest.TestCase):
    setUp = agents.Dispatch.setUp
    grant = agents.Dispatch.grant
    send = agents.Dispatch.send

    def test_worker_rechecks_requirement_at_submission(self):
        self.grant()
        with patch.object(gpu, "local", return_value=dict(count=1, vram_mib=8192)), \
                patch.object(gpu, "inventory", return_value=dict(count=0, vram_mib=None)):
            with self.assertRaises(agent_dispatch.NoWorker):
                self.send(gpu_policy="require", min_vram_mib=4096)
            self.assertFalse(self.sessions.launched)

    def test_reserved_dispatch_passes_minimum_and_rechecks_busy_card(self):
        self.grant()
        with patch.object(gpu, "_devices", return_value={Path("gpu"): 8192}):
            with gpu.reserve(self.worker._owner.tasks.parent, 8192):
                with self.assertRaises(agent_dispatch.NoWorker):
                    self.send(gpu_policy="reserve", min_vram_mib=4096)
                self.assertFalse(self.sessions.launched)
            record = self.send(gpu_policy="reserve", min_vram_mib=4096)
            self.assertEqual(self.sessions.launched[0]["gpu_min_mib"], 4096)
            self.assertEqual(record["gpu_policy"], "reserve")


class Reservations(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.devices = {Path("large"): 16384, Path("small"): 4096, Path("unknown"): None}
        self.enterContext(patch.object(gpu, "_devices", return_value=self.devices))

    def test_smallest_capable_card_and_unknown_memory(self):
        with gpu.reserve(self.base, 1) as first, gpu.reserve(self.base, 8192) as second:
            self.assertEqual((first[1], second[1]), (4096, 16384))
            self.assertEqual(gpu.free(self.base), dict(count=1, vram_mib=None))
            with self.assertRaises(ValueError), gpu.reserve(self.base, 1):
                self.fail("Unknown memory cannot satisfy a positive minimum")
            with gpu.reserve(self.base, 0) as last:
                self.assertIsNone(last[1])
                self.assertEqual(gpu.free(self.base)["count"], 0)
        self.assertEqual(gpu.free(self.base), gpu.inventory())

    def test_detached_worker_exclusivity_and_release_across_repositories(self):
        from kazeni.controller import Controller
        first = Controller(self.base, coding=True, state_dir=self.base)
        other = Controller(first.tasks, coding=True, state_dir=self.base)
        spawn = subprocess.Popen
        children = []

        def supervise(args, **options):
            self.assertEqual(int(args[-1]), options["pass_fds"][-1])
            self.assertEqual(len(options["pass_fds"]), 3)
            child = spawn([sys.executable, "-c", "import time; time.sleep(60)"], **options)
            children.append(child)
            self.addCleanup(child.wait, timeout=5)
            self.addCleanup(child.kill)
            return child

        with patch.object(Controller, "prepare", return_value="a" * 40), patch.object(subprocess, "Popen", supervise):
            data = first.submit(gpu_min_mib=8192)
            self.assertEqual(data["gpu_reservation"], dict(min_vram_mib=8192, vram_mib=16384))
            with self.assertRaisesRegex(ValueError, "No matching GPU"):
                other.submit(gpu_min_mib=8192)
            self.assertEqual(gpu.free(self.base)["vram_mib"], 4096)
            children[0].kill()
            children[0].wait(timeout=5)
            self.assertEqual(gpu.free(self.base)["vram_mib"], 16384)
            with patch.object(subprocess, "Popen", side_effect=OSError("cannot start")):
                with self.assertRaisesRegex(OSError, "cannot start"):
                    other.submit(gpu_min_mib=8192)
            self.assertEqual(gpu.free(self.base), gpu.inventory())
