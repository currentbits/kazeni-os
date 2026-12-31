"""Opt-in camera selection and end-to-end video composition."""

import base64
from contextlib import contextmanager, nullcontext
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from test_recording import record


camera = record.camera
TOKEN = 'video9:1-2-3-4'
HAS_QT = importlib.util.find_spec('PySide6') is not None
HAS_FFMPEG = shutil.which('ffmpeg') and shutil.which('ffprobe')


class CameraSelectionTests(unittest.TestCase):
    def test_a_reused_node_is_refused_before_it_can_be_opened(self):
        with (
            patch.object(camera, 'device', return_value={'id': 'video9:1-2-3-5'}) as lookup,
            patch.object(camera.os, 'open') as open_device,
            self.assertRaises(camera.CameraError),
        ):
            with camera.selected_device(TOKEN):
                self.fail('Opened a different device')
        lookup.assert_called_once_with(Path('/dev/video9'))
        open_device.assert_not_called()

    def test_camera_is_optional_and_is_not_used_for_monitor_or_area_recording(self):
        for mode in ('screen', 'area'):
            with self.subTest(mode=mode), self.assertRaises(record.RecordingError):
                record.record(mode, 'none', Path('/unused'), camera_token=TOKEN)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            draft = path / 'Recording.mkv'
            draft.touch()
            with (
                patch.object(camera, 'Capture') as capture,
                patch.object(record, 'locked', return_value=False),
                patch.object(record, 'destination', return_value=draft),
                patch.object(record.window_capture, 'open_window', side_effect=record.window_capture.CaptureEnded),
                patch.dict(os.environ, {'WAYLAND_DISPLAY': 'wayland-7'}),
                self.assertRaises(record.RecordingError),
            ):
                record.record('window', 'none', path)
        capture.assert_not_called()

    def test_overlay_position_rejects_nonfinite_and_out_of_bounds_values(self):
        self.assertEqual(camera.placement('0.2,0.8,0.45'), (0.2, 0.8, 0.45))
        for placement in ('0,0,nan', '0,inf,0.5', '0,0,0.7', '-0.1,0,0.5', '0,1.1,0.5', '0,0'):
            with self.subTest(placement=placement), self.assertRaises(camera.CameraError):
                camera.placement(placement)

    def test_preview_cannot_open_over_an_active_screen_recording(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            with record.recording_lease(path) as acquired, patch.object(camera, 'Capture') as capture:
                self.assertTrue(acquired)
                with self.assertRaises(camera.CameraError):
                    record.camera_preview(path, TOKEN)
                capture.assert_not_called()

    def test_edit_opens_the_saved_local_path_as_a_single_argument(self):
        file = Path('/home/user/Videos/Recordings/Recording one.mp4')
        result = subprocess.CompletedProcess([], 0, stdout=b'edit\n')
        with (
            patch.object(record.screenshot, 'run', return_value=result) as notify,
            patch.object(record.subprocess, 'Popen') as launch,
        ):
            record.notify('Recording saved', file)
        self.assertIn('--action=edit=Edit', notify.call_args.args)
        launch.assert_called_once_with(['kazeni-video', str(file)], start_new_session=True)

    def test_lock_transition_during_camera_start_closes_capture_and_discards_the_draft(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            draft = path / 'Recording.mkv'
            draft.touch()
            marker = path / 'kazeni-review-session'
            marker.write_text('1')

            def open_window(runtime, display, cancelled):
                return nullcontext(SyntheticWindow(cancelled))

            def start(token, cancelled):
                # The screen locked and unlocked before the next process scan.
                marker.write_text('2')
                return not cancelled()

            with (
                patch.object(camera, 'Capture') as capture,
                patch.object(record, 'locked', return_value=False),
                patch.object(record, 'destination', return_value=draft),
                patch.object(record, 'window_encoder') as encoder,
                patch.object(record.window_capture, 'open_window', side_effect=open_window),
                patch.dict(os.environ, {'WAYLAND_DISPLAY': 'wayland-7'}),
                self.assertRaises(record.RecordingError),
            ):
                capture.return_value.start.side_effect = start
                record.record('window', 'none', path, camera_token=TOKEN)
            encoder.assert_not_called()
            capture.return_value.close.assert_called_once()
            self.assertFalse(draft.exists())
            self.assertFalse((path / 'kazeni-record.json').exists())


class SyntheticWindow:
    def __init__(self, cancelled):
        self.cancelled = cancelled
        self.close_at = float('inf')
        self.resized = False

    def poll(self, timeout):
        time.sleep(timeout)
        if self.cancelled() or time.monotonic() >= self.close_at:
            raise record.window_capture.CaptureEnded()

    def request(self):
        pass

    def picture(self):
        width, height = (48, 96) if self.resized else (96, 64)
        # Red in a top-down Wayland shared-memory BGRX buffer.
        return (width, height, 1), b'\0\0\xff\0' * (width * height)


@unittest.skipUnless(HAS_FFMPEG and HAS_QT, 'FFmpeg and PySide6 are required for camera video tests')
class CameraOutputTests(unittest.TestCase):
    def synthetic_camera(self, duration):
        launch = camera.Capture.launch

        def start(capture, source, descriptors):
            self.assertEqual(source, ['-f', 'v4l2', '-video_size', '640x480', '-i', '/proc/self/fd/19'])
            self.assertEqual(descriptors, (19,))
            launch(capture, ['-re', '-f', 'lavfi', '-i', f'color=blue:size=320x240:rate=15:d={duration}'])

        return patch.object(camera.Capture, 'launch', start)

    def test_preview_stream_decodes_a_synthetic_camera_frame(self):
        from PySide6.QtGui import QImage

        capture = camera.Capture()
        with (
            tempfile.TemporaryFile() as preview,
            self.synthetic_camera(4),
            patch.object(camera, 'selected_device', return_value=nullcontext(19)),
        ):
            try:
                self.assertTrue(capture.start(TOKEN, lambda: False))
                camera.preview(capture, preview.fileno(), lambda: preview.tell() > 0)
                preview.seek(0)
                image = QImage.fromData(base64.b64decode(preview.readline()))
                self.assertEqual((image.width(), image.height()), (240, 180))
                self.assertGreater(image.pixelColor(120, 90).blue(), 220)
            finally:
                capture.close()
        self.assertIsNotNone(capture.process.poll())

    def test_the_selected_camera_overlays_the_isolated_output_then_drops_on_loss(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            draft = path / 'Recording.mkv'
            draft.touch()
            state = path / 'kazeni-record.json'
            window = None

            @contextmanager
            def open_window(runtime, display, cancelled):
                nonlocal window
                window = SyntheticWindow(cancelled)
                # Bound the test even if the warning is lost.
                window.close_at = time.monotonic() + 5
                yield window

            def warn(message, timeout):
                self.assertEqual(message, camera.LOST)
                self.assertFalse(json.loads(state.read_text())['camera'])
                window.resized = True
                window.close_at = time.monotonic() + 0.25

            with (
                self.synthetic_camera(1.4),
                patch.object(camera, 'selected_device', return_value=nullcontext(19)) as select_device,
                patch.object(record, 'locked', return_value=False),
                patch.object(record, 'destination', return_value=draft),
                patch.object(record.window_capture, 'open_window', side_effect=open_window),
                patch.object(record, 'capture') as capture_screen,
                patch.object(record, 'notify', side_effect=warn) as notify,
                patch.dict(os.environ, {'WAYLAND_DISPLAY': 'wayland-7'}),
            ):
                file = record.record('window', 'none', path, camera_token=TOKEN, position=(0.5, 0.25, 0.5))
            select_device.assert_called_once_with(TOKEN)
            capture_screen.assert_not_called()
            notify.assert_called_once_with(camera.LOST, timeout=1)
            self.assertFalse(state.exists())
            self.assertEqual(file.suffix, '.mp4')
            output = subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(file)],
                                    check=True, capture_output=True, timeout=5)
            self.assertEqual([track['codec_type'] for track in json.loads(output.stdout)['streams']], ['video'])
            raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(file), '-threads:v', '1',
                                  '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1'],
                                 check=True, capture_output=True, timeout=5).stdout
            frame_size = 96 * 64 * 3
            self.assertGreater(len(raw), frame_size * 3)
            self.assertEqual(len(raw) % frame_size, 0)

            def pixel(frame, x, y):
                start = (y * 96 + x) * 3
                return frame[start:start + 3]

            first, last = raw[:frame_size], raw[-frame_size:]
            self.assertGreater(pixel(first, 48, 24)[2], 220)
            self.assertGreater(pixel(first, 6, 6)[0], 220)
            self.assertGreater(pixel(last, 48, 24)[0], 220)
            self.assertLess(max(pixel(last, 6, 6)), 15)

    def test_missing_camera_saves_nothing_and_opens_no_audio(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            draft = path / 'Recording.mkv'
            draft.touch()

            def open_window(runtime, display, cancelled):
                return nullcontext(SyntheticWindow(cancelled))

            with (
                patch.object(camera, 'selected_device', side_effect=camera.CameraError('Disconnected')),
                patch.object(record, 'locked', return_value=False),
                patch.object(record, 'destination', return_value=draft),
                patch.object(record, 'window_encoder') as encoder,
                patch.object(record.application_audio, 'Capture') as app,
                patch.object(record.window_capture, 'open_window', side_effect=open_window),
                patch.dict(os.environ, {'WAYLAND_DISPLAY': 'wayland-7'}),
            ):
                with self.assertRaises(camera.CameraError):
                    record.record('window', 'application', path, 'selected-stream', camera_token=TOKEN)
            encoder.assert_not_called()
            app.return_value.start.assert_not_called()
            self.assertEqual(list(path.iterdir()), [path / 'kazeni-record.lock'])
