"""Check the portal picker's input and the choices it returns."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


path = Path(__file__).resolve().parents[1] / "desktop/kazeni-share-picker"
loader = importlib.machinery.SourceFileLoader("share_picker", str(path))
picker = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(picker)


class PickerTests(unittest.TestCase):
    def test_only_offered_targets_can_be_selected(self):
        outputs = picker.outputs("4:DP-1:-1200:0:1200:800;6:HDMI-1:0:0:1920:1080;")
        windows = picker.windows("42[HC>]app[HT>]<b>Title</b>\nwith text[HE>]0xab[HA>]")
        self.assertEqual([item["name"] for item in outputs], ["DP-1", "HDMI-1"])
        self.assertEqual(windows[0]["title"], "<b>Title</b> with text")
        self.assertEqual(picker.selection("window 42", windows, outputs), "[SELECTION]/window:42")
        self.assertEqual(picker.selection("screen HDMI-1", windows, outputs), "[SELECTION]/screen:HDMI-1")
        for choice in ("screen DP-3", "window 43", "cancel", "screen DP-1\nwindow 42"):
            self.assertEqual(picker.selection(choice, windows, outputs), "")

    def test_rejects_ambiguous_window_lists(self):
        window = "42[HC>]browser[HT>]Draw an area[HE>]0xab[HA>]"
        self.assertEqual(picker.windows(window)[0]["title"], "Draw an area")
        self.assertEqual(picker.windows(window + window.replace("42", "042", 1)), [])
        self.assertEqual(picker.windows(window.replace("Draw an area", "Fake[HT>]Cancel")), [])
        self.assertEqual(picker.windows(window.removesuffix("[HA>]")), [])

    def test_region_must_be_on_an_offered_monitor(self):
        outputs = picker.outputs("4:DP-1:0:0:1200:800;")
        self.assertEqual(picker.selection("area DP-1", [], outputs, lambda: "DP-1@0,0,50,50"),
                         "[SELECTION]/region:DP-1@0,0,50,50")
        self.assertEqual(picker.selection("area DP-1", [], outputs, lambda: "HDMI-1@0,0,50,50"), "")
        self.assertEqual(picker.selection("area DP-1", [], outputs, lambda: None), "")

    def test_share_indicator_follows_portal_nodes_until_the_last_one_closes(self):
        def video(node, app):
            return {"id": node, "type": "PipeWire:Interface:Node",
                    "info": {"props": {"node.name": app, "media.class": "Video/Source"}}}

        events = [[video(1, "camera")],
                  [video(2, "xdg-desktop-portal-hyprland")],
                  [video(3, "xdg-desktop-portal-hyprland")],
                  [{"id": 2, "info": None}],
                  [{"id": 3, "info": None}]]
        lines = "\n".join(json.dumps(batch, indent=2) for batch in events).splitlines(keepends=True)
        self.assertEqual(list(picker.streams(lines)), [True, False])

    def test_answers_require_a_pending_request(self):
        request = "1" * 32
        with tempfile.TemporaryDirectory() as runtime, patch.dict(os.environ, XDG_RUNTIME_DIR=runtime):
            self.assertEqual(picker.answer(request, "screen DP-1"), 1)
            (picker.folder() / f"{request}.pending").touch()
            self.assertEqual(picker.answer(request, "screen DP-1"), 0)
            self.assertEqual((picker.folder() / f"{request}.answer").read_text(), "screen DP-1")
            self.assertEqual(picker.answer("../outside", "cancel"), 1)
