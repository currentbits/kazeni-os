"""Encrypted checkpoint contents and owner recovery without a running worker."""
import errno
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from kazeni import agent, controller, hibernate, sleep_image, worker


class SleepImageTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        base = Path(scratch.name)
        self.owner = controller.Controller(base, allow_input=True, state_dir=base / "state")
        self.task = self.owner.tasks / ("e" * 24)
        self.work = self.task / "vm"
        self.work.mkdir(mode=0o700, parents=True)
        self.path = self.work / sleep_image.CONTEXT
        self.key = base / "state/suspend-identity.txt"
        (self.task / "owner").touch()
        self.data = dict(id=self.task.name, state="suspended", mode="coding",
                         expires_at=time.time() + 180, boot_files=["original"], sealed={"memory.age": "hash"})
        controller.record(self.task, self.data)

    def test_turn_boundary_saves_context_but_never_api_key(self):
        info = dict(provider="openai", model="example", prompt="private task", step=3, events=[])
        runner = agent.Agent(self.owner, self.task.name, info, dict(key="secret-provider-token"))
        (self.work / "suspend.request").touch()
        self.assertTrue(runner.suspend_at_boundary(1))
        self.assertEqual(agent.snapshot(self.task)["state"], "suspended")
        self.assertEqual(self.key.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(b"private task", self.path.read_bytes())
        saved = sleep_image.context(self.task)
        self.assertEqual((saved["step"], saved["retries"]), (3, 1))
        self.assertEqual(saved["messages"], runner.messages)
        self.assertNotIn("secret-provider-token", json.dumps(saved))
        (self.task / "agent.lock").touch()
        with patch.object(agent, "_spawn") as spawn:
            agent.resume(self.task, self.owner.repo)
            agent.resume(self.task, self.owner.repo)
            spawn.assert_called_once()
            self.assertNotIn("key", spawn.call_args.args[-1])
            self.assertTrue(spawn.call_args.args[-1]["resuming"])
        self.assertFalse(self.path.exists())

    def test_missing_or_unsafe_key_never_replaced_on_read(self):
        sleep_image.convert(self.task, b'{}', self.path)
        self.key.chmod(0o644)
        with self.assertRaises(PermissionError):
            sleep_image.context(self.task)
        self.key.unlink()
        with self.assertRaises(FileNotFoundError):
            sleep_image.context(self.task)
        self.assertFalse(self.key.exists())

    def test_slow_stream_needs_progress_and_has_hard_deadline(self):
        proc = Mock()
        proc.poll.return_value = 0
        with patch.object(sleep_image.vm, "monitor"), patch.object(sleep_image.time, "sleep"), \
                patch.object(sleep_image.vm, "qmp_command") as query, \
                patch.object(sleep_image.time, "monotonic") as clock, \
                patch.object(sleep_image.os, "lseek") as offset:
            query.side_effect = [{"status": "active"}, {"status": "completed"}]
            clock.side_effect = [0, 100, 220]
            offset.side_effect = [1024, 2048]
            check = Mock()
            sleep_image._wait_for_transfer(self.work, check, Mock(), proc)
            self.assertEqual(check.call_count, 3)
            for times, positions in (([0, 180], [0]), ([0, 600], [4096])):
                clock.side_effect, offset.side_effect = times, positions
                with self.assertRaises(TimeoutError):
                    sleep_image._wait_for_transfer(self.work, check, Mock(), proc)

    def test_transient_monitor_timeout_never_restarts_or_extends_transfer(self):
        proc = Mock()
        proc.poll.return_value = 0
        with patch.object(sleep_image.vm, "monitor") as monitor, patch.object(sleep_image.time, "sleep"), \
                patch.object(sleep_image.vm, "qmp_command") as query, \
                patch.object(sleep_image.time, "monotonic") as clock, \
                patch.object(sleep_image.os, "lseek", return_value=123):
            query.side_effect = [TimeoutError(), {"status": "completed"}]
            clock.side_effect = [0, 5, 10]
            sleep_image._wait_for_transfer(self.work, Mock(), Mock(), proc)
            self.assertEqual(monitor.call_count, 2)
            self.assertEqual([call.args[1] for call in query.call_args_list], ["query-migrate"] * 2)
            query.side_effect = TimeoutError()
            clock.side_effect = [0, 5, 120, 185]
            with self.assertRaisesRegex(TimeoutError, "VM state transfer timed out"):
                sleep_image._wait_for_transfer(self.work, Mock(), Mock(), proc)
            proc.poll.return_value = 1
            clock.side_effect = [0, 5]
            with self.assertRaisesRegex(RuntimeError, "transfer failed"):
                sleep_image._wait_for_transfer(self.work, Mock(), Mock(), proc)

    def test_failed_authentication_leaves_no_plaintext(self):
        sleep_image.convert(self.task, b"private bytes", self.path)
        raw = self.path.read_bytes()
        self.path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        target = self.work / "source.tar"
        with self.assertRaises(OSError):
            sleep_image.convert(self.task, self.path, target, decrypt=True)
        self.assertFalse(target.exists())
        self.assertFalse((self.work / "source.tar.part").exists())

    def test_enospc_syncing_media_removes_partial_output(self):
        source = self.work / "source.tar"
        source.write_bytes(b"private")
        target = self.work / "source.tar.age"
        sleep_image.identity(self.task, create=True)
        with patch.object(sleep_image.os, "fsync", side_effect=OSError(errno.ENOSPC, "disk full")), \
                self.assertRaisesRegex(OSError, "disk full"):
            sleep_image.convert(self.task, source, target, check=lambda: None)
        self.assertEqual(source.read_bytes(), b"private")
        self.assertFalse(target.exists())
        self.assertFalse((self.work / "source.tar.age.part").exists())

    def test_supervisor_loss_preserves_only_completed_unexpired_snapshot(self):
        key = self.task.name
        self.assertEqual(self.owner.status(key)["state"], "suspended")
        scoped = controller.Controller(self.owner.repo, state_dir=self.task.parent.parent,
                                       task_id=key, coding=True)
        self.assertNotIn("sealed", scoped.status(key))
        self.assertNotIn("boot_files", scoped.status(key))
        self.assertEqual(self.owner.cancel(key)["outcome"], "cancelled")
        self.assertFalse(self.work.exists())

    def test_orphan_expires_without_resume(self):
        controller.record(self.task, self.data, expires_at=time.time() - 1)
        self.assertEqual(self.owner.status(self.task.name)["outcome"], "expired")
        self.assertFalse(self.work.exists())

    def test_interrupted_save_never_adopted(self):
        controller.record(self.task, self.data, state="suspending")
        self.assertEqual(self.owner.status(self.task.name)["outcome"], "failed")
        self.assertFalse(self.work.exists())

    def test_interrupted_import_removes_plaintext_and_preserves_original_lease(self):
        hibernate.begin_restore(self.task, self.data, "Restoring")
        for name in ("source.tar", "vars.fd.part", "monitor", "memory.age", "source.tar.age",
                     "vars.fd.age", sleep_image.CONTEXT):
            (self.work / name).write_bytes(b"fixture")
        status = self.owner.status(self.task.name)
        self.assertEqual(status["state"], "suspended")
        self.assertEqual(status["expires_at"], self.data["expires_at"])
        self.assertEqual(status["sealed"], self.data["sealed"])
        self.assertEqual({p.name for p in self.work.iterdir()},
                         {"memory.age", "source.tar.age", "vars.fd.age", sleep_image.CONTEXT})
        self.assertIn("retry", status["suspend_error"])
        self.assertEqual(self.owner.cancel(self.task.name)["outcome"], "cancelled")
        self.assertFalse(self.work.exists())

    def test_failed_import_can_be_decrypted_again(self):
        self.data["created_at"] = time.time()
        for name in ("source.tar", "vars.fd", "memory"):
            path = self.work / (name + ".age")
            sleep_image.convert(self.task, b"private", path)
            self.data["sealed"][path.name] = sleep_image.digest(path)
        hibernate.begin_restore(self.task, self.data, "Restoring")
        slot = Mock()
        with patch.object(worker.scheduler, "reserve", return_value=(slot, None)), \
                patch.object(worker.signal, "signal"), patch.object(hibernate, "boot_files", return_value=["original"]), \
                patch.object(worker.vm, "launch", side_effect=OSError("no capacity")), patch("sys.stderr"):
            worker.run(self.task, self.owner.repo, self.owner.image, False, 0)
        slot.close.assert_called_once()
        status = self.owner.status(self.task.name)
        self.assertEqual(status["state"], "suspended")
        self.assertFalse((self.work / "source.tar").exists())
        hibernate.restore_files(self.task, status, lambda: None)
        self.assertEqual((self.work / "source.tar").read_bytes(), b"private")

    def test_unknown_restore_phase_is_never_replayed(self):
        controller.record(self.task, self.data, state="resuming")
        self.assertEqual(self.owner.status(self.task.name)["outcome"], "failed")
        self.assertFalse(self.work.exists())

    def test_expiry_takes_priority_over_retry(self):
        self.data["expires_at"] = time.time() - 1
        hibernate.begin_restore(self.task, self.data, "Restoring")
        self.assertEqual(self.owner.status(self.task.name)["outcome"], "expired")
        self.assertFalse(self.work.exists())

    def test_wrong_iso_and_failed_spawn_leave_snapshot_available(self):
        sleep_image.identity(self.task, create=True)
        with patch.object(hibernate, "boot_files", return_value=["changed"]) as files, \
                patch.object(self.owner, "_spawn", side_effect=OSError("launch failed")) as spawn:
            with self.assertRaisesRegex(ValueError, "original ISO"):
                hibernate.request(self.owner, self.task.name, resume=True)
            spawn.assert_not_called()
            files.return_value = ["original"]
            with self.assertRaisesRegex(OSError, "launch failed"):
                hibernate.request(self.owner, self.task.name, resume=True)
            spawn.assert_called_once()
        self.assertEqual(self.owner.status(self.task.name)["state"], "suspended")
        self.assertTrue(self.work.exists())

    def test_pending_delegation_cannot_enter_suspension(self):
        (self.task / "agent.lock").touch()
        (self.task / "agent.json").write_text(json.dumps({"state": "approval"}))
        self.assertFalse(hibernate.supported(self.task, self.data))
