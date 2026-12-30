#!/usr/bin/env python3
"""Focused tests for Kazeni user web shortcuts."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "desktop"))
import web_apps

try:
    from PySide6.QtWidgets import QApplication
    import web_apps_ui
except ModuleNotFoundError as error:
    if error.name != "PySide6":
        raise
    web_apps_ui = None


class WebAppsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name)
        self.store = web_apps.WebApps(self.data / "applications")

    def test_round_trip_and_launcher_entry(self):
        name = 'Research \\ notes = "$HOME" %f'
        url = "http://localhost:3000/a?q=%25&name=$(date)#test"
        app = self.store.add(name, url)
        path = self.store.path(app.id)
        self.assertEqual(self.store.list(), [app])
        self.assertEqual(self.store.get(app.id).name, name)
        self.assertEqual(self.store.get(app.id).url, url)
        exec_line = next(line for line in path.read_text().splitlines() if line.startswith("Exec="))
        self.assertEqual(exec_line, f"Exec={web_apps.COMMAND} --open {app.id}")
        validator = shutil.which("desktop-file-validate")
        if validator:
            subprocess.run([validator, str(path)], check=True)
        with patch.object(web_apps, "chromium_available", return_value=True):
            self.assertEqual(app.browser_command(), [web_apps.CHROMIUM, f"--app={url}"])
        with patch.object(web_apps, "chromium_available", return_value=False):
            with self.assertRaisesRegex(ValueError, "Chromium is required"):
                app.browser_command()

    def test_removal_preserves_other_shortcuts(self):
        app = self.store.add("Dashboard", "https://example.com")
        other = self.store.add("Dashboard", "https://example.org")
        unrelated = self.store.directory / "personal.desktop"
        unrelated.write_text("personal entry")
        foreign_id = "a" * 32
        foreign = self.store.path(foreign_id)
        foreign.write_text(app.desktop_entry().replace("Terminal=false", "Terminal=true"))
        symlink_id = "b" * 32
        self.store.path(symlink_id).symlink_to(unrelated)
        with self.assertRaises(ValueError):
            self.store.remove(foreign_id)
        with self.assertRaises(ValueError):
            self.store.remove(symlink_id)
        self.store.remove(app.id)
        self.assertEqual(self.store.list(), [other])
        self.assertFalse(self.store.path(app.id).exists())
        self.assertTrue(foreign.exists())
        self.assertEqual(unrelated.read_text(), "personal entry")

    def test_url_validation(self):
        self.assertEqual(web_apps.web_url("HTTP://[::1]:8080/ä"), "http://[::1]:8080/%C3%A4")
        self.assertEqual(web_apps.web_url("https://bücher.example"), "https://xn--bcher-kva.example")
        self.assertEqual(web_apps.web_url("http://127.0.0.1:8000"), "http://127.0.0.1:8000")
        for url in (
            "file:///etc/passwd", "javascript:alert(1)", "data:text/html,test", "//example.org",
            "https://user@example.com", "https://localhost:65536", "http://[::1]extra",
            "https://%61.example", "https://example.com:abc", "https://bad host.example",
            "https://example.com\\@other.example", "https://example.com\n/next",
            "https://example.com/%zz", "https://example.com/" + "é" * 1000,
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.store.add("Test", url)
        with self.assertRaises(ValueError):
            self.store.add("Name\nExec=unexpected", "https://example.org")
        with self.assertRaises(ValueError):
            self.store.get("../personal")
        self.assertEqual(self.store.list(), [])

    def test_xdg_location(self):
        with patch.dict(os.environ, XDG_DATA_HOME=str(self.data)):
            self.assertEqual(web_apps.WebApps().directory, self.data / "applications")
        with patch.dict(os.environ, XDG_DATA_HOME="relative", HOME=str(self.data)):
            self.assertEqual(web_apps.WebApps().directory, self.data / ".local/share/applications")


@unittest.skipIf(web_apps_ui is None, "Install PySide6 to run the web app layout test")
class WebAppsWindowTest(unittest.TestCase):
    def test_long_address_and_missing_browser_at_640_by_400(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        qt = QApplication.instance() or QApplication(["web-apps-test"])
        previous_style = qt.styleSheet()
        self.addCleanup(qt.setStyleSheet, previous_style)
        qt.setStyleSheet(web_apps_ui.STYLE)
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(web_apps_ui, "chromium_available", return_value=False):
                window = web_apps_ui.WebAppsWindow(web_apps.WebApps(directory))
                self.addCleanup(window.close)
                window.resize(640, 400)
                window.show()
                window.name.setText("Local development")
                url = "http://localhost:3000/" + "a" * 3800
                window.url.setText(url)
                window.add()
                qt.processEvents()
                self.assertEqual(window.address.text(), url)
                self.assertTrue(window.browser_notice.isVisible())
                self.assertFalse(window.open_button.isEnabled())
                self.assertTrue(window.remove_button.isEnabled())
                self.assertEqual((window.width(), window.height()), (640, 400))
                self.assertLess(window.remove_button.geometry().bottom(), window.height())
            with patch.object(web_apps_ui, "chromium_available", return_value=True):
                with patch.object(web_apps_ui, "start_browser") as start:
                    window.update_actions()
                    window.open_button.click()
                self.assertEqual(start.call_args.args[0].url, url)


if __name__ == "__main__":
    unittest.main()
