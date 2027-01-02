"""Desktop previews, language choice and the Settings to shell handshake."""

import ast
import json
import os
from pathlib import Path
import string
import tempfile
import unittest
from unittest.mock import patch

from tests.qt_cleanup import close_window

try:
    from desktop import system_ui
    import desktop_i18n as language
    import theme_gallery as gallery
    from PySide6.QtCore import Qt
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    system_ui = None


ROOT = Path(__file__).resolve().parents[1]
WIND = dict(theme="Wind", wallpaper="Theme", palette=None, showKitsu=True, reduceMotion=False,
            bar=["clock", "queue"])


@unittest.skipIf(system_ui is None, "Install PySide6 for the gallery tests")
class GalleryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = system_ui.QApplication.instance() or system_ui.QApplication([])

    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, dict(HOME=home, XDG_CONFIG_HOME=home, XDG_STATE_HOME=home)))
        self.query = self.enterContext(patch.object(system_ui.Settings, "query"))
        self.window = system_ui.Settings()
        self.app.processEvents()
        self.query.reset_mock()
        self.addCleanup(close_window, self.window)
        self.dialog = gallery.Gallery(self.window, ROOT / "design/assets", system_ui.SHELL, WIND)
        self.addCleanup(close_window, self.dialog)

    def reply(self, name, data):
        self.assertEqual(self.query.call_args.args[0][len(system_ui.SHELL)], name)
        callback = self.query.call_args.args[1]
        self.query.reset_mock()
        callback(True, json.dumps(data))

    def test_try_edit_reorder_and_keep(self):
        d = self.dialog
        d.choices.setCurrentIndex(4)
        d.items.setCurrentRow(2)
        d.items.currentItem().setCheckState(Qt.CheckState.Checked)
        d.move_item(-1)
        self.assertEqual(d.items.currentRow(), 1)
        self.query.assert_not_called()
        d.begin()
        args = self.query.call_args.args[0]
        self.assertEqual(json.loads(args[-2]), WIND)
        expected = dict(WIND, **gallery.EXAMPLE)
        expected["bar"] = ["clock", "load", "queue"]
        self.assertEqual(json.loads(args[-1]), expected)
        self.reply("previewDesktopProfile", {"token": "first", "remainingMs": 14000})
        self.assertFalse(d.body.isEnabled())
        d.keep.click()
        self.assertEqual(self.query.call_args.args[0][-1], "first")
        self.reply("keepDesktopPreview", expected)
        self.assertEqual(d.result(), 1)
        self.query.assert_not_called()

    def test_timeout_and_close_do_not_commit(self):
        d = self.dialog
        d.choices.setCurrentIndex(2)
        d.begin()
        self.reply("previewDesktopProfile", {"token": "first", "remainingMs": 100})
        d.deadline = 0
        d.tick()
        self.reply("revertDesktopPreview", WIND)
        self.assertTrue(d.body.isEnabled())
        d.begin()
        d.reject()
        self.reply("previewDesktopProfile", {"token": "late", "remainingMs": 14000})
        self.assertEqual(self.query.call_args.args[0][-2:], ["revertDesktopPreview", "late"])

    def test_failed_or_stale_preview_and_reset(self):
        d = self.dialog
        for index in range(1, 5):
            d.choices.setCurrentIndex(index)
            self.assertEqual(gallery.profile.snapshot(d.draft), d.draft)
        d.begin()
        self.reply("previewDesktopProfile", {})
        self.assertIsNone(d.token)
        self.assertFalse(d.keep.isEnabled())
        d.reset()
        d.begin()
        self.query.assert_not_called()

    def test_language_is_separate_and_falls_back_to_english(self):
        self.assertEqual(language.read_language(), "en")
        language.save_language("nl")
        self.assertEqual(language.read_language(), "nl")
        with self.assertRaises(ValueError):
            language.save_language("fr")
        with patch.object(language, "LANGUAGE", "nl"):
            self.assertEqual(language.tr("Revert"), "Terugzetten")
            self.assertEqual(language.tr("Unknown"), "Unknown")
            with patch.object(system_ui, "ASSETS", ROOT / "design/assets"):
                dutch = system_ui.Settings()
                self.addCleanup(close_window, dutch)
                self.assertEqual(dutch.nav.item(dutch.page_index("Extensions")).text(), "Uitbreidingen")
                self.assertEqual(dutch.nav.item(dutch.page_index("Appearance")).text(), "Uiterlijk")
        language.preference().write_text("bad choice")
        self.assertEqual(language.read_language(), "en")

    def test_dutch_pilot_covers_literal_labels_and_preserves_fields(self):
        for module in ("theme_gallery", "profile_ui", "extension_ui", "system_ui"):
            tree = ast.parse((ROOT / "desktop" / (module + ".py")).read_text())
            for call in ast.walk(tree):
                if (isinstance(call, ast.Call) and getattr(call.func, "id", None) == "tr"
                        and isinstance(call.args[0], ast.Constant)):
                    self.assertIn(call.args[0].value, language.DUTCH)
        def fields(text):
            return sorted((key, spec) for _, key, spec, _ in string.Formatter().parse(text) if key)
        for text, translated in language.DUTCH.items():
            self.assertEqual(fields(text), fields(translated), text)
