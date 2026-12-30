"""Private library adapters and Agent Studio integration with real project state."""
import json
import os
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from kazeni import studio_api, studio_peer, studio_threads
from kazeni.controller import record
from tests import test_studio_ops
from tests.test_studio_patch import PatchRepo

from tests.qt_cleanup import close_window

try:
    from PySide6.QtWidgets import QMessageBox
    from kazeni.mission_ui import Window, application
    from kazeni.studio import StudioDialog
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    Window = None


class Project(PatchRepo):
    def setUp(self):
        super().setUp()
        record(self.task_dir, dict(self.status, created_at=1, expires_at=2))
        (self.task_dir / "title").write_text("Check the installer")
        (self.task_dir / "agent.json").write_text(json.dumps(dict(
            conversation=True, state="finished", step=3, limit=8, model="trial", provider="local",
            prompt="Verify the boot menu.", events=[dict(kind="finish", text="Boot menu verified.", at=1)])))
        self.api = studio_api.Service(self.mission, allow_private=True, allow_write=True)


class ThreadOperations(Project):
    server = test_studio_ops.Operations.server
    http = test_studio_ops.Operations.http

    def test_owner_permissions_scope_and_review_stamp(self):
        with self.assertRaises(PermissionError):
            studio_api.Service(self.mission).call("threads", {})
        scoped = studio_api.Service(self.mission, session=self.task, allow_private=True)
        self.assertNotIn("threads", scoped.specs)
        self.assertFalse({"threads", "thread", "update_thread"}.intersection(studio_peer.ALLOWLIST))
        with self.assertRaises(PermissionError):
            scoped.call("thread", dict(session="b"*24))
        row = scoped.call("thread", dict(session=self.task))[0]
        edit = dict(session=self.task, stamp=row["stamp"], draft="private")
        with self.assertRaises(PermissionError):
            scoped.call("update_thread", edit)
        changed = self.api.call("update_thread", edit)[0]
        with self.assertRaises(studio_threads.ThreadConflict):
            self.api.call("update_thread", edit)
        self.assertEqual(self.api.call("update_thread", dict(edit, stamp=changed["stamp"], draft=""))[0]["draft"], "")

    def test_shared_library_over_cli_http_mcp(self):
        cmd = [sys.executable, "-m", "kazeni", "--repo", self.repo, "studio",
               "--state-dir", self.mission.state_dir, "--allow-private"]
        listing = json.loads(subprocess.check_output([*cmd, "call", "threads"], timeout=12))
        row, = listing["items"]
        with self.server():
            changed = self.http("update_thread", session=row["id"], stamp=row["stamp"], pinned=True,
                                title="Installer check", draft="Review EFI support")
            self.assertNotIn("draft", self.http("threads", query="installer")["items"][0])
        calls = [dict(method="initialize", params={"protocolVersion": "2025-06-18"}),
                 dict(method="tools/call", params={"name": "studio_thread", "arguments": {"session": self.task}})]
        payload = "".join(json.dumps(dict(item, id=i+1, jsonrpc="2.0")) + "\n" for i, item in enumerate(calls))
        output = subprocess.check_output([*cmd, "mcp"], input=payload, text=True, timeout=15)
        self.assertEqual(json.loads(output.splitlines()[-1])["result"]["structuredContent"], changed)


