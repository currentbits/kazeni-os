"""Decode genuine exports to check selection, audio timing and original retention."""
import importlib.machinery
import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

loader = importlib.machinery.SourceFileLoader('video', str(Path(__file__).parents[1] / 'desktop/kazeni-video'))
video = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(video)


class Exports(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.folder / "Recording user's test.mp4"
        self.draft = self.folder / 'video.mp4'

    def test_no_overwrites_or_partial_results(self):
        self.source.write_bytes(b'original')
        self.draft.touch()
        with self.assertRaises(OSError):
            video.publish(self.source, self.draft)
        self.draft.write_bytes(b'edited')
        first = video.publish(self.source, self.draft)
        self.draft.unlink()
        self.draft.write_bytes(b'another')
        second = video.publish(self.source, self.draft)
        self.assertNotEqual(first, second)
        self.assertEqual(first.read_bytes(), b'edited')
        self.assertEqual(second.read_bytes(), b'another')
        self.assertEqual(self.source.read_bytes(), b'original')

    def test_ranges_and_estimates(self):
        preset = next(iter(video.PRESETS))
        with self.assertRaises(ValueError):
            video.command(self.source, self.draft, 200, 200, preset)
        self.assertGreater(video.estimate(5000, preset, True), video.estimate(5000, preset, False))
        self.assertGreater(video.estimate(5000, preset, False), video.estimate(2500, preset, True))

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'needs FFmpeg')
    def test_non_keyframe_trim_keeps_the_selected_colour_and_synchronised_sound(self):
        def run(*args):
            return subprocess.run(args, check=True, capture_output=True, timeout=30).stdout
        run('ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
            'color=red:s=64x48:r=25:d=1[r];color=blue:s=64x48:r=25:d=2[b];[r][b]concat=n=2:v=1:a=0',
            '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1.5,adelay=1500:all=1',
            '-c:v', 'libx264', '-sc_threshold', '0', '-c:a', 'aac', str(self.source))
        original = self.source.read_bytes()
        self.assertEqual(video.probe(self.source), (3000, True))
        for preset in video.PRESETS:
            with self.subTest(preset=preset):
                run(*video.command(self.source, self.draft, 1100, 2100, preset))
                result = video.publish(self.source, self.draft)
                self.draft.unlink()
                self.assertEqual(original, self.source.read_bytes())
                duration, audio = video.probe(result)
                self.assertTrue(audio)
                self.assertLess(abs(duration - 1000), 55)
                colours = run('ffmpeg', '-v', 'error', '-i', str(result), '-an', '-vf', 'scale=1:1',
                              '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-')
                self.assertLess(max(colours[::3]), 20)
                self.assertGreater(min(colours[2::3]), 230)
                samples = run('ffmpeg', '-v', 'error', '-i', str(result), '-vn', '-ac', '1',
                              '-ar', '8000', '-f', 'u8', '-')
                onset = next(i for i, sample in enumerate(samples) if abs(sample - 128) > 5)
                self.assertAlmostEqual(onset / 8000, .4, delta=.04)

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'needs FFmpeg')
    def test_editor_publishes_only_after_encoder_finishes_and_recovers_from_disk_full(self):
        import os
        from unittest.mock import patch
        try:
            from PySide6 import QtWidgets as W
            from PySide6.QtTest import QTest
        except ModuleNotFoundError as error:
            if error.name != 'PySide6':
                raise
            self.skipTest('needs PySide6')
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        app = W.QApplication.instance() or W.QApplication([])
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=blue:s=64x48:r=25:d=2',
                        '-c:v', 'libx264', str(self.source)], check=True, timeout=15)
        original = self.source.read_bytes()

        def run(editor):
            editor.show()
            app.processEvents()
            editor.bounds[1][0].setValue(1000)
            for failure in (True, False):
                with patch.object(video, 'publish', side_effect=OSError(28, 'Full') if failure else video.publish):
                    editor.export.click()
                    for _ in range(500):
                        if not editor.temp:
                            break
                        QTest.qWait(20)
                    self.assertIsNone(editor.temp)
                    self.assertTrue(editor.export.isEnabled())
                    self.assertEqual(self.source.read_bytes(), original)
                    self.assertEqual(len(list(self.folder.iterdir())), 1 if failure else 2)
            editor.reject()
            editor.deleteLater()
            return 0

        real = Path.is_file
        with patch.object(video.sys, 'argv', ['kazeni-video', str(self.source)]), \
                patch.object(Path, 'is_file', lambda p: str(p) == '/etc/kazeni-installed' or real(p)), \
                patch.object(W.QDialog, 'exec', run):
            self.assertEqual(video.main(), 0)
