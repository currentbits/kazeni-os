"""Offscreen coverage for the native CI board."""

import os
import threading
import time
import unittest

try:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QSignalSpy, QTest
    from kazeni.command_ci import CiPanel
    from kazeni.mission_ui import application
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    CiPanel = None


def summary(run_id, state="running"):
    return dict(id=run_id, state=state, workflow=f"<b>{run_id}</b>", commit="1234567890abcdef")


class Service:
    def __init__(self):
        self.calls = []
        self.gate = threading.Event()
        self.gate.set()
        self.error = ""

    def call(self, operation, arguments):
        run_id = arguments["run_id"]
        self.calls.append((operation, run_id, threading.get_ident()))
        if not self.gate.wait(3):
            raise TimeoutError("Test did not release CI read")
        if self.error:
            raise OSError(self.error)
        return dict(summary(run_id), jobs={
            "lint": dict(state="success"),
            "test": dict(state="failed", error="<b>Failed</b>", runner="linux-x64",
                         steps=[dict(name="Tests", exit_code=1)]),
        }), ""


def wait_for(predicate):
    end = time.monotonic() + 3
    while not predicate() and time.monotonic() < end:
        QTest.qWait(10)
    return predicate()


@unittest.skipIf(CiPanel is None, "Install PySide6 to run the CI board tests")
class CiPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        self.service = Service()
        self.panel = CiPanel(None, self.service)
        self.panel.resize(740, 455)
        self.panel.show()
        self.addCleanup(self.dispose)

    def dispose(self):
        self.service.gate.set()
        self.panel.shutdown()
        self.panel.close()
        self.panel.deleteLater()
        QTest.qWait(10)

    def test_select_and_refresh_jobs(self):
        self.assertIn("No CI runs", self.panel.title.text())
        self.assertTrue(self.panel.open_button.isHidden())
        self.panel.set_runs([summary("run")])
        self.assertTrue(wait_for(lambda: self.panel.jobs.count() == 2))
        self.assertEqual(self.panel.title.textFormat(), Qt.PlainText)
        self.assertEqual(self.panel.title.text(), "<b>run</b>")
        self.assertNotEqual(self.service.calls[0][2], threading.get_ident())
        self.panel.jobs.setCurrentRow(1)
        self.assertIn("<b>Failed</b>", self.panel.job_details.toPlainText())
        self.assertIn("Tests · exit 1", self.panel.job_details.toPlainText())
        self.panel.set_runs([summary("new"), summary("run", "failed")])
        self.assertTrue(wait_for(lambda: self.panel._read is None))
        self.assertEqual(len(self.service.calls), 2)
        self.assertEqual(self.panel.jobs.currentItem().data(Qt.UserRole), "test")
        opened = QSignalSpy(self.panel.open_ci)
        self.panel.open_button.click()
        self.assertEqual(opened.at(0), ["run"])
        self.assertEqual(self.panel.width(), 740)
        self.assertEqual(self.panel.height(), 455)

    def test_changed_selection_discards_slow_result(self):
        self.service.gate.clear()
        self.panel.set_runs([summary("first"), summary("second")])
        self.assertTrue(wait_for(lambda: len(self.service.calls) == 1))
        self.panel.runs.setCurrentRow(1)
        self.assertEqual(self.panel.title.text(), "<b>second</b>")
        self.assertEqual(self.panel.jobs.count(), 0)
        self.service.gate.set()
        self.assertTrue(wait_for(lambda: self.panel.jobs.count() == 2))
        self.assertEqual(self.panel._detail["id"], "second")

    def test_read_error_and_recovery(self):
        self.service.error = "<b>Unavailable</b>"
        self.panel.set_runs([summary("run")])
        self.assertTrue(wait_for(lambda: "<b>Unavailable</b>" in self.panel.notice.text()))
        self.assertEqual(self.panel.notice.textFormat(), Qt.PlainText)
        self.service.error = ""
        self.panel.set_runs([summary("run")])
        self.assertTrue(wait_for(lambda: self.panel.jobs.count() == 2))
        self.assertEqual(self.panel.notice.text(), "")

    def test_shutdown_discards_slow_result(self):
        self.service.gate.clear()
        self.panel.set_runs([summary("run")])
        self.assertTrue(wait_for(lambda: len(self.service.calls) == 1))
        self.panel.shutdown()
        self.service.gate.set()
        self.assertTrue(wait_for(lambda: self.panel._read is None))
        self.assertEqual(self.panel.jobs.count(), 0)
