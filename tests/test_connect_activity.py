import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6 import QtTest, QtWidgets
except ImportError:
    QtWidgets = None


def page(cursor, *items, reset=False, more=False):
    return {"cursor": cursor, "items": list(items), "reset": reset, "more": more}, ""


def session(sequence, record, **data):
    return {"kind": "session", "sequence": sequence, "id": record, "state": "running", **data}


@unittest.skipIf(QtWidgets is None, "PySide6 is unavailable")
class ActivityTest(unittest.TestCase):
    def setUp(self):
        from kazeni import connect_activity

        self.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.local = Mock()
        self.remote = Mock()
        self.services = Mock(side_effect=lambda mission, **flags: self.remote if flags.get("worker") else self.local)
        self.mission = object()
        registry = patch.object(connect_activity.workers, "registrations", return_value=[
            {"kind": "worker", "name": "worker-one"}, {"kind": "client", "name": "controller"},
        ])
        registry.start()
        self.addCleanup(registry.stop)
        self.panel = connect_activity.ActivityPanel(None, self.mission)
        self.addCleanup(self.panel.shutdown)
        factory = patch.object(connect_activity.studio_api, "Service", self.services)
        factory.start()
        self.addCleanup(factory.stop)
        self.panel._eligible = Mock(return_value=True)

    def settle(self):
        for _ in range(100):
            if not self.panel._busy:
                return
            QtTest.QTest.qWait(10)
        self.fail("Activity read did not finish")

    def test_pagination_reset_filter_and_pause(self):
        self.local.call.side_effect = [
            page("one", session(1, "first", approval=True), reset=True, more=True),
            page("two", session(2, "first", removed=True),
                 {"kind": "ci", "id": "run", "sequence": 3, "state": "failed", "jobs": {"failed": 2}}),
            page("new", session(1, "replacement"), reset=True),
        ]
        self.panel.refresh()
        self.settle()
        self.assertEqual(self.local.call.call_args.args[1]["cursor"], "one")
        self.assertEqual(self.panel.counts["attention"].text(), "0")
        self.assertEqual(self.panel.counts["ci"].text(), "1")
        self.panel.filter.setCurrentIndex(self.panel.filter.findData("ci"))
        self.assertEqual(self.panel.history.topLevelItemCount(), 1)
        self.assertEqual(self.panel.history.topLevelItem(0).text(4), "2 failed")
        self.panel._eligible.return_value = False
        self.panel._poll()
        self.assertEqual(self.local.call.call_count, 2)
        self.panel._eligible.return_value = True
        self.panel._poll()
        self.settle()
        self.assertEqual(self.panel.history.topLevelItemCount(), 0)
        self.assertEqual(self.panel.counts["ci"].text(), "0")
        self.assertEqual(self.panel.counts["session"].text(), "1")

    def test_worker_is_explicit_pinned_and_disconnected_on_error(self):
        self.local.call.return_value = page("local", session(1, "local-only"), reset=True)
        self.remote.call.side_effect = [page("remote", session(1, "remote-only"), reset=True), PermissionError()]
        self.panel.sources.setCurrentIndex(1)
        self.panel._poll()
        self.settle()
        self.services.assert_called_once_with(self.mission, allow_private=True, worker=None)
        self.remote.call.assert_not_called()
        self.panel.connect_button.click()
        self.settle()
        self.assertEqual(self.panel.history.topLevelItem(0).text(2), "remote-only")
        self.panel._poll()
        self.settle()
        self.assertEqual(self.panel.history.topLevelItemCount(), 0)
        self.assertIn("Disconnected", self.panel.status.text())
        self.panel._poll()
        self.assertEqual(self.services.call_count, 2)
        self.assertEqual(self.remote.call.call_count, 2)

    def test_stale_response_is_discarded_on_source_switch(self):
        self.local.call.return_value = page("local", session(1, "stale"), reset=True)
        self.remote.call.return_value = page("remote", session(1, "active"), reset=True)
        self.panel._poll()
        self.panel.sources.setCurrentIndex(1)
        self.panel.connect_button.click()
        self.settle()
        self.assertEqual(self.panel.history.topLevelItemCount(), 1)
        self.assertEqual(self.panel.history.topLevelItem(0).text(2), "active")

    def test_inflight_pause_keeps_the_pin_without_applying_the_page(self):
        self.remote.call.return_value = page("remote", session(1, "worker-record"), reset=True)
        self.panel.sources.setCurrentIndex(1)
        self.panel.connect_button.click()
        self.panel._eligible.return_value = False
        self.settle()
        self.assertEqual(self.panel.history.topLevelItemCount(), 0)
        self.panel._eligible.return_value = True
        self.panel._poll()
        self.settle()
        self.services.assert_called_once_with(self.mission, allow_private=True, worker="worker-one")
        self.assertEqual(self.remote.call.call_args.args[1], {"limit": 100})
        self.assertEqual(self.panel.history.topLevelItemCount(), 1)
