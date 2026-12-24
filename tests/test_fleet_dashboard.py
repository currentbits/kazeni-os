"""Fleet dashboard consent, routing and state display."""
import os
from pathlib import Path
from threading import Event
import time
import unittest
from unittest.mock import patch

from kazeni import agent_dispatch, worker_health, workers

try:
    from PySide6 import QtWidgets as W
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from kazeni.fleet_dashboard import FleetDashboard
    from kazeni.mission_ui import application
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    W = None


TARGET = dict(name="builder", kind="worker", fingerprint="a" * 64,
              endpoint=("100.64.1.1", 9457, False), address="100.64.1.1:9457")
CAPACITY = dict(active=1, limit=3, available=2, cpus=8, reserved_cpus=2, available_mib=8192)


class FleetReader:
    repo = Path("/project/notes")

    def resources(self):
        return CAPACITY.copy()

    def tasks(self):
        return [dict(id="0" * 24, title="Local session", mode="coding", state="running")]


@unittest.skipIf(W is None, "Install PySide6 to run Mission Control")
class FleetDashboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        self.rows = [TARGET]
        self.record = dict(id="1" * 32, title="Remote session", state="running",
                           worker="builder", fingerprint=TARGET["fingerprint"], endpoint=list(TARGET["endpoint"]))
        self.enterContext(patch.object(workers, "registrations", side_effect=lambda _: self.rows))
        self.enterContext(patch.object(agent_dispatch, "records", return_value=[self.record]))
        self.status = self.enterContext(patch.object(agent_dispatch, "status"))
        self.probe = self.enterContext(patch.object(workers, "remote_status", return_value={"resources": CAPACITY}))
        self.dashboard = FleetDashboard(None, FleetReader())
        self.addCleanup(self.dashboard.close)
        self.dashboard.show()
        self.settle()

    def until(self, condition):
        for _ in range(150):
            QTest.qWait(20)
            if condition():
                return
        self.fail("Fleet dashboard did not finish its update")

    def settle(self):
        self.until(lambda: self.dashboard.job is None)

    def test_opening_is_local_then_refresh_checks_current_registration(self):
        view = self.dashboard
        self.probe.assert_not_called()
        self.status.assert_not_called()
        self.assertEqual(view.sessions.topLevelItemCount(), 2)
        self.assertEqual(view.workers.topLevelItem(1).text(6), "Unchecked")

        view.refresh_button.click()
        self.settle()
        item = view.workers.topLevelItem(1)
        self.assertEqual(item.text(6), "Online")
        self.assertIn("2 free", item.text(1))
        self.assertEqual(item.text(2), "2/8")
        self.assertEqual(item.text(3), "8.0 GiB")
        self.assertTrue(item.text(4).endswith(" ms"))
        self.status.assert_called_once()
        self.assertFalse(view.timer.isActive())

        view.checks[workers.target_key(TARGET)] = worker_health.Check(
            "Online", time.time() - worker_health.STALE_AFTER - 1, CAPACITY)
        view.age_checks()
        self.assertTrue(view.workers.topLevelItem(1).text(6).startswith("Stale ·"))
        self.probe.side_effect = OSError("Unreachable")
        view.refresh_button.click()
        self.settle()
        self.assertTrue(view.workers.topLevelItem(1).text(6).startswith("Offline ·"))

    def test_monitoring_ignores_replaced_registration_until_explicit_refresh(self):
        view = self.dashboard
        view.monitor.setChecked(True)
        self.settle()
        self.assertTrue(view.timer.isActive())
        self.assertEqual(self.probe.call_count, 1)
        view.timer.timeout.emit()
        self.settle()
        self.assertEqual(self.probe.call_count, 2)

        self.rows = [dict(TARGET, fingerprint="b" * 64)]
        view.age_checks()
        self.assertTrue("changed" in view.sessions.topLevelItem(1).text(3))
        self.assertEqual(view.workers.topLevelItem(1).text(6), "Unchecked")
        view.timer.timeout.emit()
        self.settle()
        self.assertEqual(self.probe.call_count, 2)

        view.refresh_button.click()
        self.settle()
        self.assertEqual(view.workers.topLevelItem(1).text(6), "Online")
        self.assertEqual(self.status.call_count, 2)
        self.rows = []
        view.age_checks()
        self.assertEqual(view.workers.topLevelItemCount(), 1)
        view.close()
        self.assertFalse(view.timer.isActive())
        self.assertFalse(view.monitor.isChecked())

    def test_closing_while_probe_is_in_progress_skips_dispatch_checks(self):
        view = self.dashboard
        started, release = Event(), Event()

        def probe(*_):
            started.set()
            release.wait(5)
            return {"resources": CAPACITY}

        self.probe.side_effect = probe
        view.monitor.setChecked(True)
        try:
            self.until(started.is_set)
            self.assertTrue(view.isVisible())
            QTest.keyClick(view, Qt.Key.Key_Escape)
            self.assertFalse(view.isVisible())
        finally:
            release.set()
        self.settle()
        self.status.assert_not_called()

    def test_enter_opens_the_selected_dispatch(self):
        view = self.dashboard
        routed = []
        view.open_remote.connect(routed.append)
        view.sessions.setCurrentItem(view.sessions.topLevelItem(1))
        view.sessions.setFocus()
        QTest.keyClick(view.sessions, Qt.Key.Key_Return)
        self.assertEqual(routed, [self.record["id"]])
        self.assertFalse(view.isVisible())


class WorkerPollTests(unittest.TestCase):
    def test_status_checks_stay_bound_to_registered_dispatch_and_read_only(self):
        record = dict(id="1" * 32, title="Remote session", state="running",
                      worker="builder", fingerprint=TARGET["fingerprint"], endpoint=list(TARGET["endpoint"]))
        during_refresh = []

        def status(owner, dispatch_id, *, call):
            during_refresh.append(dispatch_id)
            call(owner, "builder", {"op": "agent_abandon"}, expected_fingerprint=TARGET["fingerprint"],
                 expected_address=TARGET["endpoint"])

        with (patch.object(workers, "remote_status", return_value={"resources": CAPACITY}),
              patch.object(agent_dispatch, "status", side_effect=status),
              patch("kazeni.peers.call") as network):
            result = worker_health.poll(FleetReader(), {"builder": TARGET},
                                        [record, dict(record, id="2" * 32, state="unknown"),
                                         dict(record, id="3" * 32, fingerprint="b" * 64)], Event())
        self.assertEqual(during_refresh, [record["id"]])
        self.assertIn("reconcile", result[0][2][record["id"]])
        network.assert_not_called()
