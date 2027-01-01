"""Standalone project switching, reconnect and owner-local Studio operations."""
import json
import os
import time
import unittest
from unittest.mock import patch

from kazeni import studio_api, studio_projects, studio_peer
from kazeni.controller import record
from tests.qt_cleanup import close_window
from tests.test_agent_studio import Project

try:
    from kazeni.studio_app import StudioApp, application
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    StudioApp = None


class OwnerOperations(Project):
    def test_project_operations_need_local_admin_and_known_session(self):
        admin = studio_api.Service(self.mission, allow_private=True, allow_admin=True, allow_write=True)
        for name in ("connect_projects", "connect_remember_project", "connect_forget_project"):
            self.assertNotIn(name, self.api.specs)
            self.assertNotIn(name, studio_peer.ALLOWLIST)
        with self.assertRaises(LookupError):
            admin.call("connect_remember_project", dict(session="e" * 24))
        self.assertFalse(admin.call("connect_projects", {})[0]["items"])
        saved = admin.call("connect_remember_project", dict(session=self.task))[0]
        self.assertEqual(saved["items"], [dict(path=str(self.repo), session=self.task)])
        self.assertFalse(admin.call("connect_forget_project", {})[0]["items"])
        self.assertTrue(self.repo.is_dir())

    def test_turn_scoped_live_text_and_launch_choice(self):
        op = "live_conversation"
        session = dict(session=self.task)
        self.assertNotIn(op, studio_peer.ALLOWLIST)
        restricted = studio_api.Service(self.mission, session=self.task, allow_private=True)
        self.assertEqual(restricted.call(op, session)[0]["partial"], "")
        with self.assertRaises(PermissionError):
            restricted.call(op, dict(session="b"*24))
        with self.assertRaises(PermissionError):
            studio_api.Service(self.mission).call(op, session)
        opts = dict(prompt="Check build", model="model", stream=False)
        plan = self.api.call("plan_launch", opts)[0]
        self.assertFalse(plan["settings"]["stream"])
        with self.assertRaises(ValueError):
            self.api.call("launch", dict(opts, stream=True, reviewed=plan["token"]))


@unittest.skipIf(StudioApp is None, "Install PySide6 for standalone Studio")
class Standalone(Project):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def start(self):
        shell = StudioApp(state_dir=self.mission.state_dir)
        self.addCleanup(close_window, shell)
        shell.show()
        return shell

    def wait(self, predicate):
        end = time.monotonic() + 10
        while not predicate():
            self.assertLess(time.monotonic(), end, "Studio did not settle")
            self.app.processEvents()
            time.sleep(.015)

    def test_project_switch_keeps_edits_separate_and_confirms_close(self):
        other = self.root / "other"
        self.git("clone", "--quiet", str(self.repo), str(other))
        shell = self.start()
        self.assertTrue(shell.open_path(self.repo))
        first = shell.current
        studio = first.studio
        self.wait(lambda: studio.agent_studio.chat.chat)
        self.assertTrue(studio.open_path("old.txt"))
        studio.editor.insertPlainText("Local edit")
        self.addCleanup(studio.editor.document().setModified, False)
        self.assertTrue(shell.open_path(other))
        self.assertFalse(first.timer.isActive())
        self.assertFalse(studio.isVisible())
        self.assertFalse(shell.current.studio.dirty_paths())
        self.assertTrue(shell.open_path(self.repo))
        self.assertTrue(first.timer.isActive())
        self.assertIn("Local edit", studio.editor.toPlainText())
        for view in shell.navigation:
            shell.navigation[view].click()
            self.assertTrue(shell.navigation[view].isChecked(), view)
        self.assertTrue(studio.desktops.isVisible())
        shell.home()
        self.assertFalse(studio.desktops.isVisible())
        self.assertEqual(shell.recent.count(), 2)
        shell.return_to_project()
        self.assertIs(shell.current, first)
        with patch.object(studio, "confirm_dirty", return_value=False):
            self.assertFalse(shell.close())
        self.assertTrue(shell.isVisible())

    def test_selection_reconnects_without_starting_or_watching(self):
        second = "b" * 24
        directory = self.task_dir.parent / second
        directory.mkdir()
        record(directory, dict(self.status, id=second, created_at=100, expires_at=101))
        (directory / "agent.json").write_bytes((self.task_dir / "agent.json").read_bytes())
        shell = self.start()
        self.assertTrue(shell.open_path(self.repo))
        panel = shell.current.studio.agent_studio
        self.wait(lambda: panel.chat.session == second)
        panel.open_session(self.task)
        self.wait(lambda: panel.chat.session == self.task)
        self.assertEqual(studio_projects.recent(self.mission.state_dir)[0]["session"], self.task)
        shell.close()
        reopened = self.start()
        self.assertIsNone(reopened.current)
        reopened.open_selected()
        restored = reopened.current.studio.agent_studio
        self.wait(lambda: restored.chat.chat)
        self.assertEqual(restored.current, self.task)
        self.assertFalse(restored.desktop.watching)
        self.assertFalse(restored.desktop.control)
        self.assertFalse(reopened.current.jobs)

    def test_live_text_updates_in_place_and_is_replaced_by_final_event(self):
        shell = self.start()
        shell.open_path(self.repo)
        panel = shell.current.studio.agent_studio
        self.wait(lambda: panel.chat.chat is not None)
        chat = panel.chat
        data = dict(chat.chat, state="thinking", partial="<b>Checking</b>")
        chat._chat_done(data, None)
        first = chat.partial
        self.assertEqual(first.body.text(), data["partial"])
        chat._chat_done(dict(data, partial="Checking files"), None)
        self.assertIs(first, chat.partial)
        self.assertEqual(first.body.text(), "Checking files")
        chat._chat_done(dict(data, state="finished", partial=""), None)
        self.assertFalse(any(kind == "partial" for kind, _ in chat.stamp[0]))
