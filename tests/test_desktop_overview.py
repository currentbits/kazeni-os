"""Check the Hyprland workspace and window overview in the Quickshell shell."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SHELL = ROOT / "desktop" / "quickshell"
FILES = ["Overview.qml", "OverviewModel.qml", "OverviewWindow.qml", "OverviewWorkspace.qml",
         "OverviewAppIcon.qml", "OverviewWorkspaceTools.qml"]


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
    def test_rename_releases_keyboard_shortcuts_on_save_and_cancel(self):
        try:
            from PySide6.QtCore import Qt, QUrl
            from PySide6.QtQuick import QQuickView
            from PySide6.QtTest import QTest
            from PySide6.QtWidgets import QApplication
        except ModuleNotFoundError as error:
            if error.name != "PySide6":
                raise
            self.skipTest("Requires PySide6")
        app = QApplication.instance() or QApplication(["overview", "-platform", "offscreen"])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copyfile(SHELL / "desktopProfile.js", root / "desktopProfile.js")
            for name in ("OverviewWorkspaceTools", "KButton", "KText", "Icon"):
                shutil.copyfile(SHELL / f"{name}.qml", root / f"{name}.qml")
            (root / "Theme.qml").write_text(source("Theme.qml").replace(
                "import Quickshell\n", "").replace("Singleton {", "QtObject {"))
            singletons = {
                "Host": "property bool ownerDesktop: true",
                "Settings": 'property string theme: "Wind"; property var palette: null; property bool reduceMotion: true',
                "WorkspaceMap": 'function nameFor(id) { return "studio"; }',
                "WorkspacePreferences": 'property bool writable: true; property string error: "";'
                                        ' function rename(id, name) { return true; }',
            }
            for name, body in singletons.items():
                (root / f"{name}.qml").write_text("pragma Singleton\nimport QtQuick\nQtObject { " + body + " }")
            (root / "qmldir").write_text("".join(
                f"singleton {name} 1.0 {name}.qml\n" for name in ("Theme", *singletons)))
            (root / "Test.qml").write_text("""
                import QtQuick
                FocusScope {
                    id: overview
                    width: 720; height: 150; focus: true
                    property int moves: 0
                    Keys.onPressed: event => {
                        if (event.key === Qt.Key_F2)
                            tools.beginRename();
                        else if (event.key === Qt.Key_Left)
                            moves++;
                    }
                    OverviewWorkspaceTools {
                        id: tools
                        width: parent.width; workspaceId: 4; layout: "dwindle"
                        onEditingDone: overview.forceActiveFocus()
                    }
                }
            """)
            view = QQuickView()
            view.setSource(QUrl.fromLocalFile(str(root / "Test.qml")))
            self.assertEqual(view.status(), QQuickView.Status.Ready, [e.toString() for e in view.errors()])
            try:
                view.show()
                app.processEvents()
                for count, key in enumerate((Qt.Key.Key_Return, Qt.Key.Key_Escape), 1):
                    QTest.keyClick(view, Qt.Key.Key_F2)
                    self.assertEqual(view.activeFocusItem().property("selectedText"), "studio")
                    QTest.keyClick(view, key)
                    QTest.keyClick(view, Qt.Key.Key_Left, Qt.ControlModifier | Qt.ShiftModifier)
                    self.assertEqual(view.rootObject().property("moves"), count)
            finally:
                view.close()

    def test_partial_workspace_order_in_qt(self):
        # Node's stable sort conceals the tied ranks that rearranged cards on the desktop.
        try:
            from PySide6.QtQml import QJSEngine
            from PySide6.QtWidgets import QApplication
        except ModuleNotFoundError as error:
            if error.name != "PySide6":
                raise
            self.skipTest("Requires PySide6")
        app = QApplication.instance() or QApplication(["overview", "-platform", "offscreen"])
        engine = QJSEngine(app)
        result = engine.evaluate(pure_block() + """
            function ids(saved) {
                const cards = [1,2,3,4,12,8,7].map(id => ({ id, monitor: id <= 4 ? "A" : "B" }));
                return orderedCards(cards, saved).map(card => card.id);
            }
            JSON.stringify([ids([]), ids([8,4,1]), ids([99])])
        """)
        self.assertFalse(result.isError(), result.toString())
        self.assertEqual(json.loads(result.toString()), [
            [1, 2, 3, 4, 12, 8, 7], [4, 1, 2, 3, 8, 12, 7], [1, 2, 3, 4, 12, 8, 7],
        ])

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
        self.assertEqual(len(dispatches), 5, dispatches)
        self.assertIn('`hl.dsp.focus({ window = "address:0x${hex}" })`', dispatches)
        self.assertIn('`hl.dsp.focus({ workspace = ${id} })`', dispatches)
        self.assertIn('`hl.dsp.window.move({ workspace = ${id}, window = "address:0x${hex}", follow = false })`', dispatches)
        self.assertIn('`kazeni_overview_close("${hex}")`', dispatches)
        self.assertIn('`kazeni_overview_swap("${a}", "${b}")`', dispatches)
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
                    "Key_0", "Key_Delete", "Key_F2", "Key_F3"):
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

    def test_workspace_cards_follow_focused_display_then_connector_and_id(self):
        expression = """(() => {
            const known = [
                {id: 12, monitor: "DP-2", name: "12"},
                {id: 9, monitor: "HDMI-A-1", name: "9", active: true},
                {id: 5, monitor: "DP-1", name: "5"},
                {id: 2, monitor: "HDMI-A-1", name: "Editing", box: {x: 1920}},
                {id: 1, monitor: "DP-2", name: "1"}
            ];
            const monitors = ["DP-2", "HDMI-A-1", "DP-1"];
            const cards = workspaceCards(known, [2, 2, 12], 9, monitors, "HDMI-A-1", {x: 1920});
            const changedFocus = workspaceCards(known.slice().reverse(), [2, 2, 12], 5,
                                                monitors.slice().reverse(), "DP-1", {x: -1920});
            return [cards.map(ws => [ws.id, ws.monitor]), cards[0],
                    changedFocus.map(ws => ws.id)];
        })()"""
        self.assertEqual(run_pure(expression), [
            [[2, "HDMI-A-1"], [3, "HDMI-A-1"], [9, "HDMI-A-1"], [5, "DP-1"], [1, "DP-2"], [12, "DP-2"]],
            {"id": 2, "name": "Editing", "monitor": "HDMI-A-1", "box": {"x": 1920}, "active": False, "count": 2},
            [3, 5, 1, 12, 2, 9],
        ])

    def test_workspace_cards_keep_windows_reachable_when_monitor_data_is_missing(self):
        expression = """(() => {
            const known = [
                {id: 1, name: "1", monitor: "DP-2", box: {x: 1920}},
                {id: 3, name: "3", monitor: ""},
                {id: 6, name: "6", monitor: "DP-1"}
            ];
            const cards = workspaceCards(known, [1, 3, 7], 6, ["DP-1", "eDP-1"], "DP-1", {x: 0});
            const cold = workspaceCards([], [4], 1, [], "", null);
            return [cards.map(ws => [ws.id, ws.monitor, ws.box ? ws.box.x : null, ws.count]),
                    cold.map(ws => [ws.id, ws.monitor])];
        })()"""
        self.assertEqual(run_pure(expression), [
            [[2, "DP-1", 0, 0], [6, "DP-1", None, 0], [1, "", None, 1], [3, "", None, 1], [7, "", None, 1]],
            [[1, ""], [2, ""], [4, ""]],
        ])

    def test_local_numbers_show_the_same_empty_target_as_the_focused_bar(self):
        expression = """(() => {
            const known = [{id:1,monitor:"A",name:"1"}, {id:2,monitor:"B",name:"2"},
                           {id:3,monitor:"A",name:"3"}, {id:11,monitor:"B",name:"Editing"}];
            const rows = [{name:"A",ids:[1,12,3,4]}, {name:"B",ids:[2,11,13,14]}];
            const cards = m => workspaceCards(known, [1,2], m === "A" ? 1 : 2, ["A","B"], m, null, rows)
                                        .map(ws => [ws.monitor, ws.name, ws.id]);
            return [cards("A"), cards("B")];
        })()"""
        self.assertEqual(run_pure(expression), [
            [["A","1",1], ["A","2",12], ["A","3",3], ["B","1",2], ["B","Editing",11]],
            [["B","1",2], ["B","Editing",11], ["B","3",13], ["A","1",1], ["A","3",3]],
        ])

    def test_workspace_cards_reuse_freed_ids_and_keep_single_display_numeric_order(self):
        expression = """(() => {
            const known = [{id: 4, name: "4", monitor: "eDP-1"}, {id: 2, name: "2", monitor: "eDP-1"}];
            const before = workspaceCards(known, [2], 4, ["eDP-1"], "eDP-1", null);
            const after = workspaceCards(known.slice(0, 1), [], 4, ["eDP-1"], "eDP-1", null);
            return [before.map(ws => ws.id), after.map(ws => [ws.id, ws.monitor])];
        })()"""
        self.assertEqual(run_pure(expression), [[1, 2, 3, 4], [[1, "eDP-1"], [2, "eDP-1"], [4, "eDP-1"]]])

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

    def test_scrolling_layout_includes_windows_beyond_the_monitor(self):
        wins = [win(-540, 0, 480, 1080), win(40, 0, 480, 1080), win(900, 0, 480, 1080)]
        rects = run_pure(f"layout({json.dumps(wins)}, {{x:0,y:0,w:960,h:1080}}, 960,540,72,true)")
        self.assertEqual(len(rects), 3)
        for a, b in zip(rects, rects[1:]):
            self.assertLess(a["x"] + a["w"], b["x"])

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
