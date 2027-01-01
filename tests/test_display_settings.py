"""Confirm or revert changes through the System Settings display page."""

import unittest
from unittest.mock import patch

import test_settings_pages as base

if base.system_ui is not None:
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QInputDialog

    from display_settings import logical_rect, snapped_position


@unittest.skipIf(base.system_ui is None, "Install PySide6 to run display settings tests")
class DisplaySettingsTests(unittest.TestCase):
    setUpClass = classmethod(base.PageTests.setUpClass.__func__)
    setUp = base.PageTests.setUp
    data = base.PageTests.data
    open = base.PageTests.open
    monitor = base.PageTests.monitor

    def two_displays(self, mirrored=False):
        first = dict(self.monitor("DP-1", "A"), id=1, mirrorOf="none")
        second = dict(self.monitor("DP-2", "B", x=1920), id=2, mirrorOf="1" if mirrored else "none")
        self.answers["monitors"] = [first, second]
        self.open("Display")
        self.window.display.setCurrentText("DP-2")

    def test_arrangement_uses_rotated_logical_geometry(self):
        monitor = dict(self.monitor("DP-1"), scale=2, transform=1)
        self.assertEqual(logical_rect(monitor), QRectF(0, 0, 540, 960))
        anchor = QRectF(0, 0, 960, 540)
        moved = snapped_position(QRectF(-500, 140, 540, 960), [anchor])
        self.assertEqual((moved.x(), moved.y()), (-540, 140))

    def test_visual_position_pins_the_anchor_in_the_same_trial(self):
        self.two_displays()
        canvas = self.window.arrangement
        self.assertFalse(canvas.grab().isNull())
        QTest.keyClick(canvas, Qt.Key.Key_Left)
        self.assertEqual(self.window.position.currentData(), "-1920x0")
        with patch.object(base.QMessageBox, "exec", return_value=base.YES):
            self.window.change_display()
        trials = [args[2] for args in self.calls if args[1:2] == ["eval"]]
        self.assertIn('output = "DP-2", mode = "1920x1080@60.00", position = "-1920x0"', trials[0])
        self.assertIn('output = "DP-1", mode = "1920x1080@60.00", position = "0x0"', trials[0])
        self.assertTrue(trials[1].startswith("kazeni_confirm_displays("))
        self.assertEqual({entry["connector"]: entry["position"] for entry in self.data()["display_arrangements"][0]},
                         {"DP-1": "0x0", "DP-2": "-1920x0"})

    def test_mirror_revert_and_keep(self):
        self.two_displays()
        for answer in (base.QMessageBox.StandardButton.No, base.YES):
            self.window.display_mirror.setCurrentIndex(self.window.display_mirror.findData("DP-1"))
            with patch.object(base.QMessageBox, "exec", return_value=answer):
                self.window.change_display()
            if answer != base.YES:
                self.assertFalse(self.file.exists())
                self.assertTrue(any("kazeni_cancel_displays" in args[2] for args in self.calls if len(args) > 2))
        entries = {entry["connector"]: entry for entry in self.data()["display_arrangements"][0]}
        self.assertEqual(entries["DP-2"]["mirror"], "DP-1")
        self.assertEqual(entries["DP-2"]["mirror_description"], "Dell Inc. U2720Q A")

    def test_profile_includes_mirrored_output_and_rebinds_ports(self):
        self.two_displays(mirrored=True)
        self.assertEqual(self.window.display_mirror.currentData(), "DP-1")
        with patch.object(QInputDialog, "getText", return_value=("Desk", True)):
            self.window.save_display_profile()
        self.assertEqual(self.data()["display_profiles"]["Desk"][1]["mirror"], "DP-1")
        self.answers["monitors"] = [dict(self.monitor("HDMI-A-1", "A"), id=3, mirrorOf="none"),
                                    dict(self.monitor("DP-2", "B", x=1920), id=2, mirrorOf="none")]
        self.window.refresh_display()
        with patch.object(base.QMessageBox, "exec", return_value=base.YES):
            self.window.apply_display_profile()
        self.assertEqual(self.data()["display_arrangements"][0][1]["mirror"], "HDMI-A-1")

    def test_topology_change_while_confirming_is_not_saved(self):
        self.two_displays()

        def unplug():
            self.answers["monitors"].pop(0)
            return base.YES

        with patch.object(base.QMessageBox, "exec", side_effect=unplug):
            self.window.change_display()
        self.assertFalse(self.file.exists())
        self.assertTrue(any("kazeni_cancel_displays" in args[2] for args in self.calls if len(args) > 2))

    def test_expired_preview_is_not_saved(self):
        self.two_displays()
        original_query = self.window.query

        def query(args, callback, timeout=6000):
            if args[1:2] == ["eval"] and args[2].startswith("kazeni_confirm_displays"):
                callback(True, "error: The display change already reverted.")
            else:
                original_query(args, callback, timeout)

        with patch.object(self.window, "query", side_effect=query):
            with patch.object(base.QMessageBox, "exec", return_value=base.YES):
                self.window.change_display()
        self.assertFalse(self.file.exists())
        self.assertIn("already reverted", self.window.feedback.text())
