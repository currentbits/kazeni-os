"""Offscreen behavior of the in-window Kitsu card."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

try:
    from PySide6.QtCore import QSettings
    from PySide6.QtGui import QPixmap
    from PySide6.QtWidgets import QApplication
    from kazeni.notifications import KitsuNotifications
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    KitsuNotifications = None


@unittest.skipIf(KitsuNotifications is None, "Install PySide6 to run the notification tests")
class NotificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.settings = QSettings(str(Path(directory.name) / "settings.ini"), QSettings.IniFormat)
        self.card = KitsuNotifications(QPixmap(42, 42), settings=self.settings)
        self.addCleanup(self.card.close)
        self.card.set_repository("/repo")

    def test_baseline_and_repeated_polls_do_not_announce_old_builds(self):
        old = dict(id="old", state="failed")
        running = dict(id="tracked", state="running")
        self.card.observe_runs("/repo", [running, old])
        self.assertIsNone(self.card.current)
        tracked = dict(running, state="success")
        self.card.observe_runs("/repo", [tracked, old])
        self.assertEqual(self.card.detail.text(), "CI build passed")
        opened = []
        self.card.ci_requested.connect(opened.append)
        self.card.jump.click()
        self.assertEqual(opened, ["tracked"])
        self.card.observe_runs("/repo", [tracked, old])
        self.assertIsNone(self.card.current)

    def test_approval_click_dismiss_and_new_request(self):
        task = dict(id="session", state="running", pending_package="<private>")
        self.card.observe_tasks("/repo", [task])
        self.assertEqual(self.card.detail.text(), "Package approval requested")
        opened = []
        self.card.task_requested.connect(opened.append)
        self.card.jump.click()
        self.assertEqual(opened, ["session"])
        self.card.dismiss.click()
        self.card.observe_tasks("/repo", [task])
        self.assertIsNone(self.card.current)
        self.card.observe_tasks("/repo", [dict(task, pending_package=None)])
        self.card.observe_tasks("/repo", [task])
        self.assertEqual(self.card.current.target, "session")
        self.card.observe_tasks("/repo", [dict(task, state="closed")])
        self.assertIsNone(self.card.current)

    def test_repository_switch_ignores_stale_snapshots(self):
        self.card.observe_runs("/repo", [])
        self.card.observe_runs("/repo", [dict(id="new", state="cancelled")])
        self.assertEqual(self.card.detail.text(), "CI build cancelled")
        self.card.set_repository("/another")
        self.card.observe_tasks("/repo", [dict(id="stale", state="running", pending_package="git")])
        self.card.observe_runs("/repo", [dict(id="stale", state="failed")])
        self.card.observe_runs("/another", [dict(id="history", state="success")])
        self.assertIsNone(self.card.current)

    def test_mute_persists_without_replaying_ci(self):
        self.card.observe_runs("/repo", [])
        self.card.mute.click()
        self.card.observe_runs("/repo", [dict(id="hidden", state="failed")])
        self.card.observe_tasks("/repo", [dict(id="pending", state="running", pending_package="git")])
        self.assertIsNone(self.card.current)
        reopened = KitsuNotifications(QPixmap(42, 42), settings=self.settings)
        self.addCleanup(reopened.close)
        self.assertTrue(reopened.mute.isChecked())
        self.card.mute.click()
        self.assertEqual(self.card.current.target, "pending")
        self.card.dismiss.click()
        self.card.observe_runs("/repo", [dict(id="hidden", state="failed")])
        self.assertIsNone(self.card.current)
