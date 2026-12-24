"""Owner-only memory snapshots, lease checks and private state cleanup."""
import errno
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

from kazeni import coding, controller, hibernate, vm, worker


class HibernateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.owner = controller.Controller(base, allow_input=True, state_dir=base / "state")
        self.task = self.owner.tasks / ("e" * 24)
        self.work = self.task / "vm"
        self.work.mkdir(parents=True, mode=0o700)
        self.data = dict(id=self.task.name, mode="coding", state="running", vm_pid=42)
        lock = (self.task / "owner").open("xb")
        self.addCleanup(lock.close)
        self.assertTrue(controller.acquire(lock))
        controller.record(self.task, self.data)
        self.session = coding.Session(self.task, self.data, Mock(), Mock(), Mock())
        self.session.ping = Mock(return_value=False)
        self.session.checkpoint = Mock()
        self.memory = self.work / hibernate.STREAM
        disk = patch.object(hibernate.shutil, "disk_usage", return_value=SimpleNamespace(free=6 * 2**30))
        self.space = disk.start()
        self.addCleanup(disk.stop)

    def test_owner_only_and_pending_state_rechecked(self):
        child = controller.Controller(self.owner.repo, state_dir=self.task.parent.parent,
                                      coding=True, allow_input=True, task_id=self.task.name)
        with self.assertRaises(PermissionError):
            hibernate.request(child, self.task.name, resume=False)
        for op in ("suspend", "resume", "hibernate"):
            with self.assertRaises(ValueError):
                coding.action(child, self.task.name, op)
        for key in ("fleet_id", "operator", "pending_package", "delegated_from", "paused"):
            self.assertFalse(hibernate.supported(self.task, dict(self.data, **{key: True})))
        hibernate.request(self.owner, self.task.name, resume=False)
        (self.task / "agent.lock").touch()
        with patch.object(vm, "monitor") as monitor:
            hibernate.save_if_requested(self.session)
            monitor.assert_not_called()
        self.assertEqual(self.data["state"], "running")
        self.assertTrue(self.data["suspend_error"])

    def test_replacing_boot_media_changes_resume_identity(self):
        image = self.work / "guest.iso"
        code = self.work / "firmware.fd"
        qemu = self.work / "emulator"
        for path in (image, code, qemu):
            path.write_bytes(b"fixture")
        with patch.object(vm, "find_firmware", return_value=(code, None)), \
                patch.object(hibernate.shutil, "which", return_value=str(qemu)):
            for path in (image, code, qemu):
                before = hibernate.identity(image)
                replacement = self.work / "replacement"
                replacement.write_bytes(b"changed")
                replacement.replace(path)
                self.assertNotEqual(before, hibernate.identity(image))

    def test_refuses_low_space_and_duplicate_request(self):
        with self.assertRaises(ValueError):
            hibernate.request(self.owner, self.task.name, resume=True)
        self.space.return_value.free = 1024
        with self.assertRaises(ValueError):
            hibernate.request(self.owner, self.task.name, resume=False)
        self.space.return_value.free = 6 * 2**30
        hibernate.request(self.owner, self.task.name, resume=False)
        with self.assertRaises(FileExistsError):
            hibernate.request(self.owner, self.task.name, resume=False)

    def test_failed_migration_can_continue_original_guest(self):
        hibernate.request(self.owner, self.task.name, resume=False)
        self.memory.write_bytes(b"partial")
        with patch.object(hibernate.sleep_image, "transfer", side_effect=RuntimeError("migration failed")), \
                patch.object(hibernate, "_command", side_effect=[{}, {"status": "failed"}, {}]) as command:
            hibernate.save_if_requested(self.session)
        self.assertEqual(command.call_args.args[1], "cont")
        self.assertFalse(self.memory.exists())
        self.assertEqual(self.data["state"], "running")
        self.assertIn("Could not suspend", self.data["suspend_error"])

    def test_suspend_preflight_accounts_for_configured_guest_ram(self):
        with patch.object(vm, "MEMORY_GIB", 6), self.assertRaisesRegex(ValueError, "8.00 GiB"):
            hibernate.request(self.owner, self.task.name, resume=False)
        self.assertFalse((self.work / "suspend.request").exists())

    def test_filling_disk_cancels_migration_before_continuing_guest(self):
        hibernate.request(self.owner, self.task.name, resume=False)

        def transfer(work, check, incoming):
            check()
            self.memory.write_bytes(b"partial")
            self.space.return_value.free = hibernate.DISK_MARGIN - 1
            check()

        with patch.object(hibernate.sleep_image, "transfer", side_effect=transfer), \
                patch.object(hibernate.time, "sleep"), \
                patch.object(hibernate, "_command", side_effect=[
                    TimeoutError(), {}, {"status": "active"}, {}, {"status": "cancelled"}, {},
                ]) as qmp:
            hibernate.save_if_requested(self.session)
        self.assertEqual([call.args[1] for call in qmp.call_args_list],
                         ["stop", "stop", "query-migrate", "migrate_cancel", "query-migrate", "cont"])
        self.assertFalse(self.memory.exists())
        self.assertEqual(self.data["state"], "running")
        self.assertIn("free", self.data["suspend_error"])

    def test_enospc_sealing_media_after_completed_stream_preserves_live_guest(self):
        hibernate.request(self.owner, self.task.name, resume=False)
        for name in hibernate.MEDIA:
            (self.work / name).write_bytes(b"original")
        self.memory.write_bytes(b"completed memory")

        def convert(task, source, target, *, check):
            if source.name == "vars.fd":
                raise OSError(errno.ENOSPC, "No space left on device")
            target.write_bytes(b"sealed")

        with patch.object(hibernate.sleep_image, "transfer"), \
                patch.object(hibernate.sleep_image, "convert", side_effect=convert), \
                patch.object(hibernate, "_command", side_effect=[{}, {"status": "completed"}, {}]) as qmp:
            hibernate.save_if_requested(self.session)
        self.assertEqual([call.args[1] for call in qmp.call_args_list], ["stop", "query-migrate", "cont"])
        self.assertFalse(self.memory.exists())
        self.assertFalse(list(self.work.glob("*.age")))
        for name in hibernate.MEDIA:
            self.assertEqual((self.work / name).read_bytes(), b"original")
        self.assertEqual(self.data["state"], "running")
        self.assertIn("No space left", self.data["suspend_error"])

    def test_restore_preflight_includes_decrypted_media_headroom(self):
        for name in hibernate.MEDIA:
            (self.work / (name + ".age")).write_bytes(b"sealed")
        self.space.return_value.free = hibernate.RESTORE_MARGIN + len(b"sealed")
        with patch.object(hibernate.sleep_image, "convert") as convert, \
                self.assertRaisesRegex(OSError, "Restore needs"):
            hibernate.restore_files(self.task, {"sealed": {}}, self.session.check)
        convert.assert_not_called()
        self.assertFalse((self.work / "source.tar").exists())

    def prepare_stream(self):
        hibernate.request(self.owner, self.task.name, resume=False)
        for name in ("source.tar", "vars.fd", hibernate.STREAM):
            (self.work / name).write_bytes(b"private")
        with patch.object(hibernate.sleep_image, "transfer"), patch.object(hibernate, "_command"), \
                self.assertRaises(hibernate.Suspended):
            hibernate.save_if_requested(self.session)
        self.assertEqual(self.memory.stat().st_mode & 0o777, 0o600)
        self.session.checkpoint.assert_called_once()

    def test_expiry_and_cancel_remove_memory_without_resuming(self):
        self.prepare_stream()
        (self.work / "resume.request").touch()
        with self.assertRaises(worker.Stopped):
            hibernate.park(self.task, self.data, lambda: worker.check(self.task, 0))
        self.assertEqual(self.data["state"], "suspended")
        self.assertFalse((self.work / "resume.request").exists())
        self.assertIsNone(self.data["vm_pid"])
        self.owner.cancel(self.task.name)
        with self.assertRaisesRegex(worker.Stopped, "cancelled"):
            worker.check(self.task, 0)
        controller.finish(self.task, self.data, "cancelled")
        self.assertFalse(self.work.exists())

    def test_snapshot_replacement_rejected(self):
        self.prepare_stream()
        def tamper():
            if self.memory.exists():
                self.memory.unlink()
                self.memory.symlink_to("source.tar")
                hibernate.request(self.owner, self.task.name, resume=True)
        with patch.object(hibernate.time, "sleep"), self.assertRaisesRegex(ValueError, "files changed"):
            hibernate.park(self.task, self.data, lambda: None if self.memory.is_symlink() else tamper())

    def test_resume_consumes_stream_only_after_heartbeat(self):
        self.prepare_stream()
        self.data["suspended_at"] = 100
        self.session.ping.side_effect = lambda: self.assertTrue(self.memory.exists())
        with patch.object(hibernate.sleep_image, "transfer"), \
                patch.object(hibernate, "_command", side_effect=[{"status": "paused"}, {}]), \
                patch.object(hibernate.time, "time", return_value=125):
            hibernate.load(self.session)
        self.assertEqual(self.data["suspended_seconds"], 25)
        self.assertFalse(self.memory.exists())

    def test_slow_query_and_cont_can_finish_without_resending_cont(self):
        self.prepare_stream()
        self.data["suspended_at"] = 100
        self.session.ping.reset_mock()
        statuses = iter([None, "paused", "running"])

        def qmp(work, command, **options):
            if command == "cont":
                self.assertFalse(controller.read(self.task)["resume_safe"])
                raise TimeoutError("late cont reply")
            status = next(statuses)
            if status is None:
                raise TimeoutError("slow status query")
            return {"status": status}

        with patch.object(hibernate.sleep_image, "transfer"), patch.object(hibernate.time, "sleep"), \
                patch.object(hibernate, "_command", side_effect=qmp) as qmp_mock:
            hibernate.load(self.session)
        self.assertEqual([call.args[1] for call in qmp_mock.call_args_list],
                         ["query-status", "query-status", "cont", "query-status"])
        self.session.ping.assert_called_once()
        self.assertFalse(self.memory.exists())

    def test_cancelled_retry_never_sends_cont(self):
        self.data.update(sealed={"memory.age": "hash"})
        hibernate.begin_restore(self.task, self.data, "Restoring")

        def timeout(*args, **kwargs):
            (self.task / "cancel").touch()
            raise TimeoutError("slow query")

        self.session.check.side_effect = lambda: worker.check(self.task, float("inf"))
        with patch.object(hibernate.sleep_image, "transfer"), patch.object(hibernate.time, "sleep"), \
                patch.object(hibernate, "_command", side_effect=timeout) as qmp, \
                self.assertRaisesRegex(worker.Stopped, "cancelled"):
            hibernate.load(self.session)
        qmp.assert_called_once_with(self.work, "query-status", check=self.session.check)
        self.session.ping.assert_not_called()
        self.assertTrue(hibernate.retryable(controller.read(self.task)))

    def test_uncertain_cont_never_replays_guest_or_model(self):
        self.data.update(sealed={"memory.age": "hash"})
        hibernate.begin_restore(self.task, self.data, "Restoring")

        def qmp(work, command, **options):
            if command == "query-status":
                self.assertTrue(hibernate.retryable(controller.read(self.task)))
                return {"status": "paused"}
            self.assertEqual(command, "cont")
            self.assertFalse(hibernate.retryable(controller.read(self.task)))
            raise ConnectionError("lost reply")

        with patch.object(hibernate.sleep_image, "transfer"), patch.object(hibernate, "_command", qmp), \
                patch("kazeni.agent.resume") as agent, self.assertRaises(ConnectionError):
            self.session.serve(Mock(), resume_repo=self.owner.repo)
        agent.assert_not_called()
        self.session.ping.assert_not_called()

    def test_unexpected_guest_execution_disables_retry(self):
        self.data.update(sealed={"memory.age": "hash"})
        hibernate.begin_restore(self.task, self.data, "Restoring")
        with patch.object(hibernate.sleep_image, "transfer"), \
                patch.object(hibernate, "_command", return_value={"status": "running"}) as command, \
                self.assertRaisesRegex(RuntimeError, "Unexpected VM state"):
            hibernate.load(self.session)
        command.assert_called_once_with(self.work, "query-status", check=self.session.check)
        self.assertFalse(hibernate.retryable(controller.read(self.task)))

    def test_a_desktop_that_reports_a_failed_start_is_not_waited_for(self):
        (self.work / "serial").write_text("kazeni-check: KAZENI_DESKTOP_FAILED\n")
        with patch.object(coding.select, "select", return_value=([], [], [])) as select, \
                self.assertRaisesRegex(coding.StartupTimeout, "desktop did not start"):
            self.session.handshake()
        select.assert_not_called()

    def test_the_reason_of_a_guest_that_cannot_start_is_shown(self):
        self.session.agent.recv.side_effect = [b'{"error":"The job disk was not mounted\\u001b"}\n']
        with patch.object(coding.select, "select", return_value=([1], [], [])), \
                self.assertRaisesRegex(RuntimeError, "could not start: The job disk was not mounted$"):
            self.session.handshake()

    def test_slow_boot_extends_once_only_for_recent_console_output(self):
        serial = self.work / "serial"
        self.data["commit"] = "test"
        self.session.agent.recv.side_effect = [b'{"ready":true,', b'"commit":"test"}\n']
        with patch.object(coding.select, "select", return_value=([1], [], [])):
            with patch.object(coding.time, "monotonic", side_effect=[0, 301]), \
                    self.assertRaises(coding.StartupTimeout):
                self.session.handshake()
            serial.write_text("Booting")
            with patch.object(coding.time, "monotonic", side_effect=[0, 299, 301]):
                self.session.handshake()
            with patch.object(coding.time, "monotonic", side_effect=[0, 301, 601]), \
                    patch.object(coding.select, "select", return_value=([], [], [])), \
                    self.assertRaises(coding.StartupTimeout):
                self.session.handshake()
