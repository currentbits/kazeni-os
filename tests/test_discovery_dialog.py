import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kazeni import discovery, peers, workers

if __package__:
    from .test_discovery import device, status
else:
    from test_discovery import device, status

try:
    from PySide6 import QtCore as C, QtWidgets as W
    from PySide6.QtTest import QTest
    from kazeni.discovery_dialog import DiscoveryDialog
    from kazeni.mission_ui import application
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    W = None


@unittest.skipIf(W is None, "Install PySide6 for Mission Control")
class DiscoveryDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.root = root
        self.data = root / "status.json"
        script = "from pathlib import Path; import sys; sys.stdout.buffer.write(Path(sys.argv[1]).read_bytes())"
        self.enterContext(patch.object(discovery, "COMMAND", (sys.executable, "-c", script, str(self.data))))
        self.register = self.enterContext(patch.object(workers, "register", wraps=workers.register))
        self.remote = self.enterContext(patch.object(workers, "remote_status"))
        self.data.write_bytes(status({
            "builder": device("build-1", "100.72.16.4"),
            "offline": device("build-later", "100.72.16.5", Online=False),
        }))
        self.mission = self.mission_state("controller")
        self.dialog = DiscoveryDialog(None, self.mission)
        self.addCleanup(self.dialog.close)

    def mission_state(self, name):
        state = self.root / name
        state.mkdir(mode=0o700)
        return SimpleNamespace(_owner=SimpleNamespace(tasks=state))

    def until_finished(self):
        for _ in range(150):
            QTest.qWait(20)
            if self.dialog.process is None:
                return
        self.fail("Local discovery did not finish")

    def open(self):
        self.dialog.show()
        self.until_finished()

    def auto_refresh(self):
        self.assertTrue(self.dialog.timer.isActive())
        self.dialog.timer.timeout.emit()
        self.until_finished()

    def select(self, row=0):
        item = self.dialog.table.topLevelItem(row)
        self.dialog.table.setCurrentItem(item)
        return item

    def test_discovery_is_opt_in_local_and_closing_stops_refresh(self):
        self.assertIsNone(self.dialog.process)
        self.assertFalse(self.dialog.timer.isActive())
        self.open()
        self.assertEqual(self.dialog.table.topLevelItemCount(), 2)
        self.assertEqual(self.select().text(2), "Online")
        self.assertTrue(self.dialog.register_button.isEnabled())
        self.assertEqual(self.select(1).text(2), "Offline")
        self.assertFalse(self.dialog.register_button.isEnabled())
        self.remote.assert_not_called()
        self.register.assert_not_called()
        self.dialog.close()
        self.assertFalse(self.dialog.timer.isActive())
        self.dialog.refresh()
        self.assertIsNone(self.dialog.process)

    def test_error_marks_stale_and_recovery_discards_removed_devices(self):
        self.open()
        self.select()
        self.data.write_bytes(status({}, BackendState="Stopped"))
        self.auto_refresh()
        self.assertEqual(self.select().text(2), "Stale")
        self.assertFalse(self.dialog.register_button.isEnabled())
        self.assertIn("Connect this device", self.dialog.error.text())
        self.data.write_bytes(status({"builder": device("renamed-1", "100.72.16.4", ID="build-1")}))
        self.auto_refresh()
        self.assertEqual(self.dialog.table.topLevelItemCount(), 1)
        self.assertEqual(self.dialog.table.currentItem().text(0), "renamed-1")
        self.assertTrue(self.dialog.register_button.isEnabled())
        self.assertFalse(self.dialog.error.isVisible())

    def test_registration_requires_review_and_owner_supplied_fields(self):
        self.open()
        self.select()
        registered = []
        self.dialog.registered.connect(registered.append)
        self.dialog.register_button.click()
        form = self.dialog.review
        self.assertEqual(form.name.text(), "build-1")
        self.assertEqual(form.address.text(), "100.72.16.4")
        self.assertTrue(form.address.isReadOnly())
        self.assertEqual(form.certificate.text(), "")
        self.assertEqual(form.fingerprint.text(), "")
        self.assertFalse(form.findChild(W.QDialogButtonBox).button(W.QDialogButtonBox.Ok).isEnabled())
        form.reject()
        self.register.assert_not_called()
        self.assertEqual(workers.registrations(self.mission), [])

        certificate, fingerprint = peers.identity(self.mission_state("worker"))

        def register(pin):
            self.dialog.register_button.click()
            review = self.dialog.review
            review.certificate.setText(str(certificate))
            review.fingerprint.setText(pin)
            review.port.setValue(19600)
            review.findChild(W.QDialogButtonBox).button(W.QDialogButtonBox.Ok).click()

        with patch.object(W.QMessageBox, "warning") as warn:
            register("0" * 64)
        warn.assert_called_once()
        self.assertIn("fingerprint does not match", warn.call_args.args[2])
        self.assertEqual(workers.registrations(self.mission), [])

        register(fingerprint)
        entry, = workers.registrations(self.mission)
        self.assertEqual(entry["fingerprint"], fingerprint)
        self.assertEqual(entry["endpoint"], ("100.72.16.4", 19600, False))
        self.assertEqual(registered, ["build-1"])
        self.remote.assert_not_called()

    def test_registration_rechecks_the_candidate_after_review(self):
        self.open()
        self.select()
        self.dialog.register_button.click()
        form = self.dialog.review
        self.data.write_bytes(status({"other": device("different-node", "100.72.16.4")}))
        self.auto_refresh()
        with patch.object(W.QMessageBox, "warning") as warn:
            form.accept()
        warn.assert_called_once()
        self.register.assert_not_called()

    def test_close_cancels_the_in_flight_status_command(self):
        with patch.object(discovery, "COMMAND", (sys.executable, "-c", "import time; time.sleep(20)")):
            self.dialog.show()
            process = self.dialog.process
            self.assertIsNotNone(process)
            # Keep the object available for checking the reaped process.
            with patch.object(process, "deleteLater"):
                self.dialog.close()
                for _ in range(100):
                    QTest.qWait(20)
                    if process.state() == C.QProcess.NotRunning:
                        break
                self.assertEqual(process.state(), C.QProcess.NotRunning)
        self.assertIsNone(self.dialog.process)
        self.assertFalse(self.dialog.timer.isActive())
        self.assertFalse(self.dialog.deadline.isActive())
