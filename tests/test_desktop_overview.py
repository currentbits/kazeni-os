"""Check the Hyprland workspace and window overview in the Quickshell shell."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
SHELL = ROOT / "desktop" / "quickshell"
FILES = ["Overview.qml", "OverviewModel.qml", "OverviewWindow.qml", "OverviewWorkspace.qml",
         "OverviewAppIcon.qml"]


def source(name):
    return (SHELL / name).read_text(encoding="utf-8")


def pure_block():
    text = source("OverviewModel.qml")
    match = re.search(r"// PURE BEGIN\n(.*?)// PURE END", text, re.S)
    if not match:
        raise AssertionError("OverviewModel.qml lost its PURE markers")
    return match.group(1)


def run_pure(expression):
    """Evaluate `expression` with the model's pure helpers in scope."""
    script = pure_block() + "\nprocess.stdout.write(JSON.stringify(" + expression + "));\n"
    output = subprocess.check_output(["node", "-e", script], text=True, timeout=20)
    return json.loads(output)


def win(x, y, w, h, **extra):
    return dict(placed=True, x=x, y=y, w=w, h=h, **extra)


class OverviewSourceTests(unittest.TestCase):
    def test_files_exist_and_use_shell_tokens(self):
        for name in FILES:
            self.assertTrue((SHELL / name).is_file(), name)
        overview = source("Overview.qml")
        for token in ("Theme.surface", "Theme.accent", "Theme.panelRadius", "Theme.anim", "KText", "Settings.asset"):
            self.assertIn(token, overview)

    def test_no_shell_execution_or_window_capture(self):
        for name in FILES:
            text = source(name)
            for forbidden in ("execDetached", "Process {", "Quickshell.Io", "ScreencopyView", "grabToImage",
                              "hyprctl", "sh -c"):
                self.assertNotIn(forbidden, text, f"{name} uses {forbidden}")

    def test_dispatches_only_validated_arguments(self):
        model = source("OverviewModel.qml")
        dispatches = re.findall(r"Hyprland\.dispatch\((.*?)\);", model)
        self.assertEqual(len(dispatches), 3, dispatches)
        self.assertIn('`hl.dsp.focus({ window = "address:0x${hex}" })`', dispatches)
        self.assertIn('`hl.dsp.focus({ workspace = ${id} })`', dispatches)
        self.assertIn('`hl.dsp.window.move({ workspace = ${id}, window = "address:0x${hex}", follow = false })`', dispatches)
        for name in FILES:
            if name != "OverviewModel.qml":
                self.assertNotIn("Hyprland.dispatch", source(name), name)

    def test_live_hyprland_data_and_refresh(self):
        model = source("OverviewModel.qml")
        for api in ("Hyprland.toplevels", "Hyprland.workspaces", "lastIpcObject", "Hyprland.refreshToplevels()",
                    "onRawEvent", "HYPRLAND_INSTANCE_SIGNATURE", "Quickshell.iconPath"):
            self.assertIn(api, model)

    def test_keyboard_and_mouse_controls(self):
        overview = source("Overview.qml")
        for key in ("Key_Escape", "Key_Left", "Key_Right", "Key_Up", "Key_Down", "Key_Tab", "Key_Backtab",
                    "Key_PageUp", "Key_PageDown", "Key_Return", "Key_Enter", "Key_Home", "Key_End", "Key_1",
                    "Key_0"):
            self.assertIn("Qt." + key, overview)
        self.assertIn("Kazeni.close()", overview)
        self.assertIn("onWheel", overview)
        self.assertIn('Drag.keys: ["kazeni-window"]', overview)
        self.assertIn('keys: ["kazeni-window"]', source("OverviewWorkspace.qml"))
        self.assertIn("Overview needs a Hyprland session", overview)

    def test_documented(self):
        doc = (ROOT / "docs" / "overview.md").read_text(encoding="utf-8")
        for phrase in ("Super+Tab", "never captures", "hl.dsp.window.move", "Esc"):
            self.assertIn(phrase, doc)


