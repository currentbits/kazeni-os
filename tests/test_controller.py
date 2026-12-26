"""Controller and supervisor checks without starting privileged builds or VMs."""
import base64
import io
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch, Mock

import guest_iso
from kazeni import controller, worker, vm

COMMIT = "a" * 40


def payload():
    return ("""diff --git a/KAZENI-REPORT.md b/KAZENI-REPORT.md
new file mode 100644
index 0000000..123abcd
--- /dev/null
+++ b/KAZENI-REPORT.md
@@ -0,0 +1,6 @@
+# Kazeni task report
+
+- Source commit: `%s`
+- Tracked files in snapshot: 2
+- Agent host: Linux (x86_64)
+- Agent identity: live (UID 1000)
""" % COMMIT).encode()


class Lifecycle(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.controller = controller.Controller(self.root, state_dir=self.root / "state")
        self.task = self.controller.tasks / ("f" * 24)
        self.task.mkdir()
        (self.task / "owner").touch()
        self.data = dict(id=self.task.name, commit=COMMIT, state="queued", mode="report",
                         created_at=time.time(), expires_at=time.time()+60)
        controller.record(self.task, self.data)

    def test_scope_and_permissions(self):
        readonly = controller.Controller(self.root, state_dir=self.root / "state", allow_run=False)
        with self.assertRaises(PermissionError):
            readonly.submit()
        with self.assertRaises(PermissionError):
            readonly.cancel(self.task.name)
        for value in ("../" + self.task.name, "x", "/tmp"):
            with self.assertRaises(ValueError):
                self.controller.status(value)
        other = controller.Controller(self.task, state_dir=self.root / "state")
        self.assertEqual(other.list_tasks(), [])
        with self.assertRaises(LookupError):
            other.screenshot(self.task.name)
        with self.assertRaises(ValueError):
            controller.Controller(self.root, lease=-1)

    def test_admission_is_bounded_and_reusable(self):
        locks = [controller.reserve(self.root) for _ in range(4)]
        for lock in locks:
            self.addCleanup(lock.close)
        with self.assertRaises(BlockingIOError):
            controller.reserve(self.root)
        locks[0].close()
        with controller.reserve(self.root) as replacement:
            self.assertEqual(replacement.name, locks[0].name)

    def test_success_exports_after_agent_completes(self):
        def launch(work, *_):
            patch_line = b"PATCH " + COMMIT.encode() + b" " + base64.b64encode(payload())
            (work / "serial").write_bytes(b"".join(
                b"[  30.0] kazeni-task[87]: KAZENI_TASK_" + event + b"\r\n"
                for event in (b"STARTED", patch_line, b"DONE")))
            guest = Mock(pid=123, vm_pid=123, level="filter")
            guest.poll.return_value = None
            return guest
        with patch.object(worker.scheduler, "reserve", return_value=(Mock(), None)), \
             patch.object(worker, "snapshot"), \
             patch.object(worker.storage, "maintain") as maintain, \
             patch.object(vm, "launch", side_effect=launch), patch.object(vm, "stop") as stop, \
             patch.object(vm, "capture", return_value=b"frame"):
            worker.run(self.task, self.root, "iso", False, 0)
            stop.assert_called_once()
            maintain.assert_called_once_with(self.task.parent.parent, 0)
        data = controller.read(self.task)
        self.assertEqual((data["state"], data["outcome"]), ("closed", "success"))
        self.assertEqual((self.task / "report.patch").read_bytes(), payload())
        self.assertEqual(self.controller.screenshot(self.task.name), b"frame")
        self.assertFalse((self.task / "vm").exists())

    def test_restart_recovers_only_abandoned_workspace(self):
        work = self.task / "vm"
        work.mkdir()
        (work / "source.tar").touch()
        (self.task / "report.patch").touch()
        with (self.task / "owner").open("rb") as lock:
            self.assertTrue(controller.acquire(lock))
            self.assertEqual(self.controller.status(self.task.name)["state"], "queued")
            self.assertTrue(work.exists())
        task = self.controller.status(self.task.name)
        self.assertEqual((task["outcome"], task["cleanup"]), ("failed", "complete"))
        self.assertFalse(work.exists())
        self.assertFalse((self.task / "report.patch").exists())

    def test_serial_partial_line_and_origin(self):
        log = io.BytesIO(b"noise KAZENI_TASK_STARTED\n[   1.2] kazeni-task[301]: KAZENI_TASK_DONE")
        self.assertEqual(list(worker.events(log)), [])
        pos = log.tell()
        log.seek(0, 2)
        log.write(b"\r\n")
        log.seek(pos)
        self.assertEqual(list(worker.events(log)), [b"DONE"])

    def test_verify_export(self):
        def message(value):
            return COMMIT.encode() + b" " + base64.b64encode(value)
        self.assertEqual(worker.report(message(payload()), COMMIT), payload())
        for forged in (payload().replace(b"live", b"root"), payload() + b"extra",
                       payload().replace(b"KAZENI-REPORT.md", b"../other"),
                       payload().replace(COMMIT.encode(), b"b"*40)):
            with self.assertRaises(ValueError):
                worker.report(message(forged), COMMIT)
        with self.assertRaises(ValueError):
            worker.report(message(payload()), "b"*40)

    def test_expired_before_admission(self):
        controller.record(self.task, self.data, expires_at=time.time()-1)
        with patch.object(vm, "launch") as launch:
            worker.run(self.task, self.root, "iso", False, 0)
            launch.assert_not_called()
        self.assertEqual(controller.read(self.task)["outcome"], "expired")

    def test_a_job_that_expires_in_the_queue_says_what_it_waited_for(self):
        controller.record(self.task, self.data, expires_at=time.time() + .5)
        reason = "Waiting for 17 GiB free disk space for VM working files"
        with patch.object(vm, "launch"), patch.object(worker.scheduler, "reserve", return_value=(None, reason)):
            worker.run(self.task, self.root, "iso", False, 0)
        task = controller.read(self.task)
        self.assertEqual(task["outcome"], "expired")
        self.assertIn(reason, task["error"])

    def test_cancel_during_boot_and_guest_failure(self):
        for cancel in (True, False):
            with self.subTest(cancel=cancel):
                controller.record(self.task, self.data, state="queued")
                guest = Mock(pid=123, vm_pid=123, level="filter", returncode=1)
                guest.poll.return_value = 1

                def launch(*args):
                    if cancel:
                        (self.task / "cancel").touch()
                    return guest
                with patch.object(worker.scheduler, "reserve", return_value=(Mock(), None)), \
                     patch.object(worker, "snapshot"), \
                     patch.object(vm, "launch", side_effect=launch), patch.object(vm, "stop") as stop:
                    worker.run(self.task, self.root, "iso", False, 0)
                    stop.assert_called_once_with(guest)
                task = controller.read(self.task)
                self.assertEqual(task["outcome"], "cancelled" if cancel else "failed")
                if not cancel:
                    self.assertIn("VM exited early", task["error"])
                self.assertEqual(task["state"], "closed")
                self.assertFalse((self.task / "vm").exists())

    def test_guest_has_no_host_share_or_network(self):
        template = self.root / "template.fd"
        template.write_bytes(b"vars")
        with patch.object(vm, "find_firmware", return_value=(template, template)), \
             patch.object(vm.confine, "launch") as start:
            vm.launch(self.task, guest_iso.write(self.root / "iso"), False)
        args = start.call_args.args[0]
        self.assertEqual(start.call_args.kwargs["readonly"], [template, (self.root / "iso").resolve()])
        self.assertIn("q35,accel=kvm", args)
        self.assertEqual(args[args.index("-nic")+1], "none")
        self.assertIn("if=none,id=task,format=raw,readonly=on,file=source.tar", args)
        self.assertNotIn("-virtfs", args)
        self.assertNotIn("-netdev", args)
        self.assertEqual((self.task / "vars.fd").read_bytes(), b"vars")
