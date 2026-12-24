"""Fleet topology layout, status updates and existing session routes."""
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
    from kazeni.fleet_topology import LOCAL_HOST, RECENT_PER_HOST, recent_handoffs
    from kazeni.mission_ui import application
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    W = None


WORKER = dict(name="builder", kind="worker", fingerprint="a" * 64,
              endpoint=("100.64.1.1", 9457, False), address="100.64.1.1:9457")
CAPACITY = dict(active=1, limit=3, available=2, cpus=8, reserved_cpus=2, available_mib=8192,
                gpu=dict(count=2, vram_mib=16384))


def task(key, title, **fields):
    return dict(dict(id=key, title=title, state="running", mode="coding"), **fields)


class Reader:
    repo = Path("/project/notes")

    def __init__(self):
        self.items = [task("live", "Local session")]

    def tasks(self):
        return list(self.items)

    def resources(self):
        return CAPACITY.copy()


@unittest.skipIf(W is None, "Install PySide6 to run Mission Control")
class FleetTopologyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        self.reader = Reader()
        self.registrations = [WORKER]
        self.dispatch = dict(id="dispatch", title="Remote session", state="running", worker="builder",
                             fingerprint=WORKER["fingerprint"], endpoint=list(WORKER["endpoint"]))
        self.enterContext(patch.object(workers, "registrations", side_effect=lambda _: self.registrations))
        self.dispatches = [self.dispatch]
        self.enterContext(patch.object(agent_dispatch, "records", side_effect=lambda _: list(self.dispatches)))
        self.enterContext(patch.object(agent_dispatch, "status"))
        self.probe = self.enterContext(patch.object(workers, "remote_status", return_value={"resources": CAPACITY}))
        self.view = FleetDashboard(None, self.reader)
        self.view.views.setCurrentWidget(self.view.topology)
        self.addCleanup(self.view.close)
        self.view.show()
        self.settle()
        self.topology = self.view.topology
        self.canvas = self.topology.canvas

    def until(self, condition):
        for _ in range(150):
            QTest.qWait(20)
            if condition():
                return
        self.fail("Fleet topology did not finish its update")

    def settle(self):
        self.until(lambda: self.view.job is None)

    def test_live_snapshots_and_network_opt_in(self):
        local = self.canvas.host_cards[LOCAL_HOST]
        remote_key = workers.target_key(WORKER)
        remote = self.canvas.host_cards[remote_key]
        local_session = self.canvas.session_cards["local", "live"]
        self.assertIn("2 GPUs · 16.0 GiB VRAM", local.host.metrics)
        self.assertEqual(remote.host.status, "Unchecked")
        local_session.setFocus()
        self.reader.items[0] = task("live", "Local session", state="queued")
        self.view.age_timer.timeout.emit()
        self.settle()
        self.probe.assert_not_called()
        self.assertIs(self.canvas.session_cards["local", "live"], local_session)
        self.assertTrue(local_session.hasFocus())
        self.assertEqual(local_session.session.status, "Queued")

        self.view.refresh_button.click()
        self.settle()
        self.probe.assert_called_once()
        self.assertIn("2 GPUs · 16.0 GiB VRAM", remote.host.metrics)
        self.assertTrue(remote.host.status.startswith("Online ·"))
        self.view.checks[remote_key] = worker_health.Check("Online", time.time() - 70, CAPACITY)
        self.view.age_checks()
        self.assertEqual(remote.host.status, "Stale")
        self.assertIn("2 GPUs · 16.0 GiB VRAM", remote.host.metrics)

    def test_due_network_round_waits_for_local_snapshot(self):
        self.view.monitor.setChecked(True)
        self.settle()
        self.assertTrue(self.view.timer.isActive())
        self.view.age_timer.timeout.emit()
        self.settle()
        self.assertTrue(self.view.timer.isActive())
        self.probe.assert_called_once()

        started, release = Event(), Event()

        def tasks():
            started.set()
            release.wait(5)
            return self.reader.items

        with patch.object(self.view.reader, "tasks", side_effect=tasks):
            self.view.age_timer.timeout.emit()
            try:
                self.until(started.is_set)
                self.view.timer.stop()
                self.view.timer.timeout.emit()
                self.probe.assert_called_once()
            finally:
                release.set()
            self.settle()
        self.assertEqual(self.probe.call_count, 2)
        self.assertTrue(self.view.timer.isActive())

    def test_replaced_registration_keeps_dispatch_separate_and_openable(self):
        replacement = dict(WORKER, fingerprint="b" * 64)
        self.registrations = [replacement]
        self.view.age_checks()
        remote = self.canvas.session_cards["remote", "dispatch"]
        self.assertIn("changed", remote.session.detail)
        self.assertNotEqual(remote.session.host, workers.target_key(replacement))
        self.assertEqual(self.canvas.host_cards[remote.session.host].host.kind, "Previous registration")
        self.assertEqual(self.canvas.host_cards[workers.target_key(replacement)].host.status, "Unchecked")
        self.probe.assert_not_called()
        route = []
        self.view.open_remote.connect(route.append)
        remote.setFocus()
        QTest.keyClick(remote, Qt.Key.Key_Return)
        self.assertEqual(route, ["dispatch"])
        self.assertFalse(self.view.isVisible())

    def test_narrow_layout_retains_open_sessions_and_routes_old_handoff_source(self):
        self.view.resize(720, 550)
        source = task("old", "Old source", state="closed", outcome="success", closed_at=1)
        recent = [task(str(i), f"Completed assignment {i}", state="closed", outcome="success", closed_at=i + 2)
                  for i in reversed(range(12))]
        self.reader.items[:] = [task("live", "Local session", restored_from="old"), *recent, source]
        self.view.age_timer.timeout.emit()
        self.settle()

        self.assertEqual(self.view.sessions.topLevelItemCount(), 15)
        local = [node for node in self.canvas.session_cards.values() if node.session.host == LOCAL_HOST]
        self.assertEqual(len(local), 1 + RECENT_PER_HOST)
        self.assertNotIn(("local", "old"), self.canvas.session_cards)
        for node in local:
            self.assertLess(node.geometry().right(), self.canvas.width())
        self.assertGreater(self.topology.scroll.verticalScrollBar().maximum(), 0)
        self.topology.jump.click()
        link, = self.canvas.handoffs
        _, from_card, to_card = self.canvas.handoff_cards[link]
        self.assertEqual(link.kind, "Patch restore")
        self.assertEqual(from_card.session.key, ("local", "old"))
        self.assertEqual(to_card.session.key, ("local", "live"))
        self.assertTrue(from_card.hasFocus())
        route = []
        self.view.open_local.connect(route.append)
        QTest.keyClick(from_card, Qt.Key.Key_Space)
        self.assertEqual(route, ["old"])

    def test_handoffs_follow_saved_fleet_order_and_delegation(self):
        tasks = [task("a", "Assignment A"), task("b", "Assignment B"),
                 task("lead", "Lead", children=["a", "b"], strategy="sequence"),
                 task("follow", "Successor", delegated_from="lead"),
                 task("orphan", "Missing source", restored_from="missing")]
        self.assertEqual({(link.source[1], link.target[1], link.kind) for link in recent_handoffs(tasks, [])},
                         {("a", "b", "Fleet dependency"), ("b", "lead", "Fleet dependency"),
                          ("lead", "follow", "Delegation")})

    def test_completed_remote_handoff_connects_source_and_recipient_workers(self):
        target = dict(WORKER, name="recipient", fingerprint="b" * 64)
        self.registrations.append(target)
        self.dispatches[:] = [
            dict(self.dispatch, state="finished"),
            dict(self.dispatch, id="received", title="Successor", worker=target["name"],
                 fingerprint=target["fingerprint"], state="finished", handoff_source="dispatch"),
            dict(self.dispatch, id="refused", state="not-started", handoff_source="dispatch"),
        ]
        self.view.age_timer.timeout.emit()
        self.settle()
        self.probe.assert_not_called()
        link, = self.canvas.handoffs
        self.assertEqual(link.kind, "Remote patch handoff")
        _, from_card, to_card = self.canvas.handoff_cards[link]
        self.assertEqual(from_card.host_name, "builder")
        self.assertEqual(to_card.host_name, "recipient")
        self.assertEqual(to_card.session.status, "Finished")
        route = []
        self.view.open_remote.connect(route.append)
        to_card.click()
        self.assertEqual(route, ["received"])
