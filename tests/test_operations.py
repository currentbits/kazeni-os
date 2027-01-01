from pathlib import Path
from types import SimpleNamespace
import unittest

try:
    from PySide6 import QtWidgets as W
    from kazeni.operations import OperationsDialog, operations
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    W = None


@unittest.skipIf(W is None, "PySide6 unavailable")
class OperationsTest(unittest.TestCase):
    def setUp(self):
        self.tasks = [
            {"id": "lead", "state": "queued", "title": "Fleet lead", "children": ["ask", "done"]},
            {"id": "done", "state": "closed", "outcome": "success", "parent_id": "lead"},
            {"id": "ask", "state": "running", "title": "Design", "parent_id": "lead",
             "agent": {"state": "question", "conversation": True, "question": "<b>Which format?</b>"}},
            {"id": "approve", "state": "running", "title": "Backend", "pending_package": "ripgrep"},
            {"id": "pending", "state": "queued", "title": "Tests", "waiting": "Waiting for memory"},
            {"id": "running", "state": "running", "title": "Documentation",
             "agent": {"state": "thinking", "step": 2, "limit": 4}},
        ]
        self.runs = [{"id": "ci", "state": "failed", "workflow": {"name": "Build"},
                      "jobs": {"unit": {"state": "failed", "error": "assertion"}}}]

    def test_orders_attention_and_preserves_destinations(self):
        rows = operations(self.tasks, self.runs, {"active": 4, "limit": 4})
        self.assertEqual([row.group for row in rows], [
            "Needs you", "Needs you", "CI failures", "Waiting", "Waiting", "Active", "Fleet progress"
        ])
        self.assertEqual([(row.route, row.target) for row in rows[:3]], [
            ("navigate", "approvals"), ("session", "ask"), ("run", "ci")])
        self.assertIn("4 of 4 in use", rows[3].detail)
        self.assertIn("Waiting for memory", rows[4].detail)
        self.assertIn("Step 2 of 4", rows[5].detail)
        self.assertIn("1 of 2 assignments finished", rows[6].detail)

    def test_ci_waiting_and_run_level_errors(self):
        rows = operations([], [
            {"id": "waiting", "state": "running", "jobs": {"unit": {"state": "pending", "waiting": "No slot"}}},
            {"id": "error", "state": "failed", "error": "Coordinator stopped", "jobs": {}},
        ], {})
        self.assertEqual([(row.group, row.target) for row in rows],
                         [("CI failures", "error"), ("Waiting", "waiting")])
        self.assertIn("No slot", rows[1].detail)

    def test_live_queue_explains_agent_and_ci_admission(self):
        tasks = [self.tasks[4]]
        runs = [{"id": "build", "state": "running",
                 "jobs": {"unit": {"state": "queued", "task_id": "job", "waiting": "Old reason"}}}]
        queue = {"queued": 3, "waiting": [
            {"task": "pending", "position": 2, "waited": 45, "protected": False,
             "reason": "Waiting for host memory pressure to ease"},
            {"task": "job", "position": 3, "waited": 5, "protected": False, "reason": None},
        ]}
        agent, ci = operations(tasks, runs, {}, queue)
        self.assertIn("#2 of 3", agent.detail)
        self.assertIn("Waiting for host memory pressure to ease", agent.detail)
        self.assertIn("#3 of 3", ci.detail)
        self.assertIn("Ready on the next admission check", ci.detail)

    def test_filter_refresh_and_navigation(self):
        app = W.QApplication.instance() or W.QApplication([])
        parent = W.QWidget()
        parent.tasks = {task["id"]: task for task in self.tasks}
        dialog = OperationsDialog(parent, SimpleNamespace(repo=Path("/project")))
        dialog._refresh()
        first = dialog.table.topLevelItem(0)
        dialog._refresh()
        self.assertIs(dialog.table.topLevelItem(0), first)
        dialog.search.setText("Which format")
        self.assertEqual(dialog.table.topLevelItemCount(), 1)
        self.assertEqual(dialog.detail.text(), "<b>Which format?</b>")
        dialog.clear.click()
        self.assertEqual(dialog.table.topLevelItemCount(), 6)
        dialog.filter.setCurrentText("Waiting")
        self.assertEqual(dialog.table.topLevelItemCount(), 2)
        opened = []
        dialog.open_session.connect(opened.append)
        dialog.table.setCurrentItem(dialog.table.topLevelItem(1))
        dialog.action.click()
        self.assertEqual(opened, ["pending"])
        dialog.deleteLater()
        app.processEvents()
