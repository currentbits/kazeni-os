"""Approval boundaries in the Mission Control workflow editor."""
import unittest
from unittest.mock import patch

from kazeni import peers, remote_workflow as workflow
if __package__:
    from . import test_dispatch_panel as panel
else:
    import test_dispatch_panel as panel

if panel.W is not None:
    from kazeni.workflow_dispatch import WorkflowDialog
    from kazeni.mission_ui import Launch
    from PySide6 import QtWidgets as W


@unittest.skipIf(panel.W is None, "Install PySide6 for Mission Control")
class WorkflowControls(unittest.TestCase):
    setUpClass = classmethod(panel.DispatchPanelTests.setUpClass.__func__)
    setUp = panel.DispatchPanelTests.setUp
    settle = panel.DispatchPanelTests.settle

    def editor(self):
        second = panel.Mission(self.owner.repo, state_dir=self.owner._owner.tasks.parent.parent / "other")
        for i, worker in enumerate([self.worker, second], 1):
            peers.register(self.owner, f"node{i}", *peers.identity(worker), address=f"100.64.1.{i}")
        dialog = WorkflowDialog(self.window, self.owner)
        dialog.show()
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        self.assertFalse(dialog.automatic.isChecked())
        self.assertFalse(dialog.submit.isEnabled())
        dialog.pages.widget(0).prompt.setPlainText("Implement.")
        dialog.pages.widget(1).prompt.setPlainText("Check the cumulative result.")
        self.assertTrue(dialog.submit.isEnabled())
        return dialog

    def test_review_and_explicit_transfer_approval(self):
        dialog = self.editor()
        dialog.add.click()
        self.assertFalse(dialog.submit.isEnabled())
        dialog.remove.click()
        with patch.object(W.QDialog, "exec", return_value=0):
            dialog.submit.click()
        self.assertFalse(workflow.workflows(self.owner))
        reviewed = []

        def accept(review):
            reviewed.append(review.findChild(W.QPlainTextEdit).toPlainText())
            return 1

        with patch.object(W.QDialog, "exec", accept), patch.object(workflow, "check", return_value=[]), \
                patch.object(workflow, "start") as start:
            dialog.submit.click()
            self.settle(dialog)
            start.assert_called_once()
        run, = workflow.workflows(self.owner)
        self.assertEqual(dialog.current()["id"], run["id"])
        self.assertFalse(run["automatic_transfer"])
        self.assertIn(peers.fingerprint(self.owner, "node2"), reviewed[0])
        self.assertIn("Check the cumulative result.", reviewed[0])
        self.assertFalse(dialog.open_agent.isEnabled())
        with patch("kazeni.workflow_dispatch.confirm", return_value=False):
            dialog.transfer.click()
        self.assertIsNone(dialog.job)
        with patch("kazeni.workflow_dispatch.confirm", return_value=True):
            dialog.transfer.click()
            self.settle(dialog)
            self.assertTrue(dialog.current()["automatic_transfer"])
            dialog.transfer.click()
            self.settle(dialog)
            self.assertFalse(dialog.current()["automatic_transfer"])
            dialog.stop.click()
            self.settle(dialog)
            self.assertEqual(dialog.current()["state"], "cancelled")

    def test_commit_changed_after_review(self):
        dialog = self.editor()
        dialog.automatic.setChecked(True)
        with patch.object(W.QDialog, "exec", return_value=1), \
                patch("kazeni.workflow_dispatch.revision", return_value="b" * 40), patch.object(workflow, "launch") as launch:
            dialog.submit.click()
            self.settle(dialog)
        self.assertIn("project changed", dialog.note.text())
        launch.assert_not_called()

    def test_local_reservation_reset_when_switching_providers(self):
        form = Launch(self.window)
        self.addCleanup(form.deleteLater)
        form.provider.setCurrentIndex(form.provider.findData("local"))
        form.reserve_gpu.setChecked(True)
        self.assertTrue(form.minimum_vram.isEnabled())
        form.provider.setCurrentIndex(form.provider.findData("openai"))
        self.assertFalse(form.reserve_gpu.isChecked())
        self.assertFalse(form.minimum_vram.isEnabled())

    def test_commands_open_the_expected_dialog(self):
        from kazeni.worker_setup import WorkerSetup
        from kazeni.workspace_sync_ui import WorkspaceSync
        for key, dialog in [("worker-setup", WorkerSetup), ("workspace-sync", WorkspaceSync),
                            ("remote-workflow", WorkflowDialog)]:
            with patch.object(dialog, "exec", return_value=0) as opened:
                self.window.open_command(key)
                opened.assert_called_once()

    def test_recovery_tick_does_not_target_a_project_after_closing_it(self):
        with patch.object(self.window, "dispatch") as dispatch, patch.object(workflow, "recover") as recover:
            self.window.recover_workflows()
            work = dispatch.call_args.args[1]
            work()
            recover.assert_called_once_with(self.owner)
            self.window.close()
            work()
            recover.assert_called_once()
            self.window.recover_workflows()
            dispatch.assert_called_once()

    def test_approved_model_route_is_locked_and_rechecked_at_launch(self):
        from kazeni import model_routing, shared_model
        peers.register(self.owner, "remote", *peers.identity(self.worker), address="100.64.1.1")
        destination = shared_model.routing_destinations(self.owner)["remote"]
        approved = dict(provider="peer", endpoint="remote", model="worker-model", expected_peer=destination)
        selected = dict(approved, route={"model": "worker-model"})

        def accept(form):
            for control in (form.provider, form.peer, form.model, form.profiles, form.mode):
                self.assertFalse(control.isEnabled())
            form.prompt.setPlainText("Update the documentation.")
            form.submit.click()
            self.assertEqual(form.result(), 1, form.problem.text())
            return form.result()

        with patch.object(Launch, "exec", accept), patch.object(self.window, "dispatch") as dispatch, \
                patch.object(model_routing, "approve", return_value=approved) as recheck, \
                patch.object(self.owner, "launch_agent") as launch:
            self.window.create(shared=selected)
            dispatch.call_args.args[1]()
            recheck.assert_called_once_with(self.owner, selected["route"], "remote", expected_model="worker-model",
                                            recheck=True, require_fresh=False)
            self.assertEqual(launch.call_args.kwargs["expected_peer"], destination)
            self.assertNotIn("route", launch.call_args.kwargs)
            peers.revoke(self.owner, "remote")
            peers.register(self.owner, "remote", *peers.identity(self.worker), address="100.64.1.1")
            with patch.object(self.window, "failure") as failure:
                self.window.create(shared=selected)
                failure.assert_called_once()
            launch.assert_called_once()
