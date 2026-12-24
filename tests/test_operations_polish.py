"""Keyboard and empty-state checks for the native operations surfaces."""
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

try:
    from PySide6 import QtWidgets as W
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from kazeni.mission_ui import application
    from kazeni.operations import OperationsDialog
    from kazeni.workers_panel import WorkersPanel
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    W = None


@unittest.skipIf(W is None, "PySide6 unavailable")
class OperationsPolishTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def test_find_filter_reset_and_activate_from_keyboard(self):
        parent = W.QWidget()
        self.addCleanup(parent.deleteLater)
        parent.tasks = {
            "worker": {"id": "worker", "state": "running", "title": "Build image"},
            "wait": {"id": "wait", "state": "queued", "title": "Test image"},
        }
        dialog = OperationsDialog(parent, SimpleNamespace(repo=Path("/project")))
        self.addCleanup(dialog.deleteLater)
        with patch.object(dialog, "_refresh_storage"):
            dialog.show()
        self.addCleanup(dialog.close)
        self.app.processEvents()

        waiting = dialog.metrics[2]
        waiting.setFocus()
        QTest.keyClick(waiting, Qt.Key_Space)
        self.assertEqual(waiting.accessibleName(), "Waiting (1)")
        self.assertTrue(waiting.isChecked())
        self.assertEqual(dialog.table.topLevelItemCount(), 1)

        QTest.keyClick(dialog, Qt.Key_F, Qt.ControlModifier)
        self.assertTrue(dialog.search.hasFocus())
        QTest.keyClicks(dialog.search, "missing")
        self.assertEqual(dialog.empty_title.text(), "No matching activity")
        self.assertTrue(dialog.empty_title.isVisible())
        self.assertFalse(dialog.action.isVisible())

        dialog.clear.click()
        self.assertTrue(dialog.search.hasFocus())
        self.assertFalse(waiting.isChecked())
        self.assertEqual(dialog.table.topLevelItemCount(), 2)
        opened = []
        dialog.open_session.connect(opened.append)
        dialog.table.setFocus()
        QTest.keyClick(dialog.table, Qt.Key_Return)
        self.assertEqual(opened, ["wait"])

    def test_worker_dispatch_is_keyboard_accessible_without_peers(self):
        window = W.QMainWindow()
        window.show_agent_dispatch = Mock()
        panel = WorkersPanel()
        window.setCentralWidget(panel)
        window.resize(650, 540)
        window.show()
        self.addCleanup(window.close)
        self.app.processEvents()

        with patch("kazeni.workers_panel.workers.overview", return_value=panel.data):
            panel.set_mission(object())
        self.assertIs(panel.peers_view.currentWidget(), panel.no_peers)
        self.assertFalse(panel.probe_button.isEnabled())
        panel.dispatch_button.setFocus()
        QTest.keyClick(panel.dispatch_button, Qt.Key_Space)
        window.show_agent_dispatch.assert_called_once_with()
