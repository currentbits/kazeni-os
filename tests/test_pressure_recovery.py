"""Pressure failures around the restored guest and its worker's cleanup."""
from contextlib import contextmanager
import errno
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, call, patch

from kazeni import coding, controller, hibernate, vm, worker


class PressureRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.task = self.repo / "state" / "repo" / ("a" * 24)
        self.work = self.task / "vm"
        self.work.mkdir(parents=True)

    def test_slow_first_frame_after_load_and_qemu_still_alive_after_sigkill(self):
        for error in (None, "Guest connection failed later"):
            with self.subTest(error=error):
                self.work.mkdir(exist_ok=True)
                now = time.time()
                data = dict(state="resuming", mode="coding", created_at=now - 60, expires_at=now + 60,
                            boot_files=["original"], sealed={hibernate.STREAM: "hash"},
                            suspended_at=now - 10, resume_safe=True)
                controller.record(self.task, data)
                (self.work / hibernate.STREAM).touch()
                desktop = self.task / "desktop.png"
                desktop.write_bytes(b"last known frame")
                guest = Mock(pid=42, vm_pid=42, level="filter")
                guest.poll.return_value = None
                slot = Mock()

                @contextmanager
                def connect(task, status, guest, deadline):
                    session = coding.Session(task, status, Mock(), Mock(), lambda: worker.check(task, deadline))
                    session.ping = Mock(return_value=False)
                    yield session

                def after_capture(_session):
                    self.assertIsNotNone(controller.read(self.task)["resumed_at"])
                    self.assertFalse(controller.read(self.task)["resume_safe"])
                    self.assertEqual(controller.read(self.task)["capture_error"], coding.CAPTURE_ERROR)
                    self.assertEqual(desktop.read_bytes(), b"last known frame")
                    self.assertEqual(_session.ping.call_count, 2)
                    if error:
                        raise RuntimeError(error)
                    _session.finished = True
                    (self.task / "report.patch").write_bytes(b"export")
                    controller.record(self.task, _session.data, state="exporting")

                def wait(timeout=None):
                    if timeout is not None:
                        raise subprocess.TimeoutExpired("qemu", timeout)
                    slot.close.assert_not_called()
                    self.assertTrue(self.work.exists())
                    waiting = controller.read(self.task)
                    self.assertIn("VM slot is still reserved", waiting["waiting"])
                    self.assertEqual(waiting["error"], error)
                    self.assertEqual(waiting["outcome"], "failed" if error else "success")
                    return -9

                def finish(task, data, outcome, cause):
                    if error and self.work.exists():
                        raise OSError(errno.ENOSPC, "status filesystem full")
                    controller.finish(task, data, outcome, cause)

                guest.wait.side_effect = wait
                with patch.object(worker.scheduler, "enqueue"), \
                        patch.object(worker.scheduler, "reserve", return_value=(slot, None)), \
                        patch.object(worker, "finish", side_effect=finish), \
                        patch.object(worker.signal, "signal"), patch.object(vm, "launch", return_value=guest), \
                        patch.object(hibernate, "identity"), patch.object(hibernate, "restore_files"), \
                        patch.object(hibernate, "boot_files", return_value=["original"]), \
                        patch.object(hibernate.sleep_image, "transfer"), \
                        patch.object(hibernate, "_command", side_effect=[{"status": "paused"}, {}]), \
                        patch.object(hibernate, "save_if_requested", side_effect=after_capture), \
                        patch.object(coding, "connect_guest", connect), \
                        patch.object(coding.select, "select", return_value=([], [], [])), \
                        patch.object(vm, "capture", side_effect=TimeoutError("screendump timed out")) as capture, \
                        patch("sys.stderr"):
                    result = worker.run(self.task, self.repo, "iso", False, 0)
                self.assertEqual(result["state"], "closed")
                self.assertEqual(result["error"], error)
                self.assertEqual(result["outcome"], "failed" if error else "success")
                self.assertEqual((self.task / "report.patch").exists(), error is None)
                self.assertEqual(desktop.read_bytes(), b"last known frame")
                self.assertFalse(self.work.exists())
                self.assertEqual(guest.wait.call_args_list, [call(timeout=4), call(timeout=30), call()])
                guest.terminate.assert_called_once()
                guest.kill.assert_called_once()
                slot.close.assert_called_once()
                self.assertEqual(capture.call_count, 1 if error else 2)

    def test_late_frame_stays_isolated_from_the_next_capture(self):
        published = self.work / "frame.png"
        published.write_bytes(b"previous")
        paths = []
        late_file = None

        def qmp(stream, command, *, filename, format):
            nonlocal late_file
            self.assertEqual((command, format), ("screendump", "png"))
            draft = self.work / filename
            paths.append(draft)
            if late_file is None:
                late_file = draft.open("wb")
                self.addCleanup(late_file.close)
                late_file.write(b"partial")
                late_file.flush()
                raise TimeoutError("late QMP response")
            late_file.write(b" trailing bytes")
            late_file.flush()
            draft.write_bytes(b"new")

        with patch.object(vm, "monitor") as monitor, patch.object(vm, "qmp_command", side_effect=qmp):
            with self.assertRaises(TimeoutError):
                vm.capture(self.work)
            self.assertEqual(published.read_bytes(), b"previous")
            self.assertEqual(vm.capture(self.work), b"new")
        self.assertEqual(monitor.call_count, 2)
        self.assertNotEqual(*paths)
        self.assertEqual(published.read_bytes(), b"new")
        self.assertEqual(list(self.work.iterdir()), [published])

    def test_periodic_capture_backs_off_and_clears_the_note(self):
        session = coding.Session(self.task, {}, Mock(), Mock(), Mock())
        desktop = self.task / "desktop.png"
        desktop.write_bytes(b"previous")
        with patch.object(coding.desktop_capture, "interval", return_value=0.2), \
                patch.object(coding.time, "monotonic", return_value=100) as clock, \
                patch.object(vm, "capture", side_effect=[TimeoutError(), b"next"]) as capture:
            session.capture()
            self.assertEqual(desktop.read_bytes(), b"previous")
            self.assertEqual(controller.read(self.task)["waiting"], coding.CAPTURE_ERROR)
            clock.return_value = 104
            session.capture_if_requested()
            capture.assert_called_once()
            clock.return_value = 105
            session.capture_if_requested()
        self.assertIsNone(controller.read(self.task)["capture_error"])
        self.assertIsNone(controller.read(self.task)["waiting"])
        self.assertEqual(desktop.read_bytes(), b"next")

    def test_slow_heartbeat_and_checkpoint_each_send_one_request(self):
        session = coding.Session(self.task, {}, Mock(), Mock(), Mock())
        for op in ("ping", "checkpoint"):
            with self.subTest(op=op):
                session.agent.reset_mock()
                session.agent.recv.side_effect = [b'{"ok":', b'true}\n']
                with patch.object(coding.time, "monotonic", side_effect=[0, 45, 80]), \
                        patch.object(coding.select, "select", return_value=([session.agent], [], [])):
                    self.assertEqual(session.send(op), {"ok": True})
                session.agent.sendall.assert_called_once_with(coding.encode({"op": op}))
