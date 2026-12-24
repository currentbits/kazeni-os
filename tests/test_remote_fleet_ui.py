"""Remote fleet review, shared model launch and dashboard routing in Mission Control."""
from unittest.mock import patch
import unittest

from kazeni import peers, remote_fleet, remote_handoff, workers
if __package__:
    from . import test_dispatch_panel as panel
else:
    import test_dispatch_panel as panel

if panel.W is not None:
    from kazeni.fleet_dashboard import FleetDashboard
    from kazeni.discovery_dialog import DiscoveryDialog
    from kazeni.handoff_dialog import HandoffDialog
    from kazeni.model_manager import ModelManager
    from kazeni.mission_ui import Launch
    from kazeni.remote_chat_dialog import RemoteChatDialog
    from kazeni.dispatch_panel import DispatchDialog
    from PySide6 import QtWidgets as W


@unittest.skipIf(panel.W is None, "Install PySide6 for Mission Control")
class FleetControls(unittest.TestCase):
    setUpClass = classmethod(panel.DispatchPanelTests.setUpClass.__func__)
    setUp = panel.DispatchPanelTests.setUp
    prepare = panel.DispatchPanelTests.prepare
    settle = panel.DispatchPanelTests.settle

    def test_schedule_review_and_cancel_before_placement(self):
        dialog = self.prepare()
        dialog.add.click()
        self.assertFalse(dialog.submit.isEnabled())
        dialog.pages.currentWidget().setPlainText("Write an independent test.")
        self.assertTrue(dialog.submit.isEnabled())
        dialog.wait.setValue(12)
        with patch.object(W.QDialog, "exec", return_value=W.QDialog.Rejected):
            dialog.submit.click()
        self.assertFalse(remote_fleet.fleets(self.owner))
        reviewed = []

        def accept(review):
            reviewed.extend(w.toPlainText() for w in review.findChildren(W.QPlainTextEdit))
            return W.QDialog.Accepted

        with patch.object(W.QDialog, "exec", accept), patch.object(remote_fleet, "start") as start:
            dialog.submit.click()
            self.settle(dialog)
            start.assert_called_once()
        fleet, = remote_fleet.fleets(self.owner)
        self.assertEqual(fleet["wait_until"] - fleet["created_at"], 720)
        self.assertEqual(dialog.fleet_picker.currentData(), fleet["id"])
        self.assertEqual(dialog.assignments.topLevelItemCount(), 2)
        self.assertIn("Write an independent test.", reviewed)
        self.assertIn("Verify the change.", reviewed)
        self.assertIn(peers.fingerprint(self.owner, "remote"), " ".join(reviewed))
        self.assertFalse(dialog.open_agent.isEnabled())
        self.assertEqual(dialog.prompts(), [""])
        with patch("kazeni.dispatch_panel.confirm", return_value=True):
            dialog.stop_one.click()
            self.settle(dialog)
            self.assertEqual(dialog.assignment_data()["state"], "cancelled")
            dialog.stop_fleet.click()
            self.settle(dialog)
            self.assertEqual(remote_fleet.load(self.owner, fleet["id"])["state"], "cancelled")

    def test_shared_model_picker_never_reuses_cloud_key_and_checks_registration(self):
        self.prepare()
        form = Launch(self.window)
        self.addCleanup(form.deleteLater)
        form.provider.setCurrentIndex(form.provider.findData("openai"))
        form.key.setText("test-value")
        form.provider.setCurrentIndex(form.provider.findData("peer"))
        self.assertFalse(form.key.text())
        self.assertIn(peers.fingerprint(self.owner, "remote"), form.peer_info.text())
        form.model.setEditText("worker-model")
        form.prompt.setPlainText("Prepare an isolated report.")
        form.submit.click()
        self.assertEqual(form.result(), W.QDialog.Accepted)
        self.assertEqual(form.settings["endpoint"], "remote")
        self.assertEqual(form.settings["expected_peer"], peers.destination(self.owner, "remote"))
        self.assertEqual(form.settings["key"], "")
        peers.revoke(self.owner, "remote")
        peers.register(self.owner, "remote", *peers.identity(self.worker), address="100.64.1.2")
        with patch.object(self.owner, "launch") as launch:
            with self.assertRaises(PermissionError):
                self.owner.launch_agent("Trial", 900, **form.settings)
            launch.assert_not_called()

    def test_dashboard_routes_to_fleet_composer_and_remote_conversation(self):
        dispatch_id = "a"*32
        dialog = self.prepare()
        with patch.object(FleetDashboard, "exec", lambda dashboard: dashboard.compose.emit()), \
                patch.object(self.window, "show_agent_dispatch") as route:
            self.window.open_command("dashboard")
            route.assert_called_once_with(focus=None, fleet=True)
        record = dict(id=dispatch_id, worker="remote", state="running", commit=dialog.commit, chat=True)
        with patch("kazeni.agent_dispatch.records", return_value=[record]), \
                patch.object(RemoteChatDialog, "exec", return_value=W.QDialog.Rejected) as conversation:
            dialog.focus_dispatch(dispatch_id)
            dialog.chat.click()
            conversation.assert_called_once()
            dialog.focus_dispatch("b"*32)
            self.assertFalse(dialog.chat.isEnabled())
        self.assertIn("Chat is enabled", " ".join(workers.permissions(
            dict(kind="client", scopes=[], agents={"chat": True}))))

    def test_discovery_buttons_and_model_route_pin_the_worker(self):
        self.prepare()
        self.window.show_workers()
        with patch.object(DiscoveryDialog, "exec", return_value=0) as opened:
            self.window.workers.discovery_button.click()
            self.window.open_command("discover")
            self.assertEqual(opened.call_count, 2)
        selection = dict(provider="peer", endpoint="remote", model="shared-test",
                         expected_peer=peers.destination(self.owner, "remote"))

        def check(manager):
            manager.selection = selection
            return 1

        def launch(form):
            self.assertEqual(form.peer.currentData(), selection["expected_peer"])
            self.assertEqual(form.provider.currentData(), "peer")
            self.assertEqual(form.model.currentText(), selection["model"])
            form.prompt.setPlainText("Review the patch.")
            form.submit.click()
            return form.result()

        with patch.object(ModelManager, "exec", check), patch.object(Launch, "exec", launch), \
                patch.object(self.window, "launch") as start, patch.object(self.window, "failure") as failure:
            self.window.workers.models_button.click()
            start.assert_called_once()
            self.assertEqual(start.call_args.args[3]["expected_peer"], selection["expected_peer"])
            selection["expected_peer"] = ("b" * 64, ("100.65.0.2", 9457, False))
            self.window.open_command("models")
            failure.assert_called_once()
            start.assert_called_once()

    def test_hardware_policy_reaches_scheduler(self):
        dialog = self.prepare()
        dialog.gpu.setCurrentIndex(dialog.gpu.findData("require"))
        dialog.vram.setValue(4096)
        dialog.add.click()
        dialog.pages.currentWidget().setPlainText("Write docs.")
        with patch.object(W.QDialog, "exec", return_value=1), patch.object(remote_fleet, "start"):
            dialog.submit.click()
            self.settle(dialog)
        fleet, = remote_fleet.fleets(self.owner)
        self.assertEqual((fleet["gpu_policy"], fleet["min_vram_mib"]), ("require", 4096))

    def test_handoff_excludes_source_and_requires_verified_target(self):
        import hashlib
        parent = self.prepare()
        data = b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-old\n+new\n"
        digest = hashlib.sha256(data).hexdigest()
        record = dict(id="a"*32, source_worker="first", source_fingerprint="c"*64, commit=parent.commit,
                      patch=dict(sha256=digest, size=len(data)))
        targets = dict(parent.targets, first=("c"*64, ("100.65.0.1", 9457, False)))
        dialog = HandoffDialog(parent, self.owner, dict(record=record, patch=data), targets)
        self.addCleanup(dialog.close)
        dialog.show()
        self.assertEqual(dialog.target.count(), 1)
        dialog.prompt.setPlainText("Test this patch.")
        self.assertFalse(dialog.send.isEnabled())
        with patch.object(remote_handoff, "capacity", return_value=[dict(eligible=False, reason="Paused")]):
            dialog.check.click()
            self.settle(dialog)
            self.assertFalse(dialog.send.isEnabled())
        with patch.object(remote_handoff, "capacity", return_value=[dict(eligible=True, model="m")]):
            dialog.check.click()
            self.settle(dialog)
        self.assertTrue(dialog.send.isEnabled())
        with patch.object(remote_handoff, "submit", return_value=dict(dispatch="b"*32)) as send:
            dialog.send.click()
            self.settle(dialog)
            self.assertEqual(send.call_args.kwargs["reviewed_sha256"], digest)
            self.assertEqual(send.call_args.kwargs["expected"], parent.targets)
            self.assertEqual(dialog.result(), W.QDialog.Accepted)

    def test_unknown_handoff_refresh_uses_reconciliation(self):
        dialog = self.prepare()
        entry = dict(id="a"*32, worker="remote", state="unknown", commit=dialog.commit, handoff="b"*32)
        with patch("kazeni.agent_dispatch.records", return_value=[entry]), \
                patch.object(remote_handoff, "status") as reconcile:
            dialog.focus_dispatch(entry["id"])
            self.assertEqual(dialog.refresh.text(), "Reconcile")
            dialog.refresh.click()
            self.settle(dialog)
            reconcile.assert_called_once_with(self.owner, entry["handoff"])