@unittest.skipIf(Window is None, "Install PySide6 for Mission Control")
class Workspace(Project):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        super().setUp()
        self.window = Window(self.mission)
        self.addCleanup(close_window, self.window)
        self.window.refresh()

    def open(self):
        studio = self.window.studio = StudioDialog(self.window, self.mission)
        self.addCleanup(studio.close)
        studio.show_agent_studio()
        studio.show()
        self.studio, self.panel = studio, studio.agent_studio
        self.settle(lambda: self.panel.chat.chat is not None)

    def settle(self, condition):
        until = time.monotonic() + 6
        while not condition():
            if time.monotonic() >= until:
                self.fail(f"Timeout waiting for Agent Studio. {self.panel.note.text()}")
            self.app.processEvents()
            time.sleep(.015)

    def test_launcher(self):
        with patch.object(StudioDialog, "exec", return_value=0), patch.object(StudioDialog, "show_agent_studio") as show:
            self.window.open_command("agent-studio")
            show.assert_called_once_with()

    def test_saved_draft_and_shared_tools(self):
        self.open()
        panel = self.panel
        self.assertEqual(panel.chat.chat["events"][-1]["text"], "Boot menu verified.")
        self.assertTrue(panel.chat.desk.isHidden())
        self.assertFalse(panel.chat.send.isEnabled())
        panel.chat.entry.setPlainText("Review EFI support")
        panel.save.click()
        self.settle(lambda: panel.detail["has_draft"])
        self.assertEqual(self.api.call("thread", dict(session=self.task))[0]["draft"], "Review EFI support")
        self.studio.close()
        self.open()
        panel = self.panel
        self.assertEqual(panel.chat.entry.toPlainText(), "Review EFI support")
        panel.pin.click()
        self.settle(lambda: panel.detail["pinned"])
        panel.archive.click()
        self.settle(lambda: panel.archived.isChecked() and panel.list.count() == 1)
        panel.archived.setChecked(False)
        self.assertEqual(panel.list.count(), 0)
        panel.archived.setChecked(True)
        panel.archive.click()
        self.settle(lambda: not panel.archived.isChecked() and panel.list.count() == 1)
        panel.show_teams()
        with patch.object(self.window, "create") as create:
            panel.teams.launch.click()
            create.assert_called_once_with(team=True, workspace_id=self.studio.workspace_id)
        panel.terminal.click()
        self.assertTrue(self.studio.terminal_page.holds(self.studio.terminal))
        self.studio.show_agent_studio()
        panel.files.click()
        self.assertIs(self.studio.tabs.currentWidget(), self.studio.files_page)

    def test_concurrent_edit_keeps_local_text(self):
        self.open()
        panel = self.panel
        self.api.call("update_thread", dict(session=self.task, stamp=panel.detail["stamp"], draft="Elsewhere"))
        panel.chat.entry.setPlainText("Here")
        panel.save.click()
        self.settle(lambda: "another window" in panel.note.text())
        self.assertEqual(panel.chat.entry.toPlainText(), "Here")
        self.assertEqual(self.api.call("thread", dict(session=self.task))[0]["draft"], "Elsewhere")
        self.assertTrue(panel.reload.isVisible())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Cancel):
            panel.reload.click()
        self.assertEqual(panel.chat.entry.toPlainText(), "Here")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            panel.reload.click()
        self.settle(lambda: panel.chat.entry.toPlainText() == "Elsewhere")
        self.assertFalse(panel.reload.isVisible())

    def test_selecting_a_different_thread_does_not_move_an_unsaved_draft(self):
        second = "b" * 24
        directory = self.task_dir.parent / second
        directory.mkdir()
        record(directory, dict(self.status, id=second, created_at=0, expires_at=1))
        (directory / "agent.json").write_bytes((self.task_dir / "agent.json").read_bytes())
        (directory / "title").write_text("Compare revisions")
        self.window.refresh()
        self.open()
        panel = self.panel
        self.assertEqual(panel.list.count(), 2)
        panel.chat.entry.setPlainText("Local edit")
        panel.list.setCurrentRow(1)
        self.settle(lambda: panel.chat.session == second and panel.chat.chat is not None)
        self.assertEqual(panel.desktop.session, second)
        self.assertEqual(panel.chat.entry.toPlainText(), "")
        panel.search.setText("installer")
        self.assertEqual(panel.list.count(), 1)
        panel.list.setCurrentRow(0)
        self.settle(lambda: panel.chat.session == self.task and panel.chat.chat is not None)
        self.assertEqual(panel.chat.entry.toPlainText(), "Local edit")
        self.assertFalse(self.api.call("thread", dict(session=self.task))[0]["has_draft"])
