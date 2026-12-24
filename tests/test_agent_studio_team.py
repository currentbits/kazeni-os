"""Parallel fleet selection and reviewed Studio broadcasts."""
import os
import unittest
from unittest.mock import patch

from kazeni.controller import read
from kazeni.studio_api import Service
from kazeni.team_chat import history
from tests.test_studio_team import Project, StudioDialog

if StudioDialog is not None:
    from kazeni.agent_studio_team import TeamsPanel
    from kazeni.mission_ui import application


@unittest.skipIf(StudioDialog is None, "PySide6 is not installed")
class TeamPanelTests(Project):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = application()

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(self.owner, "list_tasks", side_effect=lambda **_: [
            read(self.owner.path(key)) for key in [self.key, *self.children]
        ]))
        self.panel = TeamsPanel(None, Service(self.mission, allow_private=True, allow_write=True))
        self.addCleanup(self.panel.deleteLater)
        self.addCleanup(self.panel.shutdown)

    def test_selection_and_drafts_survive_refresh_and_other_teams(self):
        panel = self.panel
        tasks = self.mission.tasks()
        lead = next(task for task in tasks if task["id"] == self.key)
        child = next(task for task in tasks if task["id"] == self.children[0])
        historic_id = "d" * 24
        historic = dict(lead, id=historic_id, fleet_id=historic_id, state="closed", team_chat=False)
        workflow_id = "e" * 24
        workflow = dict(lead, id=workflow_id, fleet_id=workflow_id, strategy="workflow")
        panel.set_tasks([historic, *tasks, workflow])
        self.assertEqual(panel.fleets.count(), 2)
        self.assertEqual(panel.current, self.key)
        panel.members.setCurrentRow(1)
        panel.entry.setPlainText("Draft")
        child["agent"] = dict(state="question", step=2, limit=4, model="<b>model</b>")
        panel.set_tasks([*reversed(tasks), workflow, historic])
        self.assertEqual(panel.members.currentRow(), 1)
        self.assertIn("Reply needed · 2/4 turns · <b>model</b>", panel.members.currentItem().text())
        opened = []
        panel.open_session.connect(opened.append)
        panel.open.click()
        self.assertEqual(opened, [child["id"]])
        panel.fleets.setCurrentIndex(1)
        self.assertTrue(panel.entry.isHidden())
        self.assertIn("disabled", panel.thread.placeholderText())
        panel.fleets.setCurrentIndex(0)
        self.assertEqual(panel.entry.toPlainText(), "Draft")

    def test_broadcast_review_and_echo_use_real_team_storage(self):
        panel = self.panel
        panel.set_tasks(self.mission.tasks())
        panel.entry.setPlainText("  <b>Review</b>\nTeam update  ")
        with patch.object(panel, "_confirm", return_value=False) as confirm:
            panel.send.click()
        confirm.assert_called_once_with(self.key, self.key, "<b>Review</b>\nTeam update")
        self.assertFalse(history(self.lead))
        self.assertIn("Review", panel.entry.toPlainText())
        with patch.object(panel, "_confirm", return_value=True):
            panel.send.click()
        self.assertEqual(history(self.lead)[-1]["text"], "<b>Review</b>\nTeam update")
        self.assertFalse(panel.entry.toPlainText())
        panel.set_tasks(self.mission.tasks())
        self.assertIn("<b>Review</b>\nTeam update", panel.thread.toPlainText())
        self.assertEqual(panel.notice.text(), "Sent to the team.")

    def test_empty_and_compact_size(self):
        panel = self.panel
        self.assertIn("No parallel teams", panel.status.text())
        self.assertTrue(panel.card.isHidden())
        self.assertFalse(panel.send.isEnabled())
        panel.set_tasks(self.mission.tasks())
        panel.show()
        self.app.processEvents()
        self.assertLessEqual(panel.minimumSizeHint().width(), 350)
        self.assertLessEqual(panel.minimumSizeHint().height(), 380)
