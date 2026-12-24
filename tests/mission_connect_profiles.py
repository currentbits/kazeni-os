"""Mandatory Qt checks for the profile editor, run by make mission-test."""
import os
from unittest.mock import patch

from kazeni import connect_profiles as cp, peers
from tests.test_connect_profiles import Fixture, sample


class PanelTest(Fixture):
    def setUp(self):
        super().setUp()
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6 import QtWidgets as W
        from kazeni.connect_profiles_ui import ProfilesPanel
        self.app = W.QApplication.instance() or W.QApplication([])
        self.panel = ProfilesPanel(None, self.mission)
        self.addCleanup(self.panel.deleteLater)
        self.addCleanup(self.panel.shutdown)
        self.panel.resize(960, 530)
        self.panel.show()
        self.panel.refresh()
        self.wait()

    def wait(self, seconds=30):
        import time
        from PySide6 import QtCore as C
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.app.processEvents(C.QEventLoop.AllEvents, 50)
            if self.panel.job is None:
                self.app.processEvents()
                if self.panel.job is None:
                    return
        self.fail("Panel job did not finish")

    def check(self, names):
        from PySide6.QtCore import Qt
        for i in range(self.panel.operations.count()):
            item = self.panel.operations.item(i)
            item.setCheckState(Qt.Checked if item.data(Qt.UserRole) in names else Qt.Unchecked)

    def test_build_save_review_test_and_delete(self):
        from PySide6 import QtWidgets as W
        panel = self.panel
        self.assertFalse(panel.copy_button.isEnabled())
        panel.name.setText("Panel")
        panel.edited()
        self.check({"sessions", "conversation"})
        panel.save()  # private access not enabled yet
        self.assertIn("private access", panel.status.text())
        self.assertIsNone(panel.job)
        panel.allow_private.setChecked(True)
        panel.save()
        self.wait()
        self.wait()
        [row] = cp.list_profiles(self.mission)["profiles"]
        self.assertEqual(row["operations"], ["sessions", "conversation"])
        self.assertEqual(panel.current["id"], row["id"])
        self.assertIn("--only", panel.preview.toPlainText())
        self.assertTrue(panel.copy_button.isEnabled())
        panel.copy()
        self.assertEqual(W.QApplication.clipboard().text(), cp.export_profile(self.mission, row["id"])["config"])
        panel.test()
        self.wait()
        self.assertIn("Handshake OK", panel.status.text())
        self.assertIn("studio_conversation", panel.status.text())
        # Editing hides the reviewed export until saved again.
        panel.name.setText("Panel 2")
        panel.edited()
        self.assertFalse(panel.copy_button.isEnabled())
        # A change from another window makes this save stale.
        cp.save_profile(self.mission, dict(cp.normalize(panel.form()), name="Elsewhere"), row["id"], row["stamp"])
        panel.save()
        self.wait()
        self.assertIn("another window", panel.status.text())
        self.assertEqual(panel.status.property("error"), True)
        panel.refresh()
        self.wait()
        self.wait()
        with patch.object(W.QMessageBox, "question", return_value=W.QMessageBox.Yes):
            panel.delete()
        self.wait()
        self.wait()
        self.assertEqual(cp.list_profiles(self.mission)["profiles"], [])
        self.assertIsNone(panel.current)

    def test_stale_remote_profile_blocks_export(self):
        self.register()
        cp.save_profile(self.mission, sample(target="lab", operations=["sessions"]))
        peers.revoke(self.mission, "lab")
        self.register()
        self.panel.refresh()
        self.wait()
        self.panel.items.setCurrentRow(0)
        self.wait()
        self.assertIn("re-registered", self.panel.status.text())
        self.assertFalse(self.panel.copy_button.isEnabled())
        self.assertTrue(self.panel.repin.isVisible())
        self.assertEqual(self.panel.preview.toPlainText(), "")
        if os.environ.get("KAZENI_SCREENSHOT"):
            self.panel.grab().save(os.environ["KAZENI_SCREENSHOT"])
