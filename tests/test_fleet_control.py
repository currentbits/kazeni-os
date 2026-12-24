"""Fleet Control uses local metadata and preserves the existing launch routes."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kazeni import agent_dispatch, worker_health, workers

try:
    from PySide6 import QtWidgets as W
    from PySide6.QtTest import QTest
    from kazeni.fleet_dashboard import FleetDashboard
    from kazeni.mission_ui import application
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    W = None


CAPACITY = dict(active=1, limit=3, available=2, cpus=8, reserved_cpus=2, available_mib=8192)
TARGET = dict(name="builder", kind="worker", fingerprint="a" * 64,
              endpoint=("100.64.1.1", 9457, False), address="100.64.1.1:9457")


@unittest.skipIf(W is None, "Install PySide6 to run Mission Control")
class FleetControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.directory = directory
        self.tasks = []
        self.registrations = []
        self.reader = SimpleNamespace(repo=Path("/project/notes"), _owner=SimpleNamespace(tasks=directory),
                                      tasks=lambda: list(self.tasks), resources=CAPACITY.copy)
        self.enterContext(patch.object(workers, "registrations", side_effect=lambda _: list(self.registrations)))
        self.enterContext(patch.object(agent_dispatch, "records", return_value=[]))
        self.probe = self.enterContext(patch.object(workers, "remote_status", return_value={"resources": CAPACITY}))
        self.view = FleetDashboard(None, self.reader)
        self.control = self.view.control
        self.addCleanup(self.view.close)

    def settle(self):
        for _ in range(150):
            QTest.qWait(20)
            if self.view.job is None:
                return
        self.fail("Fleet dashboard did not finish its update")

    def metrics(self):
        return [label.text() for _, label in self.control.cards]

    def test_control_is_default_and_routes_workspace_sync_from_empty_state(self):
        commands = []
        self.view.command_requested.connect(commands.append)
        self.view.resize(720, 550)
        self.view.show()
        self.settle()
        self.assertIs(self.view.views.currentWidget(), self.control)
        self.assertEqual(self.metrics(), ["0", "0", "0 / 0", "2"])
        self.assertTrue(self.control.attention.empty.isVisible())
        self.assertTrue(self.control.ci.empty.isVisible())
        self.assertFalse(self.control.wide)
        self.assertGreater(self.control.verticalScrollBar().maximum(), 0)
        shortcut = next(widget for widget in self.control.findChildren(W.QPushButton)
                        if widget.text() == "Workspace sync…")
        shortcut.click()
        self.assertEqual(commands, ["workspace-sync"])
        self.assertFalse(self.view.isVisible())
        self.probe.assert_not_called()

    def test_populated_control_shares_snapshots_and_excludes_stale_capacity(self):
        now = time.time()
        self.registrations.append(TARGET)
        self.tasks.extend([
            dict(id="1" * 24, title="Awaiting review", state="running", agent={"state": "question"}),
            dict(id="2" * 24, title="Building docs", state="running"),
        ])
        workflow_id = "a" * 32
        directory = self.directory / "remote-workflow"
        directory.mkdir()
        (directory / f"{workflow_id}.json").write_text(json.dumps(dict(
            id=workflow_id, title="Review sequence", current=1, updated_at=now,
            stages=[dict(state="finished"), dict(state="held", title="Review", worker="builder",
                                                  prompt="private task prompt", updated_at=now)],
        )))
        run_id = "b" * 24
        run = self.directory / "runs" / run_id
        run.mkdir(parents=True)
        (run / "status.json").write_text(json.dumps(
            dict(id=run_id, state="failed", created_at=now - 20, closed_at=now)))
        self.view.show()
        self.settle()

        self.assertEqual(self.metrics(), ["1", "2", "0 / 1", "2"])
        self.assertEqual(self.control.attention.entries[0].title, "Awaiting review")
        self.assertEqual(self.control.live.entries[0].title, "Building docs")
        self.assertIn("Stage 2 of 2", self.control.stages.entries[0].detail)
        self.assertEqual(self.control.stages.entries[0].target, ("workflow", workflow_id))
        self.assertNotIn("private task prompt", repr(self.control.stages.entries))
        self.assertIn("1 flagged", self.control.ci.entries[0].title)
        self.assertIn("Failed", self.control.ci.entries[0].detail)
        self.probe.assert_not_called()

        self.view.refresh_button.click()
        self.settle()
        self.assertEqual(self.metrics(), ["1", "2", "1 / 1", "4"])
        self.view.checks[workers.target_key(TARGET)] = worker_health.Check("Online", now - 61, CAPACITY)
        self.view.age_checks()
        self.assertEqual(self.metrics(), ["1", "2", "0 / 1", "2"])
        self.assertIn("Stale", self.control.workers.entries[0].detail)
        self.assertNotIn("2 free", self.control.workers.entries[0].detail)

        routed = []
        self.view.open_local.connect(routed.append)
        self.control.attention.present[0][3].click()
        self.assertEqual(routed, ["1" * 24])
