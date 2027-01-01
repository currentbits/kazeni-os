"""Orchestration keeps conversation, capture, and review scoped to the selection."""
import os
import time
import unittest
from unittest.mock import patch

from tests.qt_cleanup import delete_widget
from tests.test_studio_agents import Project, StudioDialog

if StudioDialog is not None:
    from PySide6 import QtCore as C, QtGui as G
    from PySide6.QtTest import QTest

    from kazeni.mission_ui import Window, application

PATCH = b"""diff --git a/hello b/hello
--- a/hello
+++ b/hello
@@ -1 +1 @@
-private greeting
+updated greeting
"""


@unittest.skipIf(StudioDialog is None, "PySide6 is not installed")
class OrchestrationTests(Project):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        super().setUp()
        self.window = Window(self.mission)
        self.window.timer.stop()
        self.dialog = StudioDialog(self.window, self.mission)
        self.addCleanup(delete_widget, self.window)
        self.addCleanup(self.dialog.deleteLater)
        self.addCleanup(self.dialog.shutdown)
        self.view = self.dialog.orchestration
        self.first = self.task("a", "Release notes")
        self.second = self.task("b", "Audit source")

    def task(self, letter, title, *, state="running", outcome=None):
        return dict(id=letter * 24, mode="coding", title=title, commit=self.commit, state=state,
                    outcome=outcome, vm_pid=102, started_at=time.time() - 2,
                    agent=dict(conversation=True, reply_id=f"turn-{letter}", prompt=f"Work on {title}",
                               state="question" if state == "running" else "finished", model="demo",
                               provider="local", step=1, limit=4,
                               events=[dict(kind="question", text="<b>Ready?</b>")]))

    def publish(self, *tasks):
        self.window.tasks = {task["id"]: task for task in tasks}
        self.dialog.update_tasks(tasks)

    def test_select_search_and_send_keep_drafts_bound_to_session(self):
        self.publish(self.first, self.second)
        self.dialog.show_orchestration(self.first["id"])
        self.assertEqual(self.dialog.tabs.currentIndex(), 8)
        self.assertIn("<b>Ready?</b>", self.view.chat.thread.toPlainText())
        self.view.chat.entry.setPlainText("Draft for release notes")
        self.view.search.setText("audit")
        self.assertEqual(self.view.current, self.second["id"])
        self.assertEqual(self.view.chat.entry.toPlainText(), "")
        self.dialog.show_orchestration(self.first["id"])
        self.assertEqual(self.view.chat.entry.toPlainText(), "Draft for release notes")
        with patch.object(self.mission, "message_agent") as send:
            self.view.chat.send.click()
            self.view.chat.send.click()
        send.assert_called_once_with(self.first["id"], "turn-a", "Draft for release notes")

    def test_review_uses_export_and_returns_to_existing_actions_with_dirty_editor(self):
        complete = self.task("c", "Complete", state="closed", outcome="success")
        self.dialog.open_path("hello")
        self.dialog.editor.insertPlainText("unsaved ")
        with patch.object(self.mission, "patch", return_value=PATCH) as read:
            self.publish(complete)
            read.assert_not_called()
            self.dialog.show_orchestration(complete["id"])
            self.assertEqual(self.view.review.files[0].path, "hello")
            self.view.open_review.click()
            self.assertIs(self.dialog.tabs.currentWidget(), self.dialog.agents)
            self.assertIs(self.dialog.agents.views.currentWidget(), self.dialog.agents.review)
        self.assertEqual(self.dialog.dirty_paths(), ["hello"])
        self.assertEqual((self.repo / "hello").read_text(), "private greeting\n")

    def test_live_preview_stops_on_pause_and_tab_change(self):
        image = G.QImage(64, 32, G.QImage.Format_RGB32)
        image.fill(G.QColor("#92d8bd"))
        data = C.QBuffer()
        data.open(C.QIODevice.WriteOnly)
        self.assertTrue(image.save(data, "PNG"))
        self.publish(self.first, self.second)
        with patch.object(self.mission, "live_preview", return_value=(time.time(), bytes(data.data()))) as capture:
            self.dialog.show()
            self.dialog.activateWindow()
            # Capture only starts in the active window. Verify that prerequisite
            # before measuring how long it takes to deliver the first frame.
            self.assertTrue(QTest.qWaitForWindowActive(self.dialog))
            self.dialog.show_orchestration(self.first["id"])
            until = time.monotonic() + 2
            while self.view.preview.image.isNull() and time.monotonic() < until:
                QTest.qWait(20)
            self.assertEqual(self.view.preview.image.size(), image.size())
            self.assertEqual(capture.call_args.args[0], self.first["id"])
            self.view.pause.click()
            self.assertFalse(self.view.timer.isActive())
            self.view.poll_preview()
            capture.assert_called_once()
            self.dialog.show_orchestration(self.second["id"])
            self.assertTrue(self.view.preview.image.isNull())
            self.view.pause.click()
            self.assertTrue(self.view.timer.isActive())
            self.dialog.open_home()
            self.assertFalse(self.view.timer.isActive())
            C.QThreadPool.globalInstance().waitForDone(2000)
            self.app.processEvents()
            self.assertTrue(self.view.preview.image.isNull())

    def test_remote_dispatch_is_an_explicit_action(self):
        with patch.object(self.window, "show_agent_dispatch") as dispatch:
            self.dialog.show_orchestration()
            dispatch.assert_not_called()
            self.view.remote.click()
        dispatch.assert_called_once_with()
