"""Offscreen Agents hub coverage for navigation, task refresh and narrow layouts."""

import os
import unittest

from tests.qt_cleanup import close_window

try:
    from PySide6 import QtWidgets as W
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QSignalSpy, QTest
    from kazeni.agents_hub import AgentsHub, ChoiceGrid
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    AgentsHub = None


@unittest.skipIf(AgentsHub is None, "PySide6 is not installed")
class AgentsHubTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from kazeni.mission_ui import application
        cls.app = application()

    def setUp(self):
        self.hub = AgentsHub()
        self.hub.resize(900, 600)
        self.hub.show()
        self.addCleanup(close_window, self.hub)
        self.app.processEvents()

    def button(self, title):
        return next(button for button in self.hub.findChildren(W.QPushButton) if button.text() == title)

    def test_routes_emit_only_when_activated(self):
        commands = QSignalSpy(self.hub.command)
        sessions = QSignalSpy(self.hub.open_task)
        self.assertEqual(commands.count(), 0)
        routes = (
            ("Open setup guide", "setup"), ("Open T3 Code setup", "t3"),
            ("Open Solenta setup", "solenta"), ("Open Codex setup", "codex"),
            ("Open Claude Code setup", "claude"), ("New MCP session", "manual"),
            ("Review approvals", "approvals"), ("Open conversations", "command"),
            ("Local models", "local-models"), ("Shared models", "models"), ("Usage", "usage"), ("Quotas", "quotas"),
            ("Connect", "connect"), ("Workers", "workers"),
        )
        for index, (title, route) in enumerate(routes):
            button = self.button(title)
            button.setFocus()
            QTest.keyClick(button, Qt.Key_Return)
            self.assertEqual(commands.at(index), [route])
        self.assertEqual(commands.count(), len(routes))
        self.assertEqual(sessions.count(), 0)

    def test_task_snapshot_refresh_preserves_row_and_focus(self):
        running = dict(id="one", title="Review <b>literal</b>", state="running",
                       pending_package="jq", delegation=dict(id="follow-up", prompt="Review"))
        queued = dict(id="two", title="Queued task", state="queued")
        closed = dict(id="three", title="Old task", state="closed")
        commands = QSignalSpy(self.hub.command)
        sessions = QSignalSpy(self.hub.open_task)

        self.hub.set_tasks([running, queued, closed])
        self.assertEqual(self.hub._summary.text(), "1 active · 1 queued · 2 awaiting approval")
        self.assertEqual(list(self.hub._rows), ["one", "two"])
        row = self.hub._rows["one"]
        self.assertEqual(row.title.textFormat(), Qt.PlainText)
        self.assertEqual(row.title.full, running["title"])
        row.button.setFocus()

        self.hub.set_tasks([dict(running, pending_package=None, delegation=None), queued])
        self.assertIs(self.hub._rows["one"], row)
        self.assertTrue(row.button.hasFocus())
        self.assertEqual(row.state.text(), "Running")
        self.assertEqual(self.hub._summary.text(), "1 active · 1 queued · 0 awaiting approval")
        QTest.keyClick(row.button, Qt.Key_Space)
        self.assertEqual(sessions.at(0), ["one"])
        self.assertEqual(commands.count(), 0)

        self.hub.set_tasks([])
        self.assertFalse(row.isVisible())
        self.assertEqual(self.hub._summary.text(), "0 active · 0 queued · 0 awaiting approval")

    def test_choices_reflow_and_keyboard_focus_scrolls(self):
        choices = self.hub.findChild(ChoiceGrid)
        self.assertEqual(choices.columns, 2)
        self.hub.set_tasks([dict(id="long", title="W" * 120, state="running")])
        self.hub.resize(320, 420)
        self.app.processEvents()
        self.app.processEvents()
        self.assertEqual(choices.columns, 1)
        self.assertEqual(self.hub.scroll.horizontalScrollBar().maximum(), 0)
        last = self.button("Workers")
        last.setFocus()
        self.assertGreater(self.hub.scroll.verticalScrollBar().value(), 0)
        self.assertTrue(self.hub.scroll.viewport().rect().contains(
            last.mapTo(self.hub.scroll.viewport(), last.rect().center())
        ))
