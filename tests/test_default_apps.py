import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

DESKTOP = Path(__file__).resolve().parents[1] / "desktop"
sys.path.insert(0, str(DESKTOP))
import default_apps


class DefaultAppTypesTests(unittest.TestCase):
    def test_category_types_match_kazeni_defaults(self):
        types = default_apps.mime_types()
        self.assertIn("x-scheme-handler/http", types["browser"])
        self.assertIn("text/html", types["browser"])
        self.assertIn("application/json", types["editor"])
        self.assertIn("image/svg+xml", types["images"])
        self.assertIn("video/webm", types["video"])
        self.assertNotIn("audio/mpeg", types["video"])
        self.assertEqual(types["files"], ("inode/directory",))
        self.assertEqual(types["pdf"], ("application/pdf",))
        self.assertEqual(types["email"], ("x-scheme-handler/mailto",))


@unittest.skipUnless(importlib.util.find_spec("gi"), "PyGObject is needed to exercise desktop associations")
class DefaultAppIntegrationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        home = Path(directory.name)
        self.config = home / "config"
        self.config.mkdir()
        applications = home / "data" / "applications"
        applications.mkdir(parents=True)
        for app_id, name, extra in (
            ("chromium.desktop", "Chromium", "MimeType=x-scheme-handler/http;x-scheme-handler/https;text/html;"),
            ("browser.desktop", "Other Browser", "MimeType=x-scheme-handler/http;x-scheme-handler/https;"),
            ("files.desktop", "Other Files", "MimeType=inode/directory;"),
            ("mail.desktop", "Mail", "MimeType=x-scheme-handler/mailto;"),
            ("foot.desktop", "Foot", "Categories=System;TerminalEmulator;"),
            ("other-terminal.desktop", "Other Terminal", "Categories=System;TerminalEmulator;"),
            ("hidden.desktop", "Hidden Browser", "Hidden=true\nMimeType=x-scheme-handler/https;"),
        ):
            (applications / app_id).write_text(
                f"[Desktop Entry]\nType=Application\nName={name}\nExec=/bin/true %U\n{extra}\n",
                encoding="utf-8",
            )
        self.env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(self.config),
                        XDG_DATA_HOME=str(applications.parent), XDG_DATA_DIRS=str(home / "system-data"),
                        XDG_CONFIG_DIRS=str(home / "system-config"), XDG_CURRENT_DESKTOP="Hyprland",
                        PYTHONPATH=os.pathsep.join(filter(None, (str(DESKTOP), os.environ.get("PYTHONPATH")))))
        self.mime = self.config / "mimeapps.list"

    def run_app(self, script):
        run = subprocess.run(
            [sys.executable, "-c", "from default_apps import DefaultApps\napps = DefaultApps()\n"
             + textwrap.dedent(script)],
            env=self.env, text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_choose_and_restore_real_desktop_defaults(self):
        self.mime.write_text(
            "# existing settings\n[Default Applications]\naudio/ogg=sound.desktop;\n"
            "[Removed Associations]\nx-scheme-handler/https=browser.desktop;blocked.desktop;\n"
            "[Added Associations]\napplication/pdf=other.desktop;\n",
            encoding="utf-8",
        )
        self.run_app("""
            options = apps.options()
            assert options["browser"]["browser.desktop"] == "Other Browser", options
            assert "hidden.desktop" not in options["browser"]
            assert "browser.desktop" not in options["terminal"]
            apps.choose("browser", "browser.desktop")
            apps.choose("files", "files.desktop")
            apps.choose("email", "mail.desktop")
            apps.choose("terminal", "other-terminal.desktop")
        """)
        self.run_app("""
            assert apps.gio.AppInfo.get_default_for_uri_scheme("https").get_id() == "browser.desktop"
            assert apps.gio.AppInfo.get_default_for_type("text/html", False).get_id() == "browser.desktop"
            assert apps.gio.AppInfo.get_default_for_type("inode/directory", False).get_id() == "files.desktop"
            assert apps.gio.AppInfo.get_default_for_uri_scheme("mailto").get_id() == "mail.desktop"
            assert apps.terminal().get_id() == "other-terminal.desktop"
            apps.restore()
        """)
        self.run_app("""
            assert apps.gio.AppInfo.get_default_for_uri_scheme("https").get_id() == "chromium.desktop"
            assert apps.terminal().get_id() == "foot.desktop"
            assert not apps.terminal_file.exists()
        """)
        restored = self.mime.read_text(encoding="utf-8")
        self.assertIn("# existing settings", restored)
        self.assertIn("audio/ogg=sound.desktop;", restored)
        self.assertIn("application/pdf=other.desktop;", restored)
        self.assertIn("x-scheme-handler/https=blocked.desktop;", restored)
        self.assertNotIn("x-scheme-handler/mailto=", restored)

    def test_running_settings_can_refresh_when_associations_change(self):
        self.run_app("""
            monitor = apps.gio.AppInfoMonitor.get()
            loop = apps.glib.MainLoop()
            monitor.connect("changed", lambda _: loop.quit())
            assert apps.current("browser") == "No app set"
            apps.choose("browser", "browser.desktop")
            apps.glib.timeout_add(2000, loop.quit)
            loop.run()
            assert apps.gio.AppInfo.get_default_for_uri_scheme("https").get_id() == "browser.desktop"
        """)

    def test_invalid_choice_and_damaged_config_leave_files_alone(self):
        self.mime.write_text("[broken\n", encoding="utf-8")
        self.run_app("""
            try:
                apps.choose("terminal", "browser.desktop")
            except ValueError:
                pass
            else:
                raise AssertionError("accepted an incompatible terminal")
            try:
                apps.choose("browser", "browser.desktop")
            except apps.glib.Error:
                pass
            else:
                raise AssertionError("accepted invalid mimeapps.list")
        """)
        self.assertEqual(self.mime.read_text(encoding="utf-8"), "[broken\n")
        self.assertFalse((self.config / "kazeni" / "terminal").exists())
