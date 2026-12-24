"""Exercise the native viewer over the pinned loopback worker transport."""
import base64
import os
from pathlib import Path
import struct
import subprocess
import tempfile
from threading import Event, Thread
import time
import unittest
from unittest.mock import Mock, patch

from kazeni import coding, controller, desktop_capture, peers, remote
from kazeni.mission import Mission

try:
    from PySide6.QtCore import QBuffer, QIODevice, QPoint, Qt
    from PySide6.QtGui import QImage
    from PySide6.QtTest import QTest
    from kazeni.mission_ui import application
    from kazeni.peer_desktop import PeerDesktopConnection, PeerDesktopDialog, decode_frame
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    PeerDesktopDialog = None


@unittest.skipIf(PeerDesktopDialog is None, "Install PySide6 to run the desktop viewer tests")
class PeerDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.worker = self.mission(work / "worker")
        self.client = self.mission(work / "client")
        self.client_cert, self.client_pin = peers.identity(self.client)
        worker_cert, self.worker_pin = peers.identity(self.worker)
        listener = self.listener = self.enterContext(peers.server(self.worker, port=0, loopback=True))
        thread = Thread(target=listener.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(listener.shutdown)
        self.address = "127.0.0.1", listener.server_address[1], True
        peers.register(self.client, "worker", worker_cert, self.worker_pin,
                       address=self.address[0], port=self.address[1], loopback=True)

        self.task = "a" * 24
        self.path = self.worker._owner.tasks / self.task
        self.path.mkdir()
        lock = self.enterContext((self.path / "owner").open("ab"))
        self.assertTrue(controller.acquire(lock))
        self.data = {"id": self.task, "mode": "coding", "state": "running", "created_at": time.time()}
        controller.record(self.path, self.data)
        self.session = coding.Session(self.path, self.data, Mock(), Mock(), Mock())
        self.session.send = Mock(return_value={"ok": True, "paused": False})
        self.exchange = self.enterContext(patch.object(coding, "_exchange", side_effect=self.operator))
        self.deliver = self.enterContext(patch.object(coding.inputs, "deliver"))
        self.enterContext(patch.object(self.worker, "resources", return_value={}))
        image = QImage(320, 100, QImage.Format_RGB32)
        image.fill(Qt.red)
        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        self.assertTrue(image.save(buffer, "PNG"))
        self.png = bytes(buffer.data())
        controller.atomic(self.path / "desktop.png", self.png)
        self.read_frame = desktop_capture.read_frame
        self.capture = self.enterContext(patch.object(desktop_capture, "read_frame",
                                                     side_effect=self.fresh_capture))

    def fresh_capture(self, task, previous):
        os.utime(task / "desktop.png")
        return self.read_frame(task, previous)

    def drain_jobs(self):
        from PySide6.QtCore import QThreadPool

        self.assertTrue(QThreadPool.globalInstance().waitForDone(3000))

    @staticmethod
    def mission(path):
        repo = path / "repo"
        repo.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", repo], check=True)
        subprocess.run(["git", "-C", repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "commit", "-qm", "snapshot", "--allow-empty"], check=True)
        return Mission(repo, state_dir=path / "state")

    def operator(self, owner, task, op, operator, **params):
        self.assertIs(owner, self.worker._owner)
        self.assertEqual(task, self.task)
        return self.session.handle(dict(op=op, operator=operator, owner_input=True, **params))

    def allow(self, *scopes):
        peers.register(self.worker, "controller", self.client_cert, self.client_pin, scopes=scopes)

    def open(self, **expected):
        dialog = PeerDesktopDialog(None, self.client, "worker", self.task, **expected)
        self.addCleanup(self.drain_jobs)
        self.addCleanup(dialog.close)
        dialog.show()
        return dialog

    def settle(self, condition):
        # QTest.qWait holds the GIL for most of each wait on PySide6. Both
        # ends of this loopback connection need to run Python between frames.
        deadline = time.monotonic() + 3.2
        while time.monotonic() < deadline:
            self.app.processEvents()
            if condition():
                return
            time.sleep(.01)
        self.fail("The viewer did not reach the expected state")

    def test_control_is_explicit_scoped_and_released_after_close(self):
        self.allow("view", "control")
        dialog = self.open(expected_fingerprint=self.worker_pin, expected_address=self.address)
        self.settle(lambda: dialog.control_button.isEnabled() and not dialog.screen.frame.isNull())
        QTest.mouseClick(dialog.screen, Qt.LeftButton, pos=dialog.screen.rect().center())
        self.exchange.assert_not_called()
        dialog.control_button.click()
        self.settle(lambda: dialog.screen.interactive)
        self.assertEqual(self.data["operator"], f"peer:{self.client_pin}/{dialog.connection.device}")

        rival = self.open()
        self.settle(lambda: rival.control_owner == "busy")
        self.assertFalse(rival.control_button.isEnabled())
        rival.close()
        self.assertIsNotNone(self.data["operator"])

        dialog.text.setText("K")
        dialog.type_text()
        self.assertIn("US keyboard", dialog.notice.text())
        self.deliver.assert_not_called()

        box = dialog.screen.bounds()
        self.assertGreater(box.top(), 0)
        QTest.mouseClick(dialog.screen, Qt.LeftButton, pos=QPoint(box.x() + 1, box.y() - 1))
        self.deliver.assert_not_called()
        position = QPoint(box.x() + box.width() // 3, box.y() + box.height() // 2)
        QTest.mouseClick(dialog.screen, Qt.LeftButton, pos=position)
        self.settle(lambda: self.deliver.call_count == 1 and dialog.screen.interactive)
        self.assertEqual(self.deliver.call_args.args[1],
                         {"op": "click", "x": (position.x() - box.x()) * 320 // box.width(),
                          "y": (position.y() - box.y()) * 100 // box.height()})
        dialog.text.setText("hello")
        dialog.type_text()
        self.settle(lambda: self.deliver.call_count == 2 and dialog.screen.interactive)
        self.assertEqual(self.deliver.call_args.args[1], {"op": "type", "text": "hello"})
        dialog.send_input("key", key="ctrl+c")
        self.settle(lambda: self.deliver.call_count == 3 and dialog.screen.interactive)
        self.assertEqual(self.deliver.call_args.args[1], {"op": "key", "key": "ctrl+c"})
        dialog.close()
        self.settle(lambda: self.data["operator"] is None)

    def test_view_grant_has_no_input_controls_and_pin_changes_block_connections(self):
        self.allow("view")
        other_address = self.address[0], self.address[1] + 1, True
        rejected = self.open(expected_address=other_address)
        self.assertIsNone(rejected.connection)
        self.assertIn("registration changed", rejected.status.text())
        with self.assertRaises(PermissionError):
            peers.call(self.client, "worker", {"op": "status"}, expected_fingerprint=self.worker_pin,
                       expected_address=other_address)
        self.capture.assert_not_called()

        dialog = self.open()
        self.settle(lambda: not dialog.screen.frame.isNull())
        self.assertFalse(dialog.control_button.isVisible())
        self.assertFalse(dialog.screen.interactive)
        self.exchange.assert_not_called()
        self.assertEqual(peers.call(self.client, "worker", {"op": "take", "task": self.task}),
                         {"ok": False, "error": "Permission denied"})

    def test_status_only_and_fleet_sessions_do_not_fetch_a_frame(self):
        self.allow("status")
        restricted = self.open()
        self.settle(lambda: "grant this controller" in restricted.status.text())
        self.capture.assert_not_called()
        peers.revoke(self.worker, "controller")
        self.allow("view", "control")
        controller.record(self.path, self.data, fleet_id="b" * 24)
        restricted.close()
        fleet = self.open()
        self.settle(lambda: "standalone" in fleet.status.text())
        self.capture.assert_not_called()
        self.exchange.assert_not_called()

    def test_worker_revocation_discards_an_in_flight_frame(self):
        self.allow("view")
        dialog = self.open()
        self.settle(lambda: not dialog.screen.frame.isNull())
        capturing, resume = Event(), Event()

        read_frame = self.read_frame

        def capture(*args):
            capturing.set()
            resume.wait(3)
            return read_frame(*args)

        self.capture.side_effect = capture
        dialog.poll()
        try:
            self.settle(capturing.is_set)
            peers.revoke(self.worker, "controller")
        finally:
            resume.set()
        self.settle(lambda: dialog.screen.frame.isNull())
        self.assertFalse(dialog.screen.interactive)

    def test_close_releases_even_if_the_worker_is_still_processing_take(self):
        self.allow("view", "control")
        receiving, resume = Event(), Event()

        def operator(owner, task, op, operator, **params):
            if op == "take":
                receiving.set()
                resume.wait(3)
            return self.operator(owner, task, op, operator, **params)

        self.exchange.side_effect = operator
        dialog = self.open()
        self.settle(lambda: dialog.control_button.isEnabled() and not dialog.screen.frame.isNull())
        dialog.control_button.click()
        try:
            self.settle(receiving.is_set)
            dialog.close()
            self.assertFalse(dialog.isVisible())
        finally:
            resume.set()
        self.settle(lambda: self.exchange.call_count == 2 and self.data.get("operator", "pending") is None)
        self.assertEqual([call.args[2] for call in self.exchange.call_args_list], ["take", "release"])

    def test_legacy_worker_can_show_a_frame_with_view_grant(self):
        self.allow("view", "control")
        snapshot = remote.snapshot
        frame = self.enterContext(patch.object(self.worker, "screenshot", return_value=self.png))

        def legacy(*args):
            result = snapshot(*args)
            del result["scopes"]
            del result["desktop_stream"]
            for task in result["tasks"]:
                del task["standalone"]
            return result

        with patch.object(remote, "snapshot", side_effect=legacy):
            dialog = self.open()
            self.settle(lambda: not dialog.screen.frame.isNull())
            self.assertFalse(dialog.control_button.isVisible())
            self.exchange.assert_not_called()
            frame.assert_called()
            self.capture.assert_not_called()
            dialog.close()

    def connection(self):
        viewer = PeerDesktopConnection(self.client, "worker", self.task, self.worker_pin, self.address)
        self.addCleanup(viewer.release_on_close)
        self.addCleanup(viewer.closed.set)
        return viewer

    def test_frames_reuse_connection_and_skip_unchanged_images(self):
        self.allow("view")
        viewer = self.connection()
        with patch.object(peers, "_connection", wraps=peers._connection) as connect:
            captured = []

            def capture(*args):
                captured.append(time.monotonic())
                return self.fresh_capture(*args)

            self.capture.side_effect = capture
            first = viewer.view()
            self.assertTrue(first["streaming"])
            self.assertTrue((self.path / "live-capture").is_file())
            second = viewer.view()
            self.assertGreaterEqual(captured[1] - captured[0], desktop_capture.LIVE_INTERVAL * 0.9)
            self.assertIs(first["image"], second["image"])
            image = QImage(320, 100, QImage.Format_RGB32)
            image.fill(Qt.blue)
            buffer = QBuffer()
            buffer.open(QIODevice.WriteOnly)
            self.assertTrue(image.save(buffer, "PNG"))
            controller.atomic(self.path / "desktop.png", bytes(buffer.data()))
            third = viewer.view()
            self.assertEqual(third["image"].pixelColor(0, 0).name(), "#0000ff")
            self.assertEqual(connect.call_count, 2)  # Status and one TLS stream.

    def test_stale_frames_fail_closed_and_fresh_capture_restores_control(self):
        self.allow("view", "control")
        dialog = self.open()
        self.settle(lambda: dialog.control_button.isEnabled())
        dialog.control_button.click()
        self.settle(lambda: dialog.screen.interactive)
        self.capture.side_effect = self.read_frame
        expired = time.time() - desktop_capture.FRESHNESS - 1
        os.utime(self.path / "desktop.png", (expired, expired))
        self.settle(lambda: not dialog.screen.interactive)
        dialog.send_input("key", key="ret")
        self.deliver.assert_not_called()
        with self.assertRaises(PermissionError):
            dialog.connection.act("key", key="ret")
        request = dict(op="key", task=self.task, _task=self.task, _device=dialog.connection.device,
                       _live=dialog.connection.token, key="ret")
        self.assertFalse(peers.call(self.client, "worker", request)["ok"])
        self.deliver.assert_not_called()
        controller.atomic(self.path / "desktop.png", self.png)
        self.settle(lambda: dialog.screen.interactive)

    def test_controller_revocation_discards_in_flight_frame_and_closes(self):
        self.allow("view")
        dialog = self.open()
        self.settle(lambda: not dialog.screen.frame.isNull())
        capturing, resume = Event(), Event()
        read_frame = self.read_frame

        def capture(*args):
            capturing.set()
            resume.wait(3)
            return read_frame(*args)

        self.capture.side_effect = capture
        dialog.poll()
        try:
            self.settle(capturing.is_set)
            cert, _ = peers.identity(self.worker)
            peers.revoke(self.client, "worker")
            peers.register(self.client, "worker", cert, self.worker_pin,
                           address=self.address[0], port=self.address[1], loopback=True)
        finally:
            resume.set()
        self.settle(lambda: dialog.screen.frame.isNull() and dialog.connection.socket is None)
        self.assertFalse(dialog.screen.interactive)

    def test_stream_disconnect_stops_capture_demands(self):
        self.allow("view")
        viewer = self.connection()
        self.assertTrue(viewer.view()["streaming"])
        viewer.closed.set()
        viewer.release_on_close()
        marker = self.path / "live-capture"
        old = time.time() - desktop_capture.DEMAND_SECONDS - 1
        os.utime(marker, (old, old))
        self.assertIsNone(desktop_capture.interval(self.path))
        self.assertEqual(viewer.view(), {})
        self.assertIsNone(desktop_capture.interval(self.path))

    def test_stream_capacity_leaves_ordinary_requests_available(self):
        self.allow("view")
        viewers = [self.connection() for _ in range(5)]
        for viewer in viewers[:4]:
            self.assertTrue(viewer.view()["streaming"])
        with self.assertRaisesRegex(ValueError, "stream limit"):
            viewers[-1].view()
        self.assertEqual(peers.call(self.client, "worker", {"op": "status"})["repo"], "repo")
        viewers[0].closed.set()
        viewers[0].release_on_close()
        self.settle(lambda: len(self.listener.streams.active) < 4)
        self.assertTrue(viewers[-1].view()["streaming"])

    def test_png_dimensions_are_bounded_before_decoding(self):
        oversized = bytearray(self.png)
        struct.pack_into(">II", oversized, 16, 4096, 4096)
        with self.assertRaisesRegex(ValueError, "dimensions"):
            decode_frame(base64.b64encode(oversized).decode())
