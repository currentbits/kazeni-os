"""Offscreen Mission Control workspace interactions."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kazeni import workspaces

try:
    from PySide6 import QtCore as C, QtWidgets as W
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QSignalSpy, QTest
    from kazeni.mission_ui import application
    from kazeni.workspaces_panel import WorkspacesPanel
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    WorkspacesPanel = None


def project(state, name="project"):
    tasks = state / name
    tasks.mkdir(mode=0o700)
    return SimpleNamespace(repo=Path(name), _owner=SimpleNamespace(tasks=tasks))


@unittest.skipIf(WorkspacesPanel is None, "Install PySide6 to run the workspace panel tests")
class WorkspacePanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        self.state = Path(self.enterContext(TemporaryDirectory()))
        self.mission = project(self.state)
        self.panel = WorkspacesPanel()
        self.panel.resize(850, 740)
        self.panel.set_mission(self.mission)
        self.panel.show()
        self.app.processEvents()
        self.addCleanup(self.panel.deleteLater)
        self.addCleanup(self.panel.close)

    def create(self, name):
        with patch.object(W.QInputDialog, "getText", return_value=(name, True)):
            self.panel.create_button.click()
        return workspaces.get(self.mission, self.panel.selected_id)

    def test_crud_notes_and_project_switch(self):
        record = self.create("Build <b>QA</b>")
        self.assertEqual(self.panel.workspace_title.full, "Build <b>QA</b>")
        self.assertEqual(self.panel.workspace_title.textFormat(), Qt.PlainText)
        self.panel.notes.setPlainText("Run docs tests\n<em>plain</em>\u00a0text")
        with patch.object(W.QInputDialog, "getText", return_value=("Release", True)):
            self.panel.rename_button.click()
        self.panel.save_button.click()
        saved = workspaces.get(self.mission, record["id"])
        self.assertEqual(saved["name"], "Release")
        self.assertEqual(saved["memory"], "Run docs tests\n<em>plain</em>\u00a0text")
        self.assertFalse(self.panel.save_button.isEnabled())
        self.panel.set_mission(project(self.state, "another-project"))
        self.assertIsNone(self.panel.selected_id)
        self.assertEqual(self.panel.notes.toPlainText(), "")
        self.panel.set_mission(self.mission)
        self.assertEqual(self.panel.selected_id, record["id"])
        self.panel.set_mission(None)
        self.assertIsNone(self.panel.selected_id)
        self.assertFalse(self.panel.create_button.isEnabled())

    def test_delete_requires_confirmation(self):
        record = self.create("Temporary")
        for approve in (False, True):
            def choose():
                dialog = self.app.activeModalWidget()
                if approve:
                    button = next(b for b in dialog.buttons() if b.text() == "Delete workspace")
                else:
                    button = dialog.button(W.QMessageBox.Cancel)
                button.click()

            C.QTimer.singleShot(0, choose)
            self.panel.delete_button.click()
            if not approve:
                self.assertEqual(workspaces.get(self.mission, record["id"]), record)
        self.assertEqual(workspaces.list_workspaces(self.mission), [])
        self.assertIsNone(self.panel.selected_id)

    def test_refresh_scopes_tasks_preserves_selections_and_does_not_read_notes(self):
        first = self.create("First")
        second = self.create("Second")
        self.panel.notes.setPlainText("Local edit")
        a, b, c = ("a" * 24, "b" * 24, "c" * 24)
        tasks = [dict(id=a, state="running", title="<b>Title</b>", workspace_id=second["id"]),
                 dict(id=b, state="running", workspace_id=first["id"]), dict(id=c, state="running")]
        opened = QSignalSpy(self.panel.open_task)
        with patch.object(workspaces, "list_workspaces", side_effect=AssertionError("disk read")):
            self.panel.set_tasks(tasks)
            self.panel.session_list.setCurrentRow(0)
            item = self.panel.session_list.currentItem()
            self.panel.set_tasks(tasks)
            self.assertIs(self.panel.session_list.currentItem(), item)
        self.assertEqual(self.panel.session_list.count(), 1)
        self.assertEqual(item.text(), "<b>Title</b>")
        self.assertEqual(self.panel.notes.toPlainText(), "Local edit")
        self.panel.session_list.setFocus()
        QTest.keyClick(self.panel.session_list, Qt.Key_Return)
        self.assertEqual(list(opened.at(0)), [a])
        for signal_name in ("new_agent", "new_fleet", "new_workflow"):
            spy = QSignalSpy(getattr(self.panel, signal_name))
            getattr(self.panel, signal_name.removeprefix("new_") + "_button").click()
            self.assertEqual(list(spy.at(0)), [second["id"]])
        self.panel.workspace_list.setCurrentRow(0)
        self.assertEqual(self.panel.selected_id, first["id"])
        self.assertEqual(self.panel.session_list.item(0).data(Qt.UserRole), b)
        self.panel.workspace_list.setCurrentRow(1)
        self.assertEqual(self.panel.notes.toPlainText(), "Local edit")

    def test_restores_selected_workspace_and_session_after_switch_and_reopen(self):
        first = self.create("First")
        second = self.create("Second")
        a, b, c = ("a" * 24, "b" * 24, "c" * 24)
        tasks = [dict(id=a, state="running", workspace_id=first["id"]),
                 dict(id=b, state="running", workspace_id=second["id"]),
                 dict(id=c, state="running", workspace_id=second["id"])]
        self.panel.set_tasks(tasks)
        self.panel.workspace_list.setCurrentRow(0)
        self.panel.session_list.setCurrentRow(0)
        self.panel.workspace_list.setCurrentRow(1)
        self.panel.session_list.setCurrentRow(1)
        self.panel.set_mission(project(self.state, "another-project"))
        self.panel.set_mission(self.mission)
        self.panel.set_tasks(tasks)
        self.assertEqual(self.panel.selected_id, second["id"])
        self.assertEqual(self.panel.session_list.currentItem().data(Qt.UserRole), c)

        reopened = WorkspacesPanel()
        self.addCleanup(reopened.deleteLater)
        self.addCleanup(reopened.close)
        opened = QSignalSpy(reopened.open_task)
        reopened.set_mission(self.mission)
        reopened.set_tasks(tasks)
        reopened.show()
        self.app.processEvents()
        self.assertEqual(reopened.selected_id, second["id"])
        self.assertEqual(reopened.session_list.currentItem().data(Qt.UserRole), c)
        reopened.workspace_list.setCurrentRow(0)
        self.assertEqual(reopened.session_list.currentItem().data(Qt.UserRole), a)
        reopened.workspace_list.setCurrentRow(1)
        reopened.set_tasks(tasks[:2])
        self.assertIsNone(reopened.session_list.currentItem())
        self.assertFalse(reopened.open_button.isEnabled())
        self.assertEqual(opened.count(), 0)

    def test_stale_notes_survive_reload_and_deleted_workspace_can_be_discarded(self):
        record = self.create("Shared")
        self.panel.notes.setPlainText("Local draft")
        current = workspaces.save_memory(self.mission, record["id"], "Different saved version", record["revision"])
        self.panel.save_button.click()
        self.assertIn("changed", self.panel.edit_notice.text())
        self.panel.reload()
        self.assertFalse(self.panel.save_button.isEnabled())
        self.assertEqual(self.panel.notes.toPlainText(), "Local draft")
        workspaces.delete(self.mission, record["id"], current["revision"])
        self.panel.reload()
        self.assertEqual(self.panel.notes.toPlainText(), "Local draft")
        self.assertFalse(self.panel.agent_button.isEnabled())
        self.panel.discard_button.click()
        self.assertIsNone(self.panel.selected_id)

    def test_narrow_keyboard_layout_and_utf8_limit(self):
        self.create("Workspace")
        self.panel.resize(315, 260)
        self.app.processEvents()
        self.assertEqual(self.panel.columns.direction(), W.QBoxLayout.TopToBottom)
        self.assertEqual(self.panel.launches.direction(), W.QBoxLayout.TopToBottom)
        self.assertLessEqual(self.panel.main.width(), self.panel.scroll.viewport().width())
        self.panel.notes.setFocus()
        self.app.processEvents()
        self.assertTrue(self.panel.notes.visibleRegion().boundingRect().height())
        QTest.keyClick(self.panel.notes, Qt.Key_Tab)
        self.assertIsNot(self.app.focusWidget(), self.panel.notes)
        self.panel.notes.setPlainText("🦊" * 1025)
        self.assertFalse(self.panel.save_button.isEnabled())
        self.panel.notes.setPlainText("🦊" * 1024)
        self.assertTrue(self.panel.save_button.isEnabled())
