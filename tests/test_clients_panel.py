"""Offscreen checks for guided external client setup."""
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from tests.qt_cleanup import close_window

try:
    from PySide6 import QtWidgets as W
except ImportError:
    W = None


@unittest.skipUnless(W, "PySide6 required")
class ClientGuidanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from kazeni.mission_ui import application
        cls.app = application()

    def test_setup_actions_follow_selected_client_on_small_page(self):
        from kazeni.clients_panel import ClientsPanel

        panel = ClientsPanel()
        self.addCleanup(close_window, panel)
        panel.resize(360, 280)
        panel.show()
        self.app.processEvents()
        scroll = panel.findChild(W.QScrollArea)
        self.assertEqual(panel.width(), 360)
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
        self.assertGreater(scroll.verticalScrollBar().maximum(), 0)
        self.assertIn("Open a project", panel.session_help.text())

        project = object()
        task = {"id": "session-123", "mode": "coding", "state": "running"}
        panel.set_tasks(project, [task])
        panel.select_client("solenta")
        scroll.ensureWidgetVisible(panel.connect_buttons["solenta"])
        self.assertTrue(panel.connect_buttons["solenta"].isVisible())
        self.assertFalse(panel.connect_buttons["t3"].isVisible())
        connections = []
        panel.connect_requested.connect(lambda *args: connections.append(args))
        panel.connect_buttons["solenta"].click()
        self.assertEqual(connections, [("session-123", "solenta")])
        for name in ("codex", "claude"):
            panel.select_client(name)
            self.app.processEvents()
            self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
            self.assertTrue(panel.connect_buttons[name].isVisible())
            panel.connect_buttons[name].click()
            self.assertEqual(connections[-1], ("session-123", name))

    def test_export_scope_and_local_handshake_are_separate_from_client_verification(self):
        from kazeni.clients_panel import Connect

        parent = W.QWidget()
        self.addCleanup(close_window, parent)
        parent.mission = SimpleNamespace(repo=Path("/projects/example"))
        task_id = "session-123"
        with patch("kazeni.clients_panel.clients.config", return_value="{}") as export:
            dialog = Connect(parent, None, task_id, "t3")
            self.addCleanup(close_window, dialog)
            export.assert_called_once_with(parent.mission, task_id, "t3", False, with_ci=False)
            self.assertIn("Settings → Tools", dialog.instructions.text())
            dialog.client.setCurrentIndex(dialog.client.findData("solenta"))
            self.assertIn("Settings → Skills & MCP", dialog.instructions.text())
            dialog.ci.setChecked(True)
            export.assert_called_with(parent.mission, task_id, "solenta", False, with_ci=True)
            dialog.input.setChecked(True)
            export.assert_called_with(parent.mission, task_id, "solenta", True, with_ci=True)

            dialog.checked(dialog.revision, "queued", "")
            self.assertIn("Local MCP handshake and tool scope verified", dialog.status.text())
            self.assertIn("External client verification is a separate step", dialog.status.text())
            self.assertIn("Wait for the VM", dialog.status.text())
            dialog.ci.setChecked(False)
            dialog.checked(dialog.revision - 1, "running", "")
            self.assertIn("Local MCP check pending", dialog.status.text())

            dialog.client.setCurrentIndex(dialog.client.findData("codex"))
            self.assertIn("TOML", dialog.save_button.text())
            self.assertIn("config.toml", dialog.instructions.text())
            dialog.client.setCurrentIndex(dialog.client.findData("claude"))
            self.assertIn("JSON", dialog.save_button.text())
            self.assertIn("--strict-mcp-config", dialog.instructions.text())
            dialog.resize(360, 300)
            dialog.show()
            self.app.processEvents()
            scroll = dialog.findChild(W.QScrollArea)
            self.assertEqual(dialog.width(), 360)
            self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
            self.assertGreater(scroll.verticalScrollBar().maximum(), 0)
            self.assertTrue(dialog.copy_button.isVisible())
            for key in ("codex", "solenta", "t3"):
                dialog.client.setCurrentIndex(dialog.client.findData(key))
                self.app.processEvents()
                self.assertEqual(scroll.horizontalScrollBar().maximum(), 0, key)
