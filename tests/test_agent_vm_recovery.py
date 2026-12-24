"""Automatic reboot is limited to the original, unmodified managed session."""
import fcntl
import hashlib
import json
import subprocess
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from kazeni import coding, controller, fleet, worker


class AgentVMRecoveryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.task = self.root / "project" / "task"
        self.task.mkdir(parents=True)
        now = time.time()
        self.data = dict(id="task", mode="coding", commit="a" * 40, state="queued",
                         created_at=now, expires_at=now + 120, automatic_recovery=True)
        controller.record(self.task, self.data)
        self.lock = (self.task / "agent.lock").open("xb")
        self.addCleanup(self.lock.close)
        fcntl.flock(self.lock, fcntl.LOCK_EX)
        (self.task / "agent.json").write_text(json.dumps(dict(state="thinking", step=1, limit=3,
                                                            automatic_recovery=True)))

    def simulate(self, *, changed=False, crash_again=False):
        first, second = Mock(pid=100, vm_pid=100, level="filter"), Mock(pid=101, vm_pid=101, level="filter")
        first.poll.return_value = -9
        second.poll.return_value = -9 if crash_again else None
        slot = Mock()

        def run_guest(task, data, guest, deadline, hold):
            self.assertEqual((task / "vm" / "source.tar").read_bytes(), b"snapshot")
            self.assertEqual(data["expires_at"], self.data["expires_at"])
            if guest is first:
                (task / "vm" / "vars.fd").write_bytes(b"old")
                (task / "vm" / "control").touch()
                (task / "desktop.png").write_bytes(b"old")
                controller.record(task, data, state="running", recovery_blocked=changed)
                raise ConnectionError("guest channel closed")
            self.assertEqual(data["recovery_attempt"], 1)
            self.assertFalse((task / "vm" / "vars.fd").exists())
            self.assertFalse((task / "vm" / "control").exists())
            self.assertFalse((task / "desktop.png").exists())
            self.assertEqual((task / "restore.patch").read_bytes(), b"reviewed patch")
            if crash_again:
                controller.record(task, data, state="running")
                raise RuntimeError("replacement exited")

        (self.task / "restore.patch").write_bytes(b"reviewed patch")
        with (patch.object(worker.scheduler, "reserve", return_value=(slot, None)),
              patch.object(worker, "snapshot", side_effect=lambda r, c, w, d:
                           (w / "source.tar").write_bytes(b"snapshot")),
              patch.object(worker.hibernate, "identity", return_value="original"),
              patch.object(worker.vm, "launch", side_effect=[first, second]) as launch,
              patch.object(worker.vm, "stop"),
              patch.object(worker.signal, "signal"),
              patch.object(coding, "supervise", side_effect=run_guest)):
            worker.run(self.task, self.root, "iso", False, 0)
        return controller.read(self.task), launch.call_count

    def test_existing_worker_restarts_guest_once(self):
        status, boots = self.simulate()
        self.assertEqual((status["outcome"], boots), ("success", 2))

    def test_no_recovery_after_guest_action(self):
        status, boots = self.simulate(changed=True)
        self.assertEqual((status["outcome"], boots), ("failed", 1))

    def test_both_records_must_opt_in_and_session_must_be_standalone(self):
        guest = Mock()
        guest.poll.return_value = -9
        deadline = time.monotonic() + 1
        data = dict(self.data, state="running")
        for change in (dict(automatic_recovery=False), dict(automatic_recovery="false"),
                       dict(fleet_id="team"), dict(delegated_from="parent"), dict(sealed=True)):
            with self.subTest(change=change):
                self.assertFalse(worker.can_recover(self.task, data | change, guest, deadline))
        (self.task / "agent.json").write_text(json.dumps(dict(state="thinking", step=1, limit=3)))
        self.assertFalse(worker.can_recover(self.task, data, guest, deadline))

    def test_command_blocks_recovery_before_guest_receives_it(self):
        data = dict(self.data, state="running")
        session = coding.Session(self.task, data, Mock(), Mock(), Mock())
        session.ping = Mock(return_value=False)
        session.send = Mock(side_effect=ConnectionError("transport lost"))
        with self.assertRaises(ConnectionError):
            session.handle(dict(op="exec", command="true"))
        self.assertTrue(controller.read(self.task)["recovery_blocked"])

    def test_disconnect_alone_or_prior_interaction_cannot_restart_a_guest(self):
        guest = Mock()
        deadline = time.monotonic() + 10
        data = dict(self.data, state="running")
        guest.poll.return_value = None
        guest.wait.side_effect = subprocess.TimeoutExpired("qemu", 2)
        self.assertFalse(worker.can_recover(self.task, data, guest, deadline))
        guest.wait.assert_called_once_with(timeout=2)
        guest.poll.return_value = -9
        self.assertTrue(worker.can_recover(self.task, data, guest, deadline))
        for change in (dict(operator="owner"), dict(paused=True), dict(pending_package="tree")):
            with self.subTest(change=change):
                self.assertFalse(worker.can_recover(self.task, data | change, guest, deadline))
        for name in ("recovery.block", "vm/suspend.request"):
            with self.subTest(marker=name):
                marker = self.task / name
                marker.parent.mkdir(exist_ok=True)
                marker.touch()
                self.assertFalse(worker.can_recover(self.task, data, guest, deadline))
                marker.unlink()

    def test_guest_channel_can_close_just_before_process_exit(self):
        data = dict(self.data, state="running")
        for stopped in (False, True):
            with self.subTest(stopped=stopped):
                guest = Mock()
                guest.poll.side_effect = [None, 0]
                if stopped:
                    guest.wait.side_effect = lambda **_: (self.task / "agent.stop").touch()
                self.assertEqual(worker.can_recover(self.task, data, guest, time.monotonic() + 10), not stopped)
                guest.wait.assert_called_once_with(timeout=2)

    def test_no_recovery_after_second_crash(self):
        status, boots = self.simulate(crash_again=True)
        self.assertEqual((status["outcome"], boots), ("failed", 2))

    def test_no_recovery_without_live_agent_or_after_stop(self):
        guest = Mock()
        guest.poll.return_value = -9
        data = dict(self.data, state="running")
        deadline = time.monotonic() + 1
        self.assertTrue(worker.can_recover(self.task, data, guest, deadline))
        marker = self.task / "agent.stop"
        marker.touch()
        self.assertFalse(worker.can_recover(self.task, data, guest, deadline))
        marker.unlink()
        self.lock.close()
        self.assertFalse(worker.can_recover(self.task, data, guest, deadline))

    def test_replacement_only_applies_the_original_reviewed_patch(self):
        work = self.task / "vm"
        work.mkdir()
        restore = self.task / "restore.patch"
        restore.write_bytes(b"changed")
        data = dict(self.data, state="provisioning", recovery_attempt=1, restored_from="source",
                    reviewed_patch_sha256=hashlib.sha256(b"reviewed").hexdigest())
        session = coding.Session(self.task, data, Mock(), Mock(), Mock())
        with (patch.object(session, "handshake"),
              patch.object(fleet, "apply_patch") as apply,
              patch.object(worker.vm, "capture", return_value=b"frame"),
              patch.object(session, "ping", side_effect=RuntimeError("end test"))):
            with self.assertRaisesRegex(ValueError, "reviewed patch changed"):
                session.serve(Mock())
            apply.assert_not_called()
            restore.write_bytes(b"reviewed")
            with self.assertRaisesRegex(RuntimeError, "end test"):
                session.serve(Mock())
            apply.assert_called_once_with(b"reviewed", session.send, session.check)
