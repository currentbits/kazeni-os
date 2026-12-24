"""Owner actions and trust boundaries in the guided peer registration."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kazeni import discovery, peers, workers

try:
    from PySide6.QtTest import QTest
    from kazeni.mission_ui import application
    from kazeni.worker_setup import WorkerSetup
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    WorkerSetup = None


ONLINE = discovery.Candidate("id-1", "builder", "100.72.16.4", "Online", None)
OFFLINE = discovery.Candidate("id-2", "spare", "100.72.16.5", "Offline", None)
STATUS = {"repo": "<b>checkout</b>", "tasks": [], "scopes": ["status"],
          "resources": dict.fromkeys(("active", "limit", "available_mib", "reserved_mib",
                                      "cpus", "reserved_cpus"), 0)}


@unittest.skipIf(WorkerSetup is None, "Install PySide6 for Mission Control")
class WorkerSetupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.mission = self.project("local")
        self.cert, self.pin = peers.identity(self.project("other"))
        self.discovery = self.enterContext(patch.object(discovery, "read_status", return_value=[ONLINE, OFFLINE]))
        self.identity = self.enterContext(patch.object(peers, "identity", wraps=peers.identity))
        self.call = self.enterContext(patch.object(peers, "call", return_value=STATUS))
        self.listener = self.enterContext(patch.object(peers, "server"))
        self.dialog = WorkerSetup(None, self.mission)
        self.registered = []
        self.dialog.registered.connect(self.registered.append)
        self.addCleanup(self.dialog.close)
        self.dialog.show()

    def project(self, name):
        repo = self.root / name
        repo.mkdir()
        state = self.root / (name + "-state")
        state.mkdir(mode=0o700)
        return SimpleNamespace(repo=repo, state_dir=state, _owner=SimpleNamespace(tasks=state))

    def click(self, button):
        button.click()
        for _ in range(200):
            if self.dialog.job is None:
                return
            QTest.qWait(20)
        self.fail("Worker setup action did not finish")

    def manual_connection(self):
        dialog = self.dialog
        dialog.name.setText("builder")
        dialog.address.setText("100.72.16.4")
        dialog.port.setValue(19600)
        self.click(dialog.next)
        self.assertEqual(dialog.stack.currentIndex(), 1)

    def verify_certificate(self, pin=None):
        dialog = self.dialog
        dialog.certificate.setText(str(self.cert))
        dialog.fingerprint.setText(self.pin if pin is None else pin)
        self.click(dialog.next)

    def test_manual_setup_requires_review_and_explicit_pinned_test(self):
        dialog = self.dialog
        self.discovery.assert_not_called()
        self.identity.assert_not_called()
        self.call.assert_not_called()
        self.assertFalse((self.mission.state_dir / "peers").exists())

        dialog.name.setText("builder")
        dialog.address.setText("8.8.8.8")
        self.click(dialog.next)
        self.assertIn("Tailscale IPv4", dialog.message.text())
        self.assertFalse((self.mission.state_dir / "peers").exists())

        self.manual_connection()
        self.verify_certificate("0" * 64)
        self.assertEqual(dialog.stack.currentIndex(), 1)
        self.assertIn("fingerprint does not match", dialog.message.text())
        self.assertEqual(workers.registrations(self.mission), [])

        self.verify_certificate(":".join(self.pin[i:i + 2].upper() for i in range(0, 64, 2)))
        self.assertEqual(dialog.stack.currentIndex(), 2)
        self.assertEqual(dialog.review_pin.text(), self.pin)
        self.assertEqual(dialog.review_target.text(), "100.72.16.4:19600")
        self.assertEqual(workers.registrations(self.mission), [])
        self.click(dialog.next)
        row, = workers.registrations(self.mission)
        self.assertEqual(row["endpoint"], ("100.72.16.4", 19600, False))
        self.assertEqual(row["fingerprint"], self.pin)
        self.assertEqual(self.registered, ["builder"])
        self.assertEqual(dialog.stack.currentIndex(), 3)
        self.discovery.assert_not_called()
        self.identity.assert_not_called()
        self.call.assert_not_called()
        self.listener.assert_not_called()

        self.call.side_effect = [OSError("Could not complete the request"), STATUS]
        self.click(dialog.test)
        self.assertIn("Could not complete the request", dialog.message.text())
        self.click(dialog.test)
        self.assertIn("Connected to builder", dialog.message.text())
        self.assertIn("<b>checkout</b>", dialog.message.text())
        self.call.assert_called_with(self.mission, "builder", {"op": "status"},
                                     expected_fingerprint=self.pin,
                                     expected_address=("100.72.16.4", 19600, False))
        self.assertEqual(self.call.call_count, 2)

    def test_local_discovery_rechecks_selection_before_persisting(self):
        dialog = self.dialog
        self.click(dialog.find)
        self.assertEqual(dialog.candidates.itemData(1), ONLINE)
        self.assertFalse(dialog.candidates.model().item(2).isEnabled())
        dialog.candidates.setCurrentIndex(1)
        self.assertTrue(dialog.address.isReadOnly())
        self.assertEqual(dialog.name.text(), "builder")
        self.assertEqual(dialog.address.text(), ONLINE.address)
        self.click(dialog.next)
        self.verify_certificate()
        self.discovery.return_value = [discovery.Candidate("replacement", "builder", ONLINE.address, "Online", None)]
        self.click(dialog.next)
        self.assertIn("selected device changed", dialog.message.text())
        self.assertEqual(workers.registrations(self.mission), [])
        self.assertEqual(self.registered, [])

        self.discovery.return_value = [ONLINE]
        self.click(dialog.next)
        row, = workers.registrations(self.mission)
        self.assertEqual(row["endpoint"], (ONLINE.address, peers.PORT, False))
        self.assertEqual(self.discovery.call_count, 3)
        self.call.assert_not_called()

    def test_inbound_identity_and_registration_give_status_only(self):
        dialog = self.dialog
        dialog.role.setCurrentIndex(1)
        dialog.name.setText("controller")
        self.assertFalse(dialog.worker_fields.isVisible())
        self.click(dialog.next)
        self.click(dialog.identity)
        self.identity.assert_called_once_with(self.mission)
        self.assertEqual(Path(dialog.public_path.text()).name, "certificate.pem")
        self.assertEqual(len(dialog.public_pin.text()), 64)
        self.verify_certificate()
        self.assertEqual(dialog.review_target.text(), "Inbound controller")
        self.assertEqual(workers.registrations(self.mission), [])
        self.click(dialog.next)
        row, = workers.registrations(self.mission)
        self.assertEqual(row["kind"], "client")
        self.assertEqual(row["scopes"], ["status"])
        self.assertIsNone(row["ci"])
        self.assertIsNone(row["agents"])
        self.assertIsNone(row["shared_model"])
        self.assertFalse(dialog.test.isVisible())
        self.assertIn("peers --state-dir", dialog.serve.text())
        self.call.assert_not_called()
        self.listener.assert_not_called()

    def test_review_uses_only_the_pinned_certificate_and_can_be_cancelled(self):
        dialog = self.dialog
        self.manual_connection()
        self.verify_certificate()
        replacement, _ = peers.identity(self.project("replacement"))
        self.cert.write_bytes(replacement.read_bytes())
        self.click(dialog.next)
        self.assertIn("fingerprint does not match", dialog.message.text())
        self.assertEqual(dialog.stack.currentIndex(), 2)
        self.click(dialog.cancel)
        self.assertEqual(workers.registrations(self.mission), [])
        self.call.assert_not_called()
