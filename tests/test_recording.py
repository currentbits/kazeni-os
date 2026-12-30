"""Recording controls, window isolation, encoding and recovery."""
import importlib.machinery
import importlib.util
from pathlib import Path
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch


path = Path(__file__).resolve().parents[1] / "desktop/kazeni-record"
loader = importlib.machinery.SourceFileLoader("screen_recording", str(path))
record = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(record)


class RecordingTests(unittest.TestCase):
    def test_audio_is_opt_in(self):
        with patch.object(record.screenshot, "run") as run:
            self.assertEqual(record.audio_source("none"), [])
            run.assert_not_called()
            run.return_value = subprocess.CompletedProcess([], 0, stdout=b"device.name\n")
            self.assertEqual(record.audio_source("system"), ["--audio=device.name.monitor", "-C", "aac"])
            run.assert_called_once_with("pactl", "get-default-sink", timeout=5)
            self.assertEqual(record.audio_source("microphone"), ["--audio=device.name", "-C", "aac"])

    def test_a_failed_remux_keeps_the_recovery_file(self):
        with tempfile.TemporaryDirectory() as folder:
            draft = Path(folder) / "Recording.mkv"
            draft.write_bytes(b"sample")
            failed = subprocess.CompletedProcess([], 1)
            with patch.object(record.screenshot, "run", return_value=failed):
                self.assertEqual(record.finish(draft), draft)
            self.assertEqual(list(Path(folder).iterdir()), [draft])
            self.assertEqual(draft.read_bytes(), b"sample")

    def test_the_stop_command_targets_the_recording_socket(self):
        with tempfile.TemporaryDirectory() as folder, socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as receiver:
            endpoint = Path(folder) / "rec.sock"
            self.assertFalse(record.stop(endpoint))
            receiver.bind(str(endpoint))
            receiver.settimeout(1)
            self.assertTrue(record.stop(endpoint))
            self.assertEqual(receiver.recv(16), b"stop")


    def test_stop_returns_when_the_recorder_socket_is_full(self):
        with patch.object(record.socket, "socket") as make_socket:
            channel = make_socket.return_value.__enter__.return_value
            channel.sendto.side_effect = BlockingIOError
            self.assertFalse(record.stop(Path("/run/user/1000/record.sock")))
            channel.setblocking.assert_called_once_with(False)

    def test_recorder_detects_the_lock_process_without_taking_a_lease(self):
        with tempfile.TemporaryDirectory() as folder:
            proc = Path(folder)
            self.assertFalse(record.locked(proc))
            process = proc / "123"
            process.mkdir()
            (process / "comm").write_text("hyprlock\n")
            self.assertTrue(record.locked(proc))


