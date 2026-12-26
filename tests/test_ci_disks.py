"""Extra disks of a CI guest stay inside its work directory and within the host's free space."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import guest_iso
from kazeni import ci_disks, ci_guest, vm
from kazeni.ci_disks import Disk, GIB


class Disks(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.work = self.root / "task/vm"
        self.work.mkdir(parents=True)
        self.media = self.root / "a,b.tar"
        self.media.write_bytes(b"input")

    def test_writable_disks_are_sparse_private_and_new(self):
        disk = ci_disks.create(self.work, "scratch", 4 * GIB)
        info = disk.path.stat()
        self.assertEqual((info.st_size, info.st_blocks, info.st_mode & 0o777), (4 * GIB, 0, 0o600))
        with self.assertRaises(FileExistsError):
            ci_disks.create(self.work, "scratch", GIB)
        with patch.object(ci_disks.shutil, "disk_usage", return_value=Mock(free=17 * GIB)):
            again, = ci_disks.prepare(self.work.parent, {})
        self.assertEqual((again.name, again.path.stat().st_size, again.path.stat().st_blocks), ("scratch", 16 * GIB, 0))

    def test_only_linux_jobs_get_a_job_disk_and_caches_use_what_it_leaves(self):
        task = self.work.parent
        (task / "job.json").write_text('{"artifacts": []}')
        with patch("kazeni.ci_cache.record"), patch.object(ci_disks.shutil, "disk_usage") as usage:
            for platform, free, expected in (("windows-x64", 12, ["save"]), ("linux-x64", 28, ["scratch", "save"]),
                                             ("linux-x64", 27, ["scratch"])):
                usage.return_value = Mock(free=free * GIB)
                data = dict(platform=platform, cache=[dict(save="pending", trusted=True)])
                with self.subTest(platform=platform, free=free):
                    self.assertEqual([disk.name for disk in ci_disks.prepare(task, data)], expected)
                    self.assertEqual("message" in data["cache"][0], "save" not in expected)

    def test_caches_are_restored_before_services_start_and_saved_after_they_stop(self):
        task, calls = self.work.parent, Mock()
        (task / "job.json").write_text("{}")
        with patch.object(ci_guest.coding, "connect_guest"), patch.object(ci_guest.vm, "capture", return_value=b""), \
                patch("kazeni.ci_services.Services") as services, patch.object(ci_guest, "run_steps") as steps, \
                patch("kazeni.ci_cache_linux.restore") as restore, patch("kazeni.ci_cache_linux.save") as save:
            for name, mock in (("restore", restore), ("start", services.return_value.__enter__), ("steps", steps),
                               ("stop", services.return_value.__exit__), ("save", save)):
                mock.side_effect = lambda *_, name=name: calls(name)
            ci_guest.supervise(task, {}, Mock(), 0, 0)
        self.assertEqual([call.args[0] for call in calls.call_args_list], ["restore", "start", "steps", "stop", "save"])

    def test_container_images_need_space_before_they_are_copied(self):
        data = dict(platform="linux-x64", containers={"a": "sha256:b"})
        with patch.object(ci_disks.ci_containers, "staged_size", return_value=4 * GIB), \
                patch.object(ci_disks.ci_containers, "stage") as stage, \
                patch.object(ci_disks.shutil, "disk_usage", return_value=Mock(free=20.5 * GIB - 1)), \
                self.assertRaisesRegex(ValueError, "needs 21 GiB of free disk space"):
            ci_disks.prepare(self.work.parent, data)
        stage.assert_not_called()
        disks = self.work / "disks"
        self.assertEqual(ci_disks.outstanding(disks, 100), 16 * GIB + 100)
        (disks / "images.tar").write_bytes(bytes(60))
        self.assertEqual(ci_disks.outstanding(disks, 100), 16 * GIB + 40)

    def test_counts_what_a_guest_may_still_write_and_stops_before_the_host_is_full(self):
        self.assertEqual(ci_disks.outstanding(self.work / "disks"), 0)
        disk = ci_disks.create(self.work, "scratch", GIB)
        self.assertEqual(ci_disks.outstanding(self.work / "disks"), GIB)
        with disk.path.open("r+b") as stream:
            stream.write(b"x" * 1024 ** 2)
            stream.flush()
            os.fsync(stream.fileno())
        self.assertEqual(ci_disks.outstanding(self.work / "disks"), GIB - disk.path.stat().st_blocks * 512)

        session, checks = Mock(), Mock()
        session.check = checks
        ci_guest.watch_disk(session, self.work)
        with patch.object(ci_disks.shutil, "disk_usage", return_value=Mock(free=ci_disks.STOP)) as usage:
            session.check()
            usage.return_value.free -= 1
            with self.assertRaisesRegex(RuntimeError, "host disk is almost full"):
                session.check()
        self.assertEqual(checks.call_count, 2)

    def test_refuses_ambiguous_outside_and_oversized_disks(self):
        disk = Disk("input", self.media)
        ci_disks.check(self.work, [disk])
        for disks in ([disk, disk], [Disk("Input", self.media)], [Disk("a" * 13, self.media)],
                      [Disk("input", self.media, writable=True)]):
            with self.subTest(disks), self.assertRaises(ValueError):
                ci_disks.check(self.work, disks)
        scratch = ci_disks.create(self.work, "scratch", 4 * GIB)
        with patch.object(ci_disks.shutil, "disk_usage", return_value=Mock(free=4.5 * GIB - 1)):
            ci_disks.check(self.work, [disk])
            with self.assertRaisesRegex(ValueError, "free disk space"):
                ci_disks.check(self.work, [scratch])

    def test_launch_binds_inputs_read_only_and_raises_the_file_limit(self):
        firmware = self.root / "code.fd"
        firmware.write_bytes(b"vars")
        disks = [Disk("input", self.media), ci_disks.create(self.work, "scratch", 4 * GIB)]
        with patch.object(vm, "find_firmware", return_value=(firmware, firmware)), \
                patch.object(vm.confine, "launch") as start:
            vm.launch(self.work, guest_iso.write(self.root / "iso"), False, coding=True, disks=disks)
        args, options = start.call_args.args[0], start.call_args.kwargs
        drive = next(arg for arg in args if arg.startswith("if=none,id=ci-input,"))
        self.assertIn("readonly=on", drive)
        self.assertIn("a,,b.tar", drive)
        self.assertIn("virtio-blk-pci,drive=ci-scratch,serial=kazeni-scratch", args)
        self.assertIn(self.media, options["readonly"])
        self.assertNotIn(disks[1].path, options["readonly"])
        self.assertEqual(options["file_limit"], 4 * GIB)


if __name__ == "__main__":
    unittest.main()