@unittest.skipUnless(shutil.which("node"), "Requires Node.js")
class OverviewLogicTests(unittest.TestCase):
    def test_address_and_workspace_validation(self):
        self.assertEqual(run_pure('["0x55AB12", "55ab12", " 0xdead ", "0x", "abc;exit", "1 2", null, 42]'
                                  '.map(normaliseAddress)'),
                         ["55ab12", "55ab12", "dead", "", "", "", "", "42"])
        self.assertEqual(run_pure('[1, 10, 0, -98, 1.5, "2", 10001].map(validWorkspace)'),
                         [True, True, False, False, False, False, False])

    def test_workspace_ids_include_first_focused_and_next_free(self):
        self.assertEqual(run_pure("workspaceIds([2, 5, -99], [2], 7)"), [1, 2, 3, 5, 7])
        self.assertEqual(run_pure("workspaceIds([], [], 1)"), [1, 2])

    def test_layout_keeps_real_arrangement_within_monitor(self):
        wins = [win(0, 0, 960, 1080), win(960, 0, 960, 540), win(960, 540, 960, 540)]
        rects = run_pure(f"layout({json.dumps(wins)}, {{x: 0, y: 0, w: 1920, h: 1080}}, 960, 540, 10)")
        self.assertEqual(rects, [{"x": 0, "y": 0, "w": 480, "h": 540},
                                 {"x": 480, "y": 0, "w": 480, "h": 270},
                                 {"x": 480, "y": 270, "w": 480, "h": 270}])

    def test_layout_offsets_second_monitor_and_centres(self):
        wins = [win(1920, 0, 1920, 1080)]
        rects = run_pure(f"layout({json.dumps(wins)}, {{x: 1920, y: 0, w: 1920, h: 1080}}, 1000, 1000, 10)")
        self.assertEqual(rects, [{"x": 0, "y": 219, "w": 1000, "h": 563}])

    def test_layout_falls_back_to_grid_without_geometry(self):
        wins = [dict(placed=False)] * 4
        rects = run_pure(f"layout({json.dumps(wins)}, null, 412, 212, 10)")
        self.assertEqual(len(rects), 4)
        self.assertEqual(len({(r["x"], r["y"]) for r in rects}), 4)
        for r in rects:
            self.assertLessEqual(r["x"] + r["w"], 412)
            self.assertLessEqual(r["y"] + r["h"], 212)
        self.assertEqual(run_pure("layout([], null, 100, 100)"), [])

    def test_tiny_windows_stay_clickable_and_inside(self):
        wins = [win(1900, 1070, 4, 4)]
        [r] = run_pure(f"layout({json.dumps(wins)}, {{x: 0, y: 0, w: 1920, h: 1080}}, 960, 540, 72)")
        self.assertGreaterEqual(r["w"], 72)
        self.assertLessEqual(r["x"] + r["w"], 960)
        self.assertLessEqual(r["y"] + r["h"], 540)

    def test_spatial_neighbours_and_reading_order(self):
        rects = [dict(x=0, y=0, w=100, h=200), dict(x=100, y=0, w=100, h=100), dict(x=100, y=100, w=100, h=100)]
        r = json.dumps(rects)
        self.assertEqual(run_pure(f'["right", "left", "up", "down"].map(d => neighbour({r}, 0, d))'), [1, -1, -1, -1])
        self.assertEqual(run_pure(f'["left", "down", "up"].map(d => neighbour({r}, 2, d))'), [0, -1, 1])
        self.assertEqual(run_pure(f"neighbour({r}, -1, 'left')"), 0)
        self.assertEqual(run_pure("neighbour([], -1, 'left')"), -1)
        self.assertEqual(run_pure(f"readingOrder({r})"), [0, 1, 2])


if __name__ == "__main__":
    unittest.main()