class WindowRecordingTests(unittest.TestCase):
    def window(self):
        wire = Mock()
        wire.object.side_effect = iter(range(10, 40))
        capture = record.window_capture.Window(wire, b'2a', lambda: False)
        capture.registry = 2
        capture.shm = 3
        capture.listing = 4
        capture.session = 5
        self.addCleanup(capture.__exit__)
        return capture, wire

    def test_window_capture_failure_never_falls_back_to_the_screen(self):
        with tempfile.TemporaryDirectory() as folder:
            runtime = Path(folder)
            draft = runtime / "clip.mkv"
            draft.touch()
            with patch.object(record, "locked", return_value=False), \
                    patch.object(record, "destination", return_value=draft), \
                    patch.object(record, "capture") as capture_screen, \
                    patch.object(record.window_capture, "open_window",
                                 side_effect=record.window_capture.CaptureError("unsupported")), \
                    patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-7"}):
                with self.assertRaises(record.window_capture.CaptureError):
                    record.record("window", "none", runtime)
            capture_screen.assert_not_called()
            self.assertFalse(draft.exists())
            self.assertFalse((runtime / "kazeni-record.json").exists())
            self.assertFalse((runtime / "kazeni-record.sock").exists())

    def test_monitor_and_area_keep_their_own_targets(self):
        with patch.object(record.screenshot, "choose_area", return_value="10,20 300x200"), \
                patch.object(record.screenshot, "hyprland", return_value=[{"name": "DP-2", "focused": True}]):
            self.assertEqual(record.target("area"), ["-g", "10,20 300x200"])
            self.assertEqual(record.target("screen"), ["-o", "DP-2"])
            with self.assertRaises(record.RecordingError):
                record.target("window")

    def test_blocked_encoder_still_honours_stop(self):
        with patch.object(record.select, "select", return_value=([], [], [])), \
                self.assertRaises(record.window_capture.CaptureEnded):
            record.write_picture(Mock(), b"header", b"picture", lambda: True)

    def test_wayland_packets_carry_the_shm_fd_and_allow_split_events(self):
        client, server = socket.socketpair()
        with client, server, tempfile.TemporaryFile() as backing:
            server.settimeout(1)
            wire = record.window_capture.Wayland(client)
            client.settimeout(1)
            backing.write(b'pixel buffer')
            backing.flush()
            wire.send(8, 0, 9, 12, fd=backing.fileno())
            message, ancillary, _, _ = server.recvmsg(16, socket.CMSG_SPACE(4))
            self.assertEqual(struct.unpack('=IIII', message), (8, 16 << 16, 9, 12))
            level, kind, descriptor = ancillary[0]
            self.assertEqual((level, kind), (socket.SOL_SOCKET, socket.SCM_RIGHTS))
            fd, = struct.unpack('=i', descriptor)
            try:
                self.assertEqual(os.pread(fd, 12, 0), b'pixel buffer')
            finally:
                os.close(fd)
            event = struct.pack('=III', 1, (12 << 16) | 1, 23)
            server.sendall(event[:9])
            self.assertEqual(list(wire.events(0.1)), [])
            server.sendall(event[9:])
            self.assertEqual(list(wire.events(0.1)), [])
            self.assertEqual(wire.object(), 23)

    def test_registry_event_from_the_socket_can_be_used_to_bind_shared_memory(self):
        client, server = socket.socketpair()
        with client, server:
            server.settimeout(1)
            wire = record.window_capture.Wayland(client)
            capture = record.window_capture.Window(wire, b"2a", lambda: False)
            capture.registry = wire.object()
            name = b"wl_shm\0"
            event = struct.pack("=IIII8sI", capture.registry, 28 << 16, 42, len(name), name, 1)
            server.sendall(event)
            capture.poll(1)
            bound = capture.bind(b"wl_shm")
            self.assertEqual(server.recv(32), struct.pack("=IIII8sII", capture.registry, 32 << 16,
                                                         42, len(name), name, 1, bound))

    def test_selects_one_stable_id_and_never_switches_after_close(self):
        capture, wire = self.window()
        capture.globals.update((name, number) for number, name in enumerate((
            b'wl_shm', b'ext_foreign_toplevel_list_v1',
            b'ext_foreign_toplevel_image_capture_source_manager_v1',
            b'ext_image_copy_capture_manager_v1'), 1))
        capture.handles.update({0xff000001: b'2a', 0xff000002: b'2b'})
        with patch.object(capture, 'sync'):
            capture.__enter__()
        wire.send.assert_any_call(13, 0, 15, 0xff000001)
        wire.events.return_value = iter([
            (capture.listing, 0, struct.pack('=I', 0xff000003)),
            (0xff000003, 4, struct.pack('=I', 3) + b'2a\0\0'),
            (0xff000001, 0, b''),
        ])
        with self.assertRaises(record.window_capture.CaptureEnded):
            capture.poll(0)
        wire.send.assert_any_call(0xff000003, 0)

    def test_duplicate_identity_fails_before_creating_a_capture_source(self):
        capture, wire = self.window()
        capture.globals.update((name, number) for number, name in enumerate((
            b'wl_shm', b'ext_foreign_toplevel_list_v1',
            b'ext_foreign_toplevel_image_capture_source_manager_v1',
            b'ext_image_copy_capture_manager_v1'), 1))
        capture.handles.update({0xff000001: b'2a', 0xff000002: b'2a'})
        with patch.object(capture, 'sync'), self.assertRaises(record.window_capture.CaptureError):
            capture.__enter__()
        self.assertEqual(wire.send.call_count, 5)

    def test_reallocates_after_resize_without_reading_the_failed_frame(self):
        capture, wire = self.window()

        def constraints(width, height):
            return [
                (capture.session, 1, struct.pack('=I', 1)),
                (capture.session, 0, struct.pack('=II', width, height)),
                (capture.session, 4, b''),
            ]

        wire.events.return_value = iter(constraints(5, 6))
        capture.poll(0)
        capture.request()
        old_mapping = capture.mapping
        old_buffer = capture.buffer
        wire.events.return_value = iter([
            (capture.frame, 4, struct.pack('=I', 1)),
            *constraints(8, 2),
        ])
        capture.poll(0)
        self.assertIsNone(capture.picture())
        capture.request()
        self.assertTrue(old_mapping.closed)
        self.assertNotEqual(capture.buffer, old_buffer)
        pixels = b'\0\x80\xff\0' * 16
        capture.mapping[:] = pixels
        wire.events.return_value = iter([(capture.frame, 3, b'')])
        capture.poll(0)
        self.assertEqual(capture.picture(), ((8, 2, 1), pixels))

    def test_stop_and_lock_cancel_even_while_waiting_for_a_window_frame(self):
        class WaitingWindow:
            def __init__(self, cancelled):
                self.cancelled = cancelled

            def poll(self, timeout):
                if self.cancelled():
                    raise record.window_capture.CaptureEnded()
                raise AssertionError('The recording should have stopped')

        for stop_requested in (False, True):
            with self.subTest(stop_requested=stop_requested), tempfile.TemporaryDirectory() as folder, \
                    socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as control:
                path = Path(folder)
                endpoint = path / 'stop.sock'
                state = path / 'state'
                draft = path / 'draft.mkv'
                draft.touch()
                control.bind(str(endpoint))
                control.settimeout(0.15)
                if stop_requested:
                    self.assertTrue(record.stop(endpoint))
                with patch.object(record.window_capture, 'open_window') as open_window, \
                        patch.object(record, 'locked', return_value=not stop_requested), \
                        patch.dict(record.os.environ, {'WAYLAND_DISPLAY': 'wayland-7'}):
                    def connect(runtime, display, cancelled):
                        context = Mock()
                        context.__enter__ = Mock(return_value=WaitingWindow(cancelled))
                        context.__exit__ = Mock(return_value=False)
                        return context

                    open_window.side_effect = connect
                    record.capture_window(control, state, path, 'none', draft)
                self.assertFalse(state.exists())
                self.assertFalse(draft.exists())

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg is required for the encoding test')
    def test_encoder_keeps_the_canvas_and_picture_after_resize(self):
        with tempfile.TemporaryDirectory() as folder:
            draft = Path(folder) / 'draft.mkv'
            process = record.window_encoder(draft, [], 32, 24)
            record.os.set_blocking(process.stdin.fileno(), False)
            try:
                for width, height, color in [(32, 24, b'\0\0\xff\0'), (24, 48, b'\xff\0\0\0')]:
                    header = record.window_capture.bmp_header(width, height, 1)
                    record.write_picture(process.stdin, header, color * (width * height))
            finally:
                process.stdin.close()
                if process.poll() is None:
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                        raise
            self.assertEqual(process.returncode, 0)
            output = record.finish(draft)
            self.assertEqual(output.suffix, '.mp4')
            frames = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(output), '-f', 'rawvideo',
                                     '-pix_fmt', 'rgb24', 'pipe:1'], check=True, capture_output=True, timeout=5).stdout
            frame_size = 32 * 24 * 3
            self.assertEqual(len(frames), frame_size * 2)
            center = (12 * 32 + 16) * 3
            self.assertGreater(frames[center], 220)
            self.assertGreater(frames[frame_size + center + 2], 220)
            self.assertLess(max(frames[frame_size:frame_size + 3]), 10)
