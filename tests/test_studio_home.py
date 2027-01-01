"""Studio Home's project snapshot and navigation through Mission Control."""
import unittest
from unittest.mock import patch

from tests.qt_cleanup import close_window
from tests.test_studio import Repo, git
from kazeni.mission import Mission

try:
    from PySide6 import QtCore as C, QtTest as T, QtWidgets as W
    from kazeni.mission_ui import Window, application
    from kazeni.studio import StudioDialog
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    StudioDialog = None


@unittest.skipIf(StudioDialog is None, "PySide6 unavailable")
class HomeTests(Repo):
    @classmethod
    def setUpClass(cls):
        cls.app = application()

    def setUp(self):
        super().setUp()
        git(self.repo, "branch", "-M", "studio-home")
        self.mission = Mission(self.repo, state_dir=self.root / "state")
        self.window = Window(self.mission)
        self.window.timer.stop()
        self.addCleanup(close_window, self.window)
        self.plan = self.enterContext(patch.object(self.window, "studio_plan", create=True))
        self.profiles = self.enterContext(patch.object(self.window, "studio_profiles", create=True))
        self.studio = self.window.studio = StudioDialog(self.window, self.mission)
        self.addCleanup(self.studio.deleteLater)
        self.home = self.studio.home

    def show(self):
        self.studio.show()
        self.studio.activateWindow()
        T.QTest.qWaitForWindowActive(self.studio)

    def button(self, name):
        return next(button for button in self.home.findChildren(W.QPushButton)
                    if (button.accessibleName() or button.text()) == name)

    def test_project_snapshot_and_keyboard_navigation(self):
        self.show()
        self.assertIs(self.studio.tabs.currentWidget(), self.home)
        self.assertEqual(self.studio.size(), C.QSize(1160, 735))
        self.assertEqual(self.home.branch.full, "studio-home")
        self.assertEqual(len(self.home.commit.full), 12)
        self.assertEqual(self.home.changes.text(), "Clean working tree")
        (self.repo / "README.md").write_text("Edited\n")
        self.studio.refresh_all()
        self.assertEqual(self.home.changes.text(), "1 changed file")
        T.QTest.keyClick(self.studio, C.Qt.Key_1, C.Qt.ControlModifier)
        self.assertEqual(self.studio.tabs.currentIndex(), 0)
        T.QTest.keyClick(self.studio, C.Qt.Key_0, C.Qt.ControlModifier)
        self.assertIs(self.studio.tabs.currentWidget(), self.home)
        self.button("Git").click()
        self.assertIs(self.studio.tabs.currentWidget(), self.studio.git)

    def test_actions_use_mission_control_handlers(self):
        self.home.start.click()
        self.button("Agent profiles…").click()
        self.plan.assert_called_once_with(self.studio)
        self.profiles.assert_called_once_with(self.studio)
        with patch.object(self.window, "edit_workflow") as editor:
            self.button("Workflows").click()
        editor.assert_called_once_with(self.studio.workspace_id)

    def test_recent_sessions_and_live_attention(self):
        question = dict(id="a"*24, title="Review <b>checkout</b>", mode="coding", state="running", commit="a"*40,
                        created_at=100.25, agent=dict(conversation=True, reply_id="turn",
                        state="question", prompt="Look at this", provider="local", model="demo", step=1,
                        limit=4, events=[dict(kind="question", text="<b>Confirm?</b>")]))
        approval = dict(id="b"*24, title="Install optional tools", mode="coding", state="running",
                        pending_package="tree", request_id="tools", created_at=100.5)
        closed = dict(approval, id="c"*24, state="closed", created_at=99)
        self.window.tasks = {task["id"]: task for task in (question, closed, approval)}
        self.studio.update_tasks(list(self.window.tasks.values()))
        self.assertEqual([row.target for row in self.home.recent.rows], [approval["id"], question["id"], closed["id"]])
        self.assertEqual(self.home.attention.heading.text(), "Needs attention · 2")
        self.assertEqual(self.home.attention.rows[0].title, "Install tree")
        self.assertEqual(self.home.attention.rows[1].detail, "<b>Confirm?</b>")
        self.home.attention.slots[1][-1].click()
        self.assertIs(self.studio.tabs.currentWidget(), self.studio.agents)
        self.assertIs(self.studio.agents.views.currentWidget(), self.studio.agents.chat)
        self.assertEqual(self.studio.agents.current, question["id"])
        self.studio.open_home()
        with patch.object(self.window, "show_approvals") as inbox:
            self.home.attention.slots[0][-1].click()
            self.app.processEvents()
        inbox.assert_called_once_with()

    def test_restored_file_takes_precedence(self):
        from kazeni import workspaces
        space = workspaces.create(self.mission, "Native studio")["id"]
        workspaces.select(self.mission, space)
        original = StudioDialog(self.window, self.mission)
        self.addCleanup(original.deleteLater)
        self.assertTrue(original.open_path("README.md"))
        original.reject()
        restored = StudioDialog(self.window, self.mission)
        self.addCleanup(restored.deleteLater)
        self.assertEqual(restored.path, "README.md")
        self.assertEqual(restored.tabs.currentIndex(), 0)
