"""Cross-component checks for the everyday desktop controls."""

from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch, call

from desktop import appearance, external_brightness as ddc


class BrightnessTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name)
        mock = patch.object(ddc, 'DRM', root)
        mock.start()
        self.addCleanup(mock.stop)
        self.connector = root / 'card0-DP-2'
        self.connector.mkdir()
        (self.connector / 'status').write_text('connected\n')
        (self.connector / 'edid').write_bytes(b'A' * 128)
        (root / 'i2c-8').mkdir()
        (self.connector / 'ddc').symlink_to(root / 'i2c-8')

    def test_scale_against_hardware_range_and_read_back(self):
        with patch.object(ddc, 'command', side_effect=[
                'VCP 10 C 20 250\n', 'VCP 10 C 20 250\n', '', 'VCP 10 C 123 250\n']) as command:
            monitor = ddc.brightness('DP-2')
            self.assertEqual(monitor['percent'], 8)
            self.assertEqual(ddc.brightness('DP-2', monitor['identity'], '50')['percent'], 49)
            self.assertEqual(command.call_args_list, [call('8', 'getvcp', '10')] * 2 + [
                call('8', 'setvcp', '10', '125'), call('8', 'getvcp', '10')])

    def test_refuse_disconnected_ambiguous_stale_or_invalid_requests(self):
        bus, identity = ddc.identify('DP-2')
        with patch.object(ddc, 'command') as command:
            for name in ('eDP-1', 'DP-*', 'DP-2/..', 'HDMI-A-1', 'DP-2; reboot'):
                with self.assertRaises(ValueError):
                    ddc.brightness(name)
            for value in ('0', '-1', '101', '1.2'):
                with self.assertRaises(ValueError):
                    ddc.brightness('DP-2', identity, value)
            (self.connector / 'edid').write_bytes(b'B' * 128)
            with self.assertRaises(ValueError):
                ddc.brightness('DP-2', identity, '70')
            (ddc.DRM / 'card1-DP-2').symlink_to(self.connector)
            with self.assertRaises(ValueError):
                ddc.brightness('DP-2')
            (self.connector / 'status').write_text('disconnected\n')
            with self.assertRaises(ValueError):
                ddc.brightness('DP-2')
            command.assert_not_called()

    def test_unplug_while_reading_and_invalid_ddc_response_cannot_write(self):
        def replace_display(*args):
            (self.connector / 'edid').write_bytes(b'B' * 128)
            return 'VCP 10 C 5 10'
        with patch.object(ddc, 'command', side_effect=replace_display) as command:
            with self.assertRaises(ValueError):
                ddc.brightness('DP-2', ddc.identify('DP-2')[1], '40')
            command.assert_called_once_with('8', 'getvcp', '10')
        for result in ('VCP 10 C 0 0', 'VCP 10 C 4 3', 'VCP 10 NC 0 100', 'VCP 12 C 10 100'):
            with patch.object(ddc, 'command', return_value=result), self.assertRaises(ValueError):
                ddc.brightness('DP-2')


class PrivacyTests(unittest.TestCase):
    def test_unavailable_shell_never_blocks_lock(self):
        with patch.dict(appearance.os.environ, XDG_RUNTIME_DIR='/run/example'), \
                patch.object(appearance, 'lock', return_value=0) as lock, \
                patch.object(appearance.subprocess, 'run', side_effect=[
                    subprocess.TimeoutExpired('qs', 0.75), FileNotFoundError()]) as run:
            self.assertEqual(appearance.main(['lock']), 0)
            lock.assert_called_once_with('/run/example')
            self.assertEqual([c.args[0][-2:] for c in run.call_args_list],
                             [['sessionLock', 'lock'], ['sessionLock', 'unlock']])

    def test_presentation_is_temporary_and_hides_window_titles(self):
        shell = Path(appearance.__file__).parent / 'quickshell'
        self.assertNotIn('presenting', (shell / 'Settings.qml').read_text())
        self.assertIn('enabled: Kazeni.presenting', (shell / 'Bar.qml').read_text())
        self.assertIn('title: Kazeni.presenting ? ""', (shell / 'OverviewModel.qml').read_text())
        self.assertIn('value: Kazeni.presenting', (shell / 'shell.qml').read_text())
        self.assertIn('|| presenting', (shell / 'Notifications.qml').read_text())


class ShellSyntaxTests(unittest.TestCase):
    def test_compile_shell_with_qt(self):
        # A syntax error in a singleton can prevent even unrelated panels
        # from loading. Compile with Qt's parser, including on headless CI.
        try:
            from PySide6.QtCore import QLibraryInfo
        except ModuleNotFoundError as error:
            if error.name != 'PySide6':
                raise
            self.skipTest("Install PySide6 to compile the desktop shell")
        compiler = Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.LibraryExecutablesPath)) / "qmlcachegen"
        shell = Path(appearance.__file__).parent / "quickshell"
        with tempfile.TemporaryDirectory() as folder:
            for path in sorted(shell.iterdir()):
                if path.suffix not in (".qml", ".js"):
                    continue
                with self.subTest(path=path.name):
                    output = Path(folder) / (path.name + "c")
                    result = subprocess.run([compiler, "-o", output, path], timeout=15, capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertGreater(output.stat().st_size, 0)
