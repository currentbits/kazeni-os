"""Connect entry points and transitions between the wizard, registry and feeds."""
import unittest
from unittest.mock import patch

from kazeni import peers
from tests import test_dispatch_panel as panel

if panel.W is not None:
    from kazeni.connect_ui import ConnectDialog, WorkerSetup


@unittest.skipIf(panel.W is None, "Install PySide6 for Mission Control")
class ConnectControls(unittest.TestCase):
    setUpClass = classmethod(panel.DispatchPanelTests.setUpClass.__func__)
    setUp = panel.DispatchPanelTests.setUp

    def test_command_and_workers_button(self):
        with patch.object(ConnectDialog, "exec", return_value=0) as opened:
            self.window.open_command("connect")
            self.window.show_workers()
            self.window.workers.connect_button.click()
            self.assertEqual(opened.call_count, 2)

    def test_wizard_selects_new_registration_and_refreshes_sources(self):
        dialog = ConnectDialog(self.window, self.owner)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        dialog.show()
        self.assertEqual(dialog.devices.device_list.count(), 0)
        dialog.tabs.setCurrentWidget(dialog.activity)

        def register(wizard):
            peers.register(self.owner, "remote", *peers.identity(self.worker), address="100.64.0.4")
            wizard.registered.emit("remote")
            return 1

        with patch.object(WorkerSetup, "exec", register):
            dialog.add.click()
        self.assertIs(dialog.tabs.currentWidget(), dialog.devices)
        self.assertEqual(dialog.devices.device_title.text(), "remote")
        self.assertFalse(dialog.devices.edit.isVisible())
        self.assertEqual(dialog.activity.sources.findData("remote"), 1)
        dialog.reject()
        self.assertTrue(dialog.profiles.closed)
        self.assertFalse(dialog.activity.timer.isActive())

    def test_scoped_review_and_cancelled_revocation_keep_profile_draft(self):
        from kazeni import connect_devices, connect_devices_ui
        peers.register(self.owner, "desk", *peers.identity(self.worker))
        dialog = ConnectDialog(self.window, self.owner)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        dialog.show()
        for _ in range(150):
            if dialog.profiles.job is None:
                break
            panel.QTest.qWait(10)
        self.assertIsNone(dialog.profiles.job)
        dialog.profiles.name.setText("Draft")
        dialog.profiles.edited()
        device = dialog.devices

        def review(editor):
            editor.operations["events"].setChecked(True)
            editor.operations["preview"].setChecked(True)
            editor.session.setText("b" * 24)
            self.assertFalse(editor.operations["events"].isEnabled())
            editor._review()
            return editor.result()

        with patch.object(connect_devices_ui._GrantEditor, "exec", review), \
                patch.object(connect_devices_ui, "_review", side_effect=[True, False, True, True]):
            device.edit.click()
            device.revoke.click()
            [item] = connect_devices.list_devices(self.owner)
            self.assertEqual(item["studio"], dict(operations=["preview"], session="b" * 24))
            device.clear.click()
            self.assertIsNone(connect_devices.list_devices(self.owner)[0]["studio"])
            device.revoke.click()
            self.assertFalse(connect_devices.list_devices(self.owner))
        self.assertEqual(dialog.profiles.name.text(), "Draft")
        self.assertTrue(dialog.profiles.dirty)
