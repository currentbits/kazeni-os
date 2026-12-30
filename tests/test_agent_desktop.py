"""Desktop bar scopes counts and decisions to the selected owner project."""
import json
import os
import unittest
from unittest.mock import patch

from kazeni import agent_desktop as desktop
from kazeni.mission import Mission
from tests.test_studio_patch import PatchRepo

try:
    from PySide6.QtCore import QSettings
    from kazeni.command_window import CommandWindow, DesktopService, desktop_page
    from kazeni.mission_ui import application
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    CommandWindow = None


class DesktopStatusTests(PatchRepo):
    def setUp(self):
        super().setUp()
        self.runtime = self.root / "runtime"
        self.runtime.mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(self.runtime),
                                                  "HYPRLAND_INSTANCE_SIGNATURE": "test-desktop"}))

    def test_only_aggregate_status_leaves_the_owner_reader(self):
        self.assertEqual(desktop.status(), {"state": "no-project"})
        desktop.activate(self.mission)
        record = desktop.project()
        rows = [
            dict(id="a" * 24, state="running", title="private title", pending_package="tree"),
            dict(id="b" * 24, state="queued", title="private queue"),
            dict(id="c" * 24, state="closed", outcome="failed"),
            dict(id="d" * 24, state="closed", outcome="cancelled"),
            dict(id="e" * 24, state="running", agent=dict(conversation=True, state="question")),
        ]
        with patch.object(Mission, "tasks", return_value=rows), patch("kazeni.scheduler.summary",
                                                                     return_value={"available": 3}):
            self.assertEqual(desktop.status(), dict(state="ready", token=record["token"], running=2,
                                                   queued=1, approvals=2, failed=1, slots=3))
        desktop.activate(self.mission)
        self.assertEqual(desktop.project(), record)

    def test_stale_and_replaced_projects(self):
        desktop.activate(self.mission)
        first = desktop.project()
        second = Mission(self.repo, state_dir=self.root / "second-state")
        desktop.activate(second)
        with self.assertRaisesRegex(ValueError, "desktop project changed"):
            desktop.require_current(first)
        self.assertNotEqual(first["token"], desktop.project()["token"])
        self.repo.rename(self.root / "old-host")
        self.repo.mkdir()
        self.assertEqual(desktop.status(), {"state": "unavailable"})

    def test_guest_and_invalid_runtime_record(self):
        desktop.activate(self.mission)
        record = self.runtime / desktop._record_name()
        self.assertEqual(record.stat().st_mode & 0o777, 0o600)
        with patch.object(desktop, "owner_desktop", return_value=False):
            self.assertEqual(desktop.status(), {"state": "unavailable"})
        record.write_text(json.dumps({"repo": "relative"}))
        self.assertEqual(desktop.status(), {"state": "unavailable"})


@unittest.skipIf(CommandWindow is None, "Install PySide6 for Mission Control")
class DesktopConsoleTests(PatchRepo):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        super().setUp()
        runtime = self.root / "runtime"
        runtime.mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(runtime)}))
        self.enterContext(patch("kazeni.command_window.C.QSettings",
                                side_effect=lambda *_: QSettings(str(self.root / "console.ini"), QSettings.IniFormat)))
        desktop.activate(self.mission)
        self.record = desktop.project()
        self.rows = [
            dict(id="a" * 24, state="running", agent={"conversation": True}),
            dict(id="b" * 24, state="running", agent={"conversation": True}),
            dict(id="c" * 24, state="queued"),
        ]
        self.enterContext(patch.object(Mission, "tasks", return_value=self.rows))

    def console(self):
        dialog = CommandWindow(None, self.mission, desktop_view="console", desktop_record=self.record)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.shutdown)
        return dialog

    def test_console_filters_and_remembers_conversation(self):
        original = self.console()
        original.session.set_session = unittest.mock.Mock()
        page = desktop_page(original.local, "console", 0, None)
        original._display_board(page)
        self.assertEqual(original.sessions.count(), 2)
        original.sessions.setCurrentRow(1)
        self.assertEqual(original.current, "b" * 24)
        self.assertEqual(original.inspect.text(), "Open desktop")
        original._inspect()
        self.assertEqual(original.route, ("session", "b" * 24))

        restored = self.console()
        restored.session.set_session = unittest.mock.Mock()
        restored._display_board(desktop_page(restored.local, "console", 0, restored.focus_id))
        self.assertEqual(restored.current, original.current)

    def test_previous_project_service_rejects_an_explicit_reply(self):
        service = DesktopService(self.mission, self.record)
        desktop.activate(Mission(self.repo, state_dir=self.root / "new-state"))
        with self.assertRaisesRegex(ValueError, "desktop project changed"):
            service.call("reply", {"session": "a" * 24, "text": "old context"})
