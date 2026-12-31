import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from xml.etree import ElementTree

DESKTOP = Path(__file__).resolve().parents[1] / 'desktop'
spec = importlib.util.spec_from_file_location('desktop_appearance', DESKTOP / 'appearance.py')
appearance = importlib.util.module_from_spec(spec)
spec.loader.exec_module(appearance)


class AppearanceTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        home = Path(temporary)
        self.config = home / 'config'
        self.runtime = home
        self.settings = home / 'state/kazeni/shell.json'
        self.settings.parent.mkdir(parents=True)
        self.foot = self.config / 'foot/foot.ini'
        self.stock = (DESKTOP / 'foot/foot.ini').read_bytes()
        self.enterContext(patch.dict(os.environ, XDG_CONFIG_HOME=str(self.config),
                                     XDG_STATE_HOME=str(self.settings.parents[1])))
        self.enterContext(patch.object(appearance, 'SHARE', DESKTOP))

    def test_missing_and_stock_terminal_profiles_follow_theme(self):
        for initial in (None, self.stock):
            with self.subTest(initial=initial):
                self.foot.unlink(missing_ok=True)
                if initial:
                    self.foot.write_bytes(initial)
                for theme, (base, text, accent, *_) in appearance.PALETTES.items():
                    appearance.apply_foot(theme)
                    config = self.foot.read_text()
                    self.assertIn(f'background={base}\nforeground={text}', config)
                    self.assertIn(f'cursor={base} {accent}', config)
                    self.assertIn('font=DejaVu Sans Mono:size=11', config)

    def test_terminal_edits_and_symlink_are_preserved(self):
        appearance.apply_foot('Wind')
        custom = self.stock.replace(b'size=11', b'size=15')
        self.foot.write_bytes(custom)
        appearance.apply_foot('Orbit')
        self.assertEqual(self.foot.read_bytes(), custom)
        self.foot.unlink()
        target = self.runtime / 'linked.ini'
        target.write_bytes(self.stock)
        self.foot.symlink_to(target)
        appearance.apply_foot('Porcelain')
        self.assertTrue(self.foot.is_symlink())
        self.assertEqual(target.read_bytes(), self.stock)

    def test_editor_applies_packaged_schemes_and_preserves_explicit_preferences(self):
        gio = Mock()
        settings = gio.Settings.new_full.return_value
        for current, explicit, expected in (
                ('Adwaita', None, 'kazeni-orbit'),
                ('kazeni-wind', 'kazeni-wind', 'kazeni-orbit'),
                ('Adwaita', 'Adwaita', None),
                ('solarized-dark', 'solarized-dark', None)):
            with self.subTest(current=current, explicit=explicit):
                settings.set_string.reset_mock()
                settings.get_string.return_value = current
                settings.get_user_value.return_value = explicit
                with patch.dict('sys.modules', {'gi.repository': Mock(Gio=gio)}):
                    appearance.apply_editor('Orbit')
                if expected:
                    settings.set_string.assert_called_once_with('style-scheme', expected)
                else:
                    settings.set_string.assert_not_called()

    def test_notification_terminal_editor_and_lock_share_shell_colors(self):
        qml = (DESKTOP / 'quickshell/Theme.qml').read_text()
        for theme, (base, text, accent, mint, _) in appearance.PALETTES.items():
            settings = {'theme': theme, 'wallpaper': 'Porcelain', 'reduceMotion': True}
            self.settings.write_text(json.dumps(settings))
            palette = qml.split(f'"{theme}": {{', 1)[1].split('}', 1)[0]
            self.assertTrue(all(f'#{color}' in palette for color in (base, text, accent, mint)))
            scheme_id = appearance.EDITOR_SCHEMES[theme]
            scheme = ElementTree.parse(DESKTOP / 'editor' / f'{scheme_id}.xml').getroot()
            self.assertEqual(scheme.get('id'), scheme_id)
            self.assertEqual(scheme.find("style[@name='text']").get('background'), f'#{base}')

            def start_lock(command):
                config = Path(command[-1]).read_text()
                self.assertIn(f'{theme.lower()}.webp', config)
                self.assertIn(f'rgb({base})', config)
                self.assertIn(f'rgb({text})', config)
                self.assertIn(f'rgb({accent})', config)
                self.assertIn('module = hyprlock', config)
                return 0

            with patch.object(appearance.subprocess, 'call', side_effect=start_lock):
                self.assertEqual(appearance.lock(self.runtime), 0)
            self.assertEqual(json.loads(self.settings.read_text()), settings)
            self.assertEqual(list(self.runtime.glob('kazeni-hyprlock-*')), [])
        for name in ('NotificationBanner.qml', 'NotificationCentre.qml'):
            component = (DESKTOP / 'quickshell' / name).read_text()
            self.assertIn('color: Theme.surface', component)
            self.assertIn('color: Theme.accent', component)

    def test_bad_theme_state_defaults_to_wind(self):
        for state in ('[', '{}', '[]', '{"theme":[]}', '{"theme":"unknown"}', '"Orbit"',
                      ' ' * 65536 + '{"theme":"Orbit"}'):
            self.settings.write_text(state)
            self.assertEqual(appearance.selected_theme(), 'Wind')

    def test_lock_invalidates_screenshot_reviews_even_if_shell_is_unavailable(self):
        marker = self.runtime / 'kazeni-review-session'
        os.mkfifo(marker)
        with patch.dict(os.environ, XDG_RUNTIME_DIR=str(self.runtime)), \
                patch.object(appearance.subprocess, 'run', side_effect=OSError):
            appearance.notify_shell('lock')
            self.assertTrue(marker.is_file())
            self.assertEqual(marker.read_bytes(), b'locked')
            appearance.notify_shell('unlock')
            stamp = marker.read_bytes()
            self.assertTrue(stamp.isdigit())
            appearance.notify_shell('lock')
            appearance.notify_shell('unlock')
            self.assertNotEqual(marker.read_bytes(), stamp)

    def test_lock_does_not_wait_for_a_writer_on_a_settings_pipe(self):
        os.mkfifo(self.settings)
        output = subprocess.check_output(
            [sys.executable, '-c', 'from appearance import selected_theme; print(selected_theme())'],
            cwd=DESKTOP, timeout=5, text=True)
        self.assertEqual(output.strip(), 'Wind')

    def test_lock_prefers_custom_config_and_retries_with_packaged_default_on_error(self):
        custom = self.config / 'hypr/hyprlock.conf'
        custom.parent.mkdir(parents=True)
        custom.write_text('custom')
        fallback = DESKTOP / 'session/hyprlock.conf'
        with patch.object(appearance.subprocess, 'call', return_value=0) as call:
            self.assertEqual(appearance.lock(self.runtime), 0)
        self.assertEqual(call.call_args.args[0][-1], custom)
        with patch.object(appearance.subprocess, 'call', side_effect=[1, 0]) as call:
            self.assertEqual(appearance.lock(self.runtime), 0)
        self.assertEqual([item.args[0][-1] for item in call.call_args_list], [custom, fallback])
        custom.unlink()
        with patch.object(appearance.tempfile, 'NamedTemporaryFile', side_effect=OSError('unwritable')), \
                patch.object(appearance.sys, 'stderr'), \
                patch.object(appearance.subprocess, 'call', return_value=0) as call:
            self.assertEqual(appearance.lock(self.runtime), 0)
        self.assertEqual(call.call_args.args[0][-1], fallback)
